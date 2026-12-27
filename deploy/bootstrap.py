#!/usr/bin/env python3
"""Portable clean deployment bootstrap for RAGFlow v1.1.0 (CPU, loopback only).

Standard library only. Secrets are generated locally in an ignored runtime
directory and are never printed. No Docker stack is started by `prepare`.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import secrets as secrets_mod
import shutil
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path, PurePosixPath
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
VERSION = "v1.1.0"
COMMIT = "43ee1ef65c11b15f6979c7a487fed7cc47a3da98"
ARCHIVE_URL = "https://codeload.github.com/infiniflow/ragflow/tar.gz/refs/tags/v1.1.0"
ARCHIVE_SHA256 = "909f5ff4a41b636d0f0e97ce2c9b7edd9a832c488d8a746f74f38229159a7902"
PDF_URL = "https://www.ksp43.ru/assets/files/Standart_provedeniya_kontrolnogo_meropriyatiya.pdf"
PDF_REL_PATH = "data/ksp-kirov/Standart_provedeniya_kontrolnogo_meropriyatiya.pdf"
PDF_SHA256 = "39eb4a2cd06dda32b529e33822a6357a4c950c65bb471aaac057c72426b02c9d"
DEFAULT_DEPLOY_DIR = ROOT / ".deploy" / "ragflow"
DEFAULT_PROJECT = "ragflow-lab"
REQUIRED_DOCKER_FILES = (
    "docker-compose.yml",
    "docker-compose-base.yml",
    "service_conf.yaml.template",
    "entrypoint.sh",
    "nginx/nginx.conf",
    "kvrocks-entrypoint.sh",
    "init.sql",
)
ACTIVE_SERVICES = {"es01", "mysql", "minio", "kvrocks", "nats", "ragflow-cpu"}
SECRET_ENV_KEYS = (
    "ELASTIC_PASSWORD",
    "MYSQL_PASSWORD",
    "MINIO_PASSWORD",
    "REDIS_PASSWORD",
    "ADMIN_DEFAULT_PASSWORD",
    "RAGFLOW_CONNECTOR_KEY",
    "OPENSEARCH_PASSWORD",
    "SERENEDB_PASSWORD",
    "VB_PASSWORD",
)
ENV_REQUIRED_KEYS = (
    "RAGFLOW_IMAGE",
    "DOC_ENGINE",
    "DB_TYPE",
    "DEVICE",
    "METADATA_DB_PROFILE",
    "COMPOSE_PROFILES",
    "STACK_VERSION",
    "MEM_LIMIT",
    *SECRET_ENV_KEYS,
    "ES_HOST",
    "ES_PORT",
    "MYSQL_HOST",
    "MYSQL_PORT",
    "MINIO_HOST",
    "MINIO_PORT",
    "MINIO_CONSOLE_PORT",
    "MINIO_USER",
    "KVROCKS_HOST",
    "KVROCKS_PORT",
    "NATS_HOST",
    "NATS_PORT",
    "NATS_MONITORING_PORT",
    "SVR_WEB_HTTP_PORT",
    "SVR_WEB_HTTPS_PORT",
    "SVR_HTTP_PORT",
    "ADMIN_SVR_HTTP_PORT",
    "ALLOW_ANY_HOST",
    "REGISTER_ENABLED",
    "ENABLE_REGISTER",
)


class BootstrapError(RuntimeError):
    pass


class PdfUnavailable(BootstrapError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        raise BootstrapError(f"redirect blocked (HTTP {code})")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _write_once(path: Path, data: bytes | str, mode: int = 0o600) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = data.encode("utf-8") if isinstance(data, str) else data
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    except FileExistsError:
        return False
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(path, mode)
        except OSError:
            pass
        return True
    except Exception:
        try:
            path.unlink()
        except OSError:
            pass
        raise


def _env_values(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def _redact(text: str, values: dict[str, str]) -> str:
    secret_values = [values[k] for k in SECRET_ENV_KEYS if values.get(k)]
    for secret_value in sorted(secret_values, key=len, reverse=True):
        text = text.replace(secret_value, "[REDACTED]")
    return re.sub(r"(?i)Bearer\s+\S+", "Bearer [REDACTED]", text)


def _no_proxy_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        NoRedirect(),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
    )


def _validate_download_url(url: str, host: str, path_prefix: str) -> None:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != host or parsed.username or parsed.password:
        raise BootstrapError(f"unexpected download URL host: {parsed.hostname!r}")
    if parsed.port not in (None, 443) or not parsed.path.startswith(path_prefix):
        raise BootstrapError("unexpected download URL path")


def download_verified(
    url: str,
    target: Path,
    expected_sha256: str,
    *,
    allowed_host: str,
    allowed_path_prefix: str,
    timeout: float = 120,
    max_bytes: int = 200 * 1024 * 1024,
    opener_factory: Callable[[], Any] | None = None,
) -> Path:
    _validate_download_url(url, allowed_host, allowed_path_prefix)
    if target.exists():
        _verify_file(target, expected_sha256)
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f".{target.name}.part-{secrets_mod.token_hex(8)}")
    digest = hashlib.sha256()
    total = 0
    request = urllib.request.Request(url, headers={"User-Agent": "ragflow-practice-bootstrap/1.0"})
    opener = (opener_factory or _no_proxy_opener)()
    try:
        with opener.open(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            if status != 200:
                raise BootstrapError(f"download returned HTTP {status}")
            with temp.open("wb") as handle:
                while True:
                    block = response.read(1024 * 1024)
                    if not block:
                        break
                    total += len(block)
                    if total > max_bytes:
                        raise BootstrapError("download exceeds size limit")
                    digest.update(block)
                    handle.write(block)
        if digest.hexdigest() != expected_sha256.lower():
            raise BootstrapError(
                f"SHA-256 mismatch for {url}: expected {expected_sha256.lower()}, got {digest.hexdigest()}"
            )
        if target.exists():
            raise BootstrapError(f"refusing to overwrite existing file: {target}")
        os.replace(temp, target)
        return target
    finally:
        if temp.exists():
            temp.unlink()


def _verify_file(path: Path, expected_sha256: str) -> str:
    if not path.is_file():
        raise BootstrapError(f"file not found: {path}")
    actual = _sha256_file(path)
    if actual != expected_sha256.lower():
        raise BootstrapError(f"SHA-256 mismatch for {path}: expected {expected_sha256.lower()}, got {actual}")
    return actual


def safe_extract_docker(archive_path: Path, dest_dir: Path, *, max_files: int = 5000, max_bytes: int = 256 * 1024 * 1024) -> int:
    """Extract only the archive's docker/ subtree, refusing links/traversal/case collisions."""
    if dest_dir.exists():
        raise BootstrapError(f"refusing to overwrite existing directory: {dest_dir}")
    temp_dir = Path(tempfile.mkdtemp(prefix=".docker-extract-", dir=str(dest_dir.parent)))
    root_prefix: str | None = None
    seen_lower: dict[str, str] = {}
    extracted_files = 0
    extracted_bytes = 0
    try:
        with tarfile.open(archive_path, "r:gz") as tar:
            for member in tar.getmembers():
                name = member.name
                if not name or "\\" in name or name.startswith("/"):
                    raise BootstrapError("unsafe archive member path")
                path = PurePosixPath(name)
                if path.is_absolute() or any(part in ("..", ".", "") for part in name.rstrip("/").split("/")):
                    raise BootstrapError(f"unsafe archive member path: {name!r}")
                parts = path.parts
                if len(parts) < 2 or parts[1] != "docker":
                    continue
                if root_prefix is None:
                    root_prefix = parts[0]
                elif parts[0] != root_prefix:
                    raise BootstrapError("archive contains multiple top-level roots")
                rel_parts = parts[2:]
                if not rel_parts:
                    continue
                if rel_parts == (".env",):
                    continue
                if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                    raise BootstrapError(f"unsafe archive member type: {name!r}")
                if not (member.isfile() or member.isdir()):
                    continue
                rel = "/".join(rel_parts)
                lower = rel.lower()
                if lower in seen_lower and seen_lower[lower] != rel:
                    raise BootstrapError(f"case collision in archive: {seen_lower[lower]!r} vs {rel!r}")
                seen_lower[lower] = rel
                target = temp_dir.joinpath(*rel_parts)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                extracted_files += 1
                extracted_bytes += member.size
                if extracted_files > max_files or extracted_bytes > max_bytes:
                    raise BootstrapError("archive extraction exceeds safety limits")
                target.parent.mkdir(parents=True, exist_ok=True)
                source = tar.extractfile(member)
                if source is None:
                    raise BootstrapError(f"cannot read archive member: {name!r}")
                with source, target.open("wb") as handle:
                    shutil.copyfileobj(source, handle, length=1024 * 1024)
                os.chmod(target, 0o755 if member.mode & 0o111 else 0o644)
        missing = [rel for rel in REQUIRED_DOCKER_FILES if not (temp_dir / rel).is_file()]
        if missing:
            raise BootstrapError("archive docker/ is missing required files: " + ", ".join(missing))
        if dest_dir.exists():
            raise BootstrapError(f"refusing to overwrite existing directory: {dest_dir}")
        os.rename(temp_dir, dest_dir)
        return extracted_files
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


def _env_lines() -> str:
    values = {
        "RAGFLOW_IMAGE": f"infiniflow/ragflow:{VERSION}",
        "DOC_ENGINE": "elasticsearch",
        "DB_TYPE": "mysql",
        "DEVICE": "cpu",
        "METADATA_DB_PROFILE": "mysql",
        "COMPOSE_PROFILES": "elasticsearch,cpu,metadata-mysql",
        "STACK_VERSION": "8.11.3",
        "ES_HOST": "es01",
        "ES_PORT": "1200",
        "ELASTIC_PASSWORD": secrets_mod.token_hex(24),
        "MEM_LIMIT": "8073741824",
        "MYSQL_HOST": "mysql",
        "MYSQL_DBNAME": "rag_flow",
        "MYSQL_PORT": "3306",
        "MYSQL_PASSWORD": secrets_mod.token_hex(24),
        "MINIO_HOST": "minio",
        "MINIO_PORT": "9000",
        "MINIO_CONSOLE_PORT": "9001",
        "MINIO_USER": "rag_flow",
        "MINIO_PASSWORD": secrets_mod.token_hex(24),
        "KVROCKS_HOST": "kvrocks",
        "KVROCKS_PORT": "6379",
        "REDIS_PASSWORD": secrets_mod.token_hex(24),
        "NATS_HOST": "nats",
        "NATS_PORT": "4222",
        "NATS_MONITORING_PORT": "8222",
        "SVR_WEB_HTTP_PORT": "80",
        "SVR_WEB_HTTPS_PORT": "443",
        "SVR_HTTP_PORT": "9380",
        "ADMIN_SVR_HTTP_PORT": "9381",
        "ADMIN_DEFAULT_PASSWORD": secrets_mod.token_hex(16),
        "RAGFLOW_CONNECTOR_KEY": base64.b64encode(os.urandom(32)).decode("ascii"),
        "ALLOW_ANY_HOST": "0",
        "REGISTER_ENABLED": "0",
        "ENABLE_REGISTER": "0",
        "TZ": "UTC",
        "OS_PORT": "1201",
        "OPENSEARCH_PASSWORD": secrets_mod.token_hex(24),
        "TEI_IMAGE_CPU": "infiniflow/text-embeddings-inference:cpu-1.8",
        "TEI_IMAGE_GPU": "infiniflow/text-embeddings-inference:1.8",
        "TEI_MODEL": "Qwen/Qwen3-Embedding-0.6B",
        "INFINITY_THRIFT_PORT": "23817",
        "INFINITY_HTTP_PORT": "23820",
        "INFINITY_PSQL_PORT": "5432",
        "SERENEDB_PASSWORD": secrets_mod.token_hex(24),
        "SERENEDB_PORT": "7890",
        "VB_USERNAME": "ragflow",
        "VB_PASSWORD": "Ragflow_" + secrets_mod.token_hex(12),
        "USE_DOCLING": "false",
        "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1",
        "THREAD_POOL_MAX_WORKERS": "128",
        "DISABLE_PASSWORD_LOGIN": "false",
    }
    lines = [f"# Generated locally by deploy/bootstrap.py; NEVER commit this file."]
    lines.extend(f"{key}={values[key]}" for key in values)
    return "\n".join(lines) + "\n"


def ensure_env(docker_dir: Path) -> bool:
    env_path = docker_dir / ".env"
    if env_path.exists():
        values = _env_values(env_path)
        missing = [key for key in ENV_REQUIRED_KEYS if not values.get(key)]
        if missing:
            raise BootstrapError("existing docker/.env is missing required keys: " + ", ".join(missing))
        weak = {
            "ELASTIC_PASSWORD": "infini_rag_flow",
            "MYSQL_PASSWORD": "infini_rag_flow",
            "MINIO_PASSWORD": "infini_rag_flow",
            "REDIS_PASSWORD": "infini_rag_flow",
            "ADMIN_DEFAULT_PASSWORD": "admin",
        }
        for key, bad_value in weak.items():
            if values.get(key) == bad_value:
                raise BootstrapError(f"existing docker/.env still has an unsafe default for {key}; refusing to overwrite")
        return False
    created = _write_once(env_path, _env_lines(), 0o600)
    if not created:
        return ensure_env(docker_dir)
    return True


def override_yaml() -> str:
    return """# Generated by deploy/bootstrap.py: publish RAGFlow only on loopback; hide DBs.
services:
  ragflow-cpu:
    ports: !override
      - "127.0.0.1:${SVR_WEB_HTTP_PORT}:80"
      - "127.0.0.1:${SVR_WEB_HTTPS_PORT}:443"
      - "127.0.0.1:${SVR_HTTP_PORT}:9380"
      - "127.0.0.1:${ADMIN_SVR_HTTP_PORT}:9381"
  es01:
    ports: !reset []
  mysql:
    ports: !reset []
  minio:
    ports: !reset []
  kvrocks:
    ports: !reset []
  nats:
    ports: !reset []
"""


def ensure_override(docker_dir: Path) -> bool:
    return _write_once(docker_dir / "compose.local.yml", override_yaml(), 0o644)


def _state_path(deploy_dir: Path) -> Path:
    return deploy_dir / "state.json"


def ensure_extracted(deploy_dir: Path, archive_override: Path | None = None) -> tuple[Path, str, str]:
    docker_dir = deploy_dir / "docker"
    state_path = _state_path(deploy_dir)
    if docker_dir.exists():
        if not state_path.is_file():
            raise BootstrapError("existing docker/ directory has no bootstrap state; refusing to overwrite")
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if state.get("version") != VERSION or state.get("archive_sha256") != ARCHIVE_SHA256:
            raise BootstrapError("existing docker/ state does not match pinned release; refusing to overwrite")
        missing = [rel for rel in REQUIRED_DOCKER_FILES if not (docker_dir / rel).is_file()]
        if missing:
            raise BootstrapError("existing docker/ directory is incomplete: " + ", ".join(missing))
        return docker_dir, "reused", "reused"

    if archive_override is not None:
        archive_path = archive_override
        _verify_file(archive_path, ARCHIVE_SHA256)
        archive_status = "provided"
    else:
        archive_path = deploy_dir / "downloads" / f"ragflow-{VERSION}.tar.gz"
        if archive_path.exists():
            _verify_file(archive_path, ARCHIVE_SHA256)
            archive_status = "cached"
        else:
            download_verified(
                ARCHIVE_URL,
                archive_path,
                ARCHIVE_SHA256,
                allowed_host="codeload.github.com",
                allowed_path_prefix="/infiniflow/ragflow/tar.gz/",
            )
            archive_status = "downloaded"

    files = safe_extract_docker(archive_path, docker_dir)
    state = {
        "version": VERSION,
        "commit": COMMIT,
        "archive_sha256": ARCHIVE_SHA256,
        "docker_files": files,
    }
    _write_once(state_path, json.dumps(state, indent=2) + "\n", 0o644)
    return docker_dir, archive_status, "extracted"


def expected_pdf_sha256(root: Path = ROOT) -> str:
    questions = root / "evaluation" / "questions.md"
    if not questions.is_file():
        raise BootstrapError("evaluation/questions.md not found; cannot verify PDF SHA-256")
    match = re.search(r"SHA-256\s+`([0-9a-fA-F]{64})`", questions.read_text(encoding="utf-8"))
    if not match:
        raise BootstrapError("expected PDF SHA-256 not found in evaluation/questions.md")
    value = match.group(1).lower()
    if value != PDF_SHA256:
        raise BootstrapError("PDF SHA-256 in evaluation/questions.md differs from the pinned bootstrap value")
    return value


def _install_pdf_bytes(target: Path, data: bytes, expected_sha: str) -> None:
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected_sha:
        raise PdfUnavailable(f"PDF SHA-256 mismatch: expected {expected_sha}, got {actual}")
    if target.exists():
        _verify_file(target, expected_sha)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError:
        _verify_file(target, expected_sha)
        return
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        try:
            target.unlink()
        except OSError:
            pass
        raise


def _manual_pdf_hint(root: Path = ROOT) -> str:
    return (
        f"download {PDF_URL} with SHA-256 {PDF_SHA256}, copy it to a trusted local path, then run: "
        f"python3 deploy/bootstrap.py fetch-pdf --manual-file /path/to/Standart_provedeniya_kontrolnogo_meropriyatiya.pdf"
    )


def ensure_pdf(*, manual_file: Path | None = None, allow_download: bool = True, timeout: float = 20, root: Path = ROOT) -> dict[str, Any]:
    expected = expected_pdf_sha256(root)
    target = root / PDF_REL_PATH
    if target.exists():
        _verify_file(target, expected)
        return {"status": "verified", "path": PDF_REL_PATH, "sha256": expected}
    if manual_file is not None:
        manual_path = Path(manual_file)
        if not manual_path.is_file():
            raise PdfUnavailable(f"manual PDF not found: {manual_path}")
        data = manual_path.read_bytes()
        if len(data) > 20 * 1024 * 1024:
            raise PdfUnavailable("manual PDF is unexpectedly large")
        _install_pdf_bytes(target, data, expected)
        return {"status": "installed_manual", "path": PDF_REL_PATH, "sha256": expected, "source": str(manual_path)}
    if not allow_download:
        raise PdfUnavailable("PDF download skipped: " + _manual_pdf_hint(root))
    _validate_download_url(PDF_URL, "www.ksp43.ru", "/assets/files/")
    temp = target.with_name(f".{target.name}.part-{secrets_mod.token_hex(8)}")
    target.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    total = 0
    opener = _no_proxy_opener()
    request = urllib.request.Request(PDF_URL, headers={"User-Agent": "ragflow-practice-bootstrap/1.0"})
    try:
        with opener.open(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            if status != 200:
                raise PdfUnavailable(f"official PDF download returned HTTP {status}")
            with temp.open("wb") as handle:
                while True:
                    block = response.read(1024 * 1024)
                    if not block:
                        break
                    total += len(block)
                    if total > 20 * 1024 * 1024:
                        raise PdfUnavailable("official PDF exceeds size limit")
                    digest.update(block)
                    handle.write(block)
        if digest.hexdigest() != expected:
            raise PdfUnavailable(f"official PDF SHA-256 mismatch: expected {expected}, got {digest.hexdigest()}")
        if target.exists():
            raise PdfUnavailable(f"refusing to overwrite existing PDF: {target}")
        os.replace(temp, target)
        return {"status": "downloaded", "path": PDF_REL_PATH, "sha256": expected}
    except (BootstrapError, urllib.error.URLError, TimeoutError, OSError) as exc:
        if isinstance(exc, PdfUnavailable):
            raise
        raise PdfUnavailable(f"official PDF unavailable: {exc}; " + _manual_pdf_hint(root)) from None
    finally:
        if temp.exists():
            temp.unlink()


def prepare_runtime(
    deploy_dir: Path = DEFAULT_DEPLOY_DIR,
    *,
    archive_override: Path | None = None,
    skip_pdf: bool = False,
    pdf_timeout: float = 20,
) -> dict[str, Any]:
    deploy_dir = Path(deploy_dir)
    deploy_dir.mkdir(parents=True, exist_ok=True)
    docker_dir, archive_status, docker_status = ensure_extracted(deploy_dir, archive_override)
    env_created = ensure_env(docker_dir)
    override_created = ensure_override(docker_dir)
    pdf_status: dict[str, Any]
    if skip_pdf:
        pdf_status = {"status": "skipped", "path": PDF_REL_PATH}
    else:
        try:
            pdf_status = ensure_pdf(allow_download=True, timeout=pdf_timeout)
        except PdfUnavailable as exc:
            pdf_status = {
                "status": "blocker_manual_required",
                "path": PDF_REL_PATH,
                "error": str(exc),
            }
    return {
        "ok": True,
        "stage": "B",
        "version": VERSION,
        "commit": COMMIT,
        "deploy_dir": str(deploy_dir),
        "docker_dir": str(docker_dir),
        "archive": archive_status,
        "docker": docker_status,
        "env": "created" if env_created else "reused",
        "compose_override": "created" if override_created else "reused",
        "pdf": pdf_status,
    }


def _compose_prefix(deploy_dir: Path, project_name: str) -> tuple[list[str], Path]:
    docker_dir = Path(deploy_dir) / "docker"
    env_path = docker_dir / ".env"
    override_path = docker_dir / "compose.local.yml"
    if not env_path.is_file() or not override_path.is_file():
        raise BootstrapError(f"runtime is not prepared under {deploy_dir}; run prepare first")
    if shutil.which("docker") is None:
        raise BootstrapError("docker CLI not found")
    command = [
        "docker", "compose",
        "-p", project_name,
        "--env-file", str(env_path),
        "-f", str(docker_dir / "docker-compose.yml"),
        "-f", str(override_path),
    ]
    return command, docker_dir


def _run_compose(deploy_dir: Path, project_name: str, args: list[str], *, timeout: float | None = 300) -> subprocess.CompletedProcess[str]:
    command, docker_dir = _compose_prefix(deploy_dir, project_name)
    env_values = _env_values(docker_dir / ".env")
    try:
        result = subprocess.run(command + args, cwd=str(docker_dir), text=True, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BootstrapError(f"docker compose failed: {exc}") from None
    if result.returncode != 0:
        detail = _redact((result.stderr or result.stdout or "").strip(), env_values)[:1500]
        raise BootstrapError(f"docker compose {' '.join(args)} failed (exit {result.returncode}): {detail}")
    return result


def validate_compose_config(config: dict[str, Any], enabled_profiles: set[str]) -> dict[str, Any]:
    if not isinstance(config, dict) or not isinstance(config.get("services"), dict):
        raise BootstrapError("compose config has no services object")
    services = config["services"]
    active: dict[str, Any] = {}
    for name, service in services.items():
        if not isinstance(service, dict):
            continue
        profiles = set(str(p) for p in (service.get("profiles") or []))
        if profiles and not (profiles & enabled_profiles):
            continue
        active[name] = service
    if set(active) != ACTIVE_SERVICES:
        raise BootstrapError(f"unexpected active compose services: {sorted(active)}")
    for name, service in active.items():
        if service.get("privileged") is True:
            raise BootstrapError(f"{name}: privileged mode is forbidden")
        if service.get("network_mode") == "host":
            raise BootstrapError(f"{name}: host network is forbidden")
        if service.get("gpus") or (service.get("deploy", {}).get("resources", {}).get("reservations", {}).get("devices")):
            raise BootstrapError(f"{name}: GPU reservation is forbidden")
        for volume in service.get("volumes") or []:
            source = volume.get("source", "") if isinstance(volume, dict) else str(volume)
            target = volume.get("target", "") if isinstance(volume, dict) else ""
            if "docker.sock" in source or "docker.sock" in target:
                raise BootstrapError(f"{name}: docker.sock mount is forbidden")
        ports = service.get("ports") or []
        if name != "ragflow-cpu":
            if ports:
                raise BootstrapError(f"{name}: internal service port must not be published")
            continue
        if not ports:
            raise BootstrapError("ragflow-cpu must publish loopback ports")
        for port in ports:
            host_ip = port.get("host_ip") if isinstance(port, dict) else None
            if host_ip not in ("127.0.0.1", "::1"):
                raise BootstrapError(f"ragflow-cpu port is not loopback-only: {port}")
    return {"active_services": sorted(active), "ragflow_ports": len(active["ragflow-cpu"].get("ports") or [])}


def check_config(deploy_dir: Path, project_name: str) -> dict[str, Any]:
    env_values = _env_values(Path(deploy_dir) / "docker" / ".env")
    enabled_profiles = {p.strip() for p in env_values.get("COMPOSE_PROFILES", "").split(",") if p.strip()}
    try:
        result = _run_compose(deploy_dir, project_name, ["config", "--format", "json"])
        config = json.loads(result.stdout)
    except BootstrapError as exc:
        if "format" not in str(exc) and "unknown" not in str(exc).lower():
            raise
        _run_compose(deploy_dir, project_name, ["config", "--quiet"])
        return {"ok": True, "validated": "quiet-only", "profiles": sorted(enabled_profiles)}
    summary = validate_compose_config(config, enabled_profiles)
    return {"ok": True, "validated": "json", "profiles": sorted(enabled_profiles), **summary}


def _http_health(url: str, timeout: float = 5) -> tuple[bool, str]:
    try:
        with _no_proxy_opener().open(url, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            body = response.read(4096).decode("utf-8", errors="replace").strip()
            return status == 200, f"HTTP {status} {body[:300]}"
    except Exception as exc:
        return False, type(exc).__name__


def _health_urls(deploy_dir: Path) -> list[str]:
    values = _env_values(Path(deploy_dir) / "docker" / ".env")
    http_port = values.get("SVR_WEB_HTTP_PORT", "80")
    admin_port = values.get("ADMIN_SVR_HTTP_PORT", "9381")
    return [f"http://127.0.0.1:{http_port}/api/v1/system/healthz", f"http://127.0.0.1:{admin_port}/healthz"]


def wait_health(deploy_dir: Path, timeout: float = 300, interval: float = 5) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: list[dict[str, Any]] = []
    while True:
        last = []
        for url in _health_urls(deploy_dir):
            ok, detail = _http_health(url)
            last.append({"url": url, "ok": ok, "detail": detail})
        if all(item["ok"] for item in last):
            return {"ok": True, "checks": last}
        if time.monotonic() >= deadline:
            raise BootstrapError(f"health timeout after {timeout:.0f}s: {last}")
        time.sleep(interval)


def cmd_prepare(args: argparse.Namespace) -> int:
    deploy_dir = Path(args.deploy_dir)
    summary = prepare_runtime(
        deploy_dir,
        archive_override=Path(args.archive) if args.archive else None,
        skip_pdf=args.skip_pdf,
        pdf_timeout=args.pdf_timeout,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if summary["pdf"].get("status") == "blocker_manual_required":
        return 2
    return 0


def cmd_fetch_pdf(args: argparse.Namespace) -> int:
    manual = Path(args.manual_file) if args.manual_file else None
    result = ensure_pdf(manual_file=manual, allow_download=manual is None, timeout=args.pdf_timeout)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_check_config(args: argparse.Namespace) -> int:
    result = check_config(Path(args.deploy_dir), args.project_name)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_up(args: argparse.Namespace) -> int:
    deploy_dir = Path(args.deploy_dir)
    prepare_runtime(deploy_dir, archive_override=Path(args.archive) if args.archive else None, skip_pdf=True)
    check_config(deploy_dir, args.project_name)
    _run_compose(deploy_dir, args.project_name, ["up", "-d"], timeout=None)
    health = wait_health(deploy_dir, timeout=args.health_timeout, interval=args.health_interval)
    print(json.dumps({"ok": True, "project": args.project_name, "deploy_dir": str(deploy_dir), "health": health}, ensure_ascii=False, indent=2))
    return 0


def cmd_down(args: argparse.Namespace) -> int:
    _run_compose(Path(args.deploy_dir), args.project_name, ["down"], timeout=300)
    print(json.dumps({"ok": True, "project": args.project_name, "volumes": "preserved"}, ensure_ascii=False, indent=2))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    deploy_dir = Path(args.deploy_dir)
    ps = _run_compose(deploy_dir, args.project_name, ["ps"], timeout=60)
    checks = []
    for url in _health_urls(deploy_dir):
        ok, detail = _http_health(url)
        checks.append({"url": url, "ok": ok, "detail": detail})
    print(json.dumps({"ok": all(c["ok"] for c in checks), "project": args.project_name, "ps": ps.stdout.strip(), "checks": checks}, ensure_ascii=False, indent=2))
    return 0 if all(c["ok"] for c in checks) else 1


def cmd_logs(args: argparse.Namespace) -> int:
    result = _run_compose(Path(args.deploy_dir), args.project_name, ["logs", "--tail", str(args.tail), "ragflow-cpu"], timeout=60)
    print(result.stdout, end="")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    deploy_dir = Path(args.deploy_dir)
    issues: list[str] = []
    info: dict[str, Any] = {"deploy_dir": str(deploy_dir), "project": args.project_name, "version": VERSION}
    for tool in ("docker",):
        if shutil.which(tool) is None:
            issues.append(f"{tool} CLI not found")
    if shutil.which("docker"):
        result = subprocess.run(["docker", "compose", "version"], text=True, capture_output=True)
        info["compose_version"] = (result.stdout or result.stderr).strip()
        if result.returncode != 0:
            issues.append("docker compose plugin is unavailable")
    docker_dir = deploy_dir / "docker"
    info["runtime_prepared"] = (docker_dir / "docker-compose.yml").is_file() and (docker_dir / ".env").is_file()
    if not info["runtime_prepared"]:
        issues.append("runtime not prepared; run: python3 deploy/bootstrap.py prepare")
    else:
        try:
            env_created = ensure_env(docker_dir)
            ensure_override(docker_dir)
            info["env"] = "created" if env_created else "present"
        except BootstrapError as exc:
            issues.append(str(exc))
        env_path = docker_dir / ".env"
        if os.name != "nt" and env_path.is_file() and (env_path.stat().st_mode & 0o077):
            issues.append("docker/.env permissions are too broad (expected 600)")
        try:
            info["config"] = check_config(deploy_dir, args.project_name)
        except BootstrapError as exc:
            issues.append(str(exc))
    try:
        expected_pdf_sha256()
        target = ROOT / PDF_REL_PATH
        if target.is_file():
            info["pdf"] = "verified" if _sha256_file(target) == PDF_SHA256 else "wrong_sha_blocker"
            if info["pdf"] != "verified":
                issues.append("PDF exists but SHA-256 is wrong; refusing to overwrite")
        else:
            info["pdf"] = "missing_blocker"
            issues.append("PDF missing: " + _manual_pdf_hint())
    except BootstrapError as exc:
        issues.append(str(exc))
    info["issues"] = issues
    info["ok"] = not issues
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0 if info["ok"] else 1


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--deploy-dir", default=os.environ.get("RAGFLOW_DEPLOY_DIR", str(DEFAULT_DEPLOY_DIR)))
    common.add_argument("--project-name", default=os.environ.get("RAGFLOW_PROJECT", DEFAULT_PROJECT))
    parser = argparse.ArgumentParser(description=__doc__, parents=[common])
    sub = parser.add_subparsers(dest="command")
    p_prepare = sub.add_parser("prepare", parents=[common], help="verify release, extract docker/, create local secrets/config")
    p_prepare.add_argument("--archive", help="local official archive path (SHA-256 still verified)")
    p_prepare.add_argument("--skip-pdf", action="store_true")
    p_prepare.add_argument("--pdf-timeout", type=float, default=20)
    p_prepare.set_defaults(func=cmd_prepare)
    p_pdf = sub.add_parser("fetch-pdf", parents=[common], help="fetch official PDF or verify a manual copy")
    p_pdf.add_argument("--manual-file")
    p_pdf.add_argument("--pdf-timeout", type=float, default=20)
    p_pdf.set_defaults(func=cmd_fetch_pdf)
    p_check = sub.add_parser("check-config", parents=[common], help="validate docker compose config safely")
    p_check.set_defaults(func=cmd_check_config)
    p_up = sub.add_parser("up", parents=[common], help="prepare, validate and start the separate CPU stack")
    p_up.add_argument("--archive")
    p_up.add_argument("--health-timeout", type=float, default=300)
    p_up.add_argument("--health-interval", type=float, default=5)
    p_up.set_defaults(func=cmd_up)
    p_down = sub.add_parser("down", parents=[common], help="stop stack WITHOUT deleting volumes")
    p_down.set_defaults(func=cmd_down)
    p_status = sub.add_parser("status", parents=[common], help="show compose ps and HTTP health")
    p_status.set_defaults(func=cmd_status)
    p_logs = sub.add_parser("logs", parents=[common], help="show recent ragflow-cpu logs")
    p_logs.add_argument("--tail", type=int, default=200)
    p_logs.set_defaults(func=cmd_logs)
    p_doctor = sub.add_parser("doctor", parents=[common], help="diagnose prepare/config/PDF issues")
    p_doctor.set_defaults(func=cmd_doctor)
    return parser


def main(argv: list[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if not args_list:
        args_list = ["prepare"]
    parser = build_parser()
    args = parser.parse_args(args_list)
    if not getattr(args, "func", None):
        parser.print_help()
        return 2
    try:
        return int(args.func(args))
    except (BootstrapError, OSError, json.JSONDecodeError) as exc:
        deploy_dir = Path(getattr(args, "deploy_dir", str(DEFAULT_DEPLOY_DIR)))
        values = _env_values(deploy_dir / "docker" / ".env")
        print(json.dumps({"ok": False, "error": _redact(str(exc), values)}, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
