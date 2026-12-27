#!/usr/bin/env python3
"""Shared stdlib-only helpers for the RAGFlow v1.1.0 practice scripts.

Secrets are loaded from the repository .env (or environment), kept in memory,
and never included in diagnostics or JSON output.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import secrets
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]
DATASET_NAME = "КСП Кировской области"
PARSER_ID = "laws"
LANGUAGE = "Russian"
PDF_REL_PATH = "data/ksp-kirov/Standart_provedeniya_kontrolnogo_meropriyatiya.pdf"
PDF_FILENAME = Path(PDF_REL_PATH).name
EMBEDDING_MODEL = "qwen3-embedding-8b"
JEV_NEEDLE = "jev"
OPENCODE_USAGE_URL = "https://opencode.ai/inference/go/v1/usage"
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
DEFAULT_TIMEOUT = 60
POLL_INTERVAL = 5
PARSE_TIMEOUT = 900

SENSITIVE_KEY_RE = re.compile(
    r"(^|_)(api_?key|api_?token|authorization|password|secret|credential|"
    r"private_?key|access_?key|refresh_?token|access_?token)($|_)",
    re.IGNORECASE,
)


class BlockerError(RuntimeError):
    """A condition that must stop the workflow without a fallback."""


class ApiError(BlockerError):
    """An HTTP or RAGFlow API error with a sanitized message."""

    def __init__(self, message: str, *, status: int | None = None, code: Any = None):
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class Config:
    ragflow_base_url: str
    ragflow_api_key: str
    opencode_api_key: str = ""

    @property
    def secrets(self) -> tuple[str, ...]:
        return tuple(s for s in (self.ragflow_api_key, self.opencode_api_key) if s)


def redact_text(text: Any, secret_values: Iterable[str] = ()) -> str:
    value = str(text)
    for secret in sorted((s for s in secret_values if s), key=len, reverse=True):
        value = value.replace(secret, "[REDACTED]")
    value = re.sub(r"(?i)Bearer\s+[A-Za-z0-9._~+/=-]+", "Bearer [REDACTED]", value)
    value = re.sub(r"\b(?:sk|pk|ghp|gho|glpat|xox[baprs])[-_][A-Za-z0-9._-]{8,}", "[REDACTED]", value)
    return value


def redact_obj(value: Any, secret_values: Iterable[str] = ()) -> Any:
    secrets_tuple = tuple(secret_values)
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if SENSITIVE_KEY_RE.search(key_str):
                out[key_str] = "[REDACTED]"
            else:
                out[key_str] = redact_obj(item, secrets_tuple)
        return out
    if isinstance(value, (list, tuple)):
        return [redact_obj(item, secrets_tuple) for item in value]
    if isinstance(value, str):
        return redact_text(value, secrets_tuple)
    return value


def emit(payload: Any, secret_values: Iterable[str] = ()) -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    print(json.dumps(redact_obj(payload, secret_values), ensure_ascii=False, indent=2))


def load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key] = value
    return values


def _is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def normalize_loopback_base_url(raw: str) -> str:
    raw = (raw or "").strip()
    parts = urllib.parse.urlsplit(raw)
    if parts.scheme not in {"http", "https"}:
        raise BlockerError("RAGFLOW_BASE_URL must use http or https")
    if parts.username or parts.password:
        raise BlockerError("RAGFLOW_BASE_URL must not contain credentials")
    if parts.query or parts.fragment:
        raise BlockerError("RAGFLOW_BASE_URL must not contain query or fragment")
    if not _is_loopback_host(parts.hostname):
        raise BlockerError("RAGFLOW_BASE_URL must point to a loopback IP address")
    try:
        port = parts.port
    except ValueError as exc:
        raise BlockerError("RAGFLOW_BASE_URL has an invalid port") from exc
    host = parts.hostname or ""
    host_part = f"[{host}]" if ":" in host else host
    netloc = f"{host_part}:{port}" if port else host_part
    path = parts.path.rstrip("/")
    return urllib.parse.urlunsplit((parts.scheme, netloc, path, "", ""))


def load_config(
    *,
    require_ragflow: bool = True,
    require_opencode: bool = False,
    env_path: Path | None = None,
) -> Config:
    env_file = env_path or (ROOT / ".env")
    values = load_env_file(env_file)

    def get(name: str) -> str:
        return os.environ.get(name) or values.get(name, "")

    ragflow_key = get("RAGFLOW_API_KEY").strip()
    opencode_key = get("OPENCODE_API_KEY").strip()
    base_url_raw = get("RAGFLOW_BASE_URL").strip()
    if require_ragflow:
        if not ragflow_key:
            raise BlockerError("RAGFLOW_API_KEY is missing in environment/.env")
        if not base_url_raw:
            raise BlockerError("RAGFLOW_BASE_URL is missing in environment/.env")
    if require_opencode and not opencode_key:
        raise BlockerError("OPENCODE_API_KEY is missing in environment/.env")
    base_url = normalize_loopback_base_url(base_url_raw) if base_url_raw else "http://127.0.0.1"
    return Config(base_url, ragflow_key, opencode_key)


def _validate_outbound_url(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.username or parts.password:
        raise BlockerError("outbound URL must not contain credentials")
    host = parts.hostname or ""
    if _is_loopback_host(host):
        if parts.scheme not in {"http", "https"}:
            raise BlockerError("loopback URL must use http or https")
        return
    if parts.scheme == "https" and host == "opencode.ai" and parts.path.startswith("/inference/go/"):
        if parts.port not in (None, 443):
            raise BlockerError("opencode.ai URL must use the default HTTPS port")
        return
    raise BlockerError("refusing outbound request to a non-allowlisted host")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        raise ApiError(f"redirect blocked (HTTP {code})", status=code)


def _open_url(method: str, url: str, headers: Mapping[str, str], body: bytes | None, timeout: float):
    request = urllib.request.Request(url, data=body, headers=dict(headers), method=method)
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirect(),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
    )
    with opener.open(request, timeout=timeout) as response:
        raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ApiError("response is too large")
        return response.status, dict(response.headers), raw


def _error_message_from_body(raw: bytes, status: int, secret_values: Sequence[str]) -> str:
    if not raw:
        return f"HTTP {status}"
    text = raw[:4096].decode("utf-8", errors="replace")
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            message = parsed.get("message") or parsed.get("error") or parsed.get("detail")
            if isinstance(message, dict):
                message = message.get("message") or json.dumps(message, ensure_ascii=False)
            if message:
                return redact_text(f"HTTP {status}: {message}", secret_values)[:600]
    except (ValueError, TypeError):
        pass
    return redact_text(f"HTTP {status}: {text.strip()[:300]}", secret_values)


def http_json(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    secret_values: Iterable[str] = (),
) -> tuple[int, Any]:
    _validate_outbound_url(url)
    secrets_tuple = tuple(secret_values)
    request_headers = {
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "User-Agent": "ragflow-practice-scripts/1.0",
        **dict(headers or {}),
    }
    try:
        status, _, raw = _open_url(method.upper(), url, request_headers, body, timeout)
    except ApiError:
        raise
    except urllib.error.HTTPError as exc:
        try:
            error_raw = exc.read(MAX_RESPONSE_BYTES)
        except Exception:
            error_raw = b""
        raise ApiError(_error_message_from_body(error_raw, exc.code, secrets_tuple), status=exc.code) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise ApiError(redact_text(f"request failed: {reason}", secrets_tuple)) from None
    if not 200 <= status < 300:
        raise ApiError(_error_message_from_body(raw, status, secrets_tuple), status=status)
    try:
        return status, json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        snippet = redact_text(raw[:300].decode("utf-8", errors="replace"), secrets_tuple)
        raise ApiError(f"invalid JSON response (HTTP {status}): {snippet}", status=status) from None


def build_query(params: Mapping[str, Any] | None) -> str:
    if not params:
        return ""
    cleaned: dict[str, Any] = {}
    for key, value in params.items():
        if value is None:
            continue
        if isinstance(value, bool):
            cleaned[key] = "true" if value else "false"
        elif isinstance(value, (list, tuple)):
            cleaned[key] = [str(v) for v in value]
        else:
            cleaned[key] = str(value)
    return urllib.parse.urlencode(cleaned, doseq=True)


def ragflow_request(
    config: Config,
    method: str,
    path: str,
    *,
    params: Mapping[str, Any] | None = None,
    json_body: Any = None,
    raw_body: bytes | None = None,
    content_type: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    if not path.startswith("/api/v1/"):
        raise BlockerError("RAGFlow request path must start with /api/v1/")
    normalize_loopback_base_url(config.ragflow_base_url)
    url = f"{config.ragflow_base_url.rstrip('/')}{path}"
    query = build_query(params)
    if query:
        url = f"{url}?{query}"
    headers: dict[str, str] = {}
    if config.ragflow_api_key:
        headers["Authorization"] = f"Bearer {config.ragflow_api_key}"
    body = raw_body
    if json_body is not None:
        body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    elif content_type:
        headers["Content-Type"] = content_type
    status, payload = http_json(
        method,
        url,
        headers=headers,
        body=body,
        timeout=timeout,
        secret_values=config.secrets,
    )
    if not isinstance(payload, dict):
        raise ApiError("RAGFlow returned a non-object JSON response", status=status)
    code = payload.get("code")
    if code is not None and code != 0:
        message = payload.get("message") or payload.get("error") or "RAGFlow API error"
        raise ApiError(
            redact_text(f"RAGFlow API code {code}: {message}", config.secrets)[:600],
            status=status,
            code=code,
        )
    return payload


class RagflowClient:
    def __init__(self, config: Config):
        self.config = config

    def request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        return ragflow_request(self.config, method, path, **kwargs)


def _data_list(payload: Any, list_keys: Sequence[str] = ("models", "items", "docs", "list")) -> list[Any]:
    if not isinstance(payload, Mapping):
        return []
    data = payload.get("data")
    if isinstance(data, list):
        return data
    if isinstance(data, Mapping):
        for key in list_keys:
            value = data.get(key)
            if isinstance(value, list):
                return value
    return []


def _model_name_strings(model: Mapping[str, Any]) -> list[str]:
    values: list[str] = []
    for key in ("model_name", "name", "llm_name", "model_id"):
        value = model.get(key)
        if isinstance(value, str) and value.strip():
            values.append(value.strip())
            base = value.split("__", 1)[0]
            if base != value:
                values.append(base)
    return values


def model_types(model: Mapping[str, Any]) -> set[str]:
    types: set[str] = set()
    raw = model.get("model_types")
    if isinstance(raw, list):
        types.update(str(item).lower() for item in raw)
    for key in ("model_type", "type"):
        value = model.get(key)
        if isinstance(value, str):
            types.update(part.strip().lower() for part in value.split(",") if part.strip())
    return types


def model_matches(model: Mapping[str, Any], needle: str, expected_types: set[str] | None = None) -> bool:
    needle_lower = needle.lower()
    if not any(needle_lower in value.lower() for value in _model_name_strings(model)):
        return False
    if expected_types:
        types = model_types(model)
        if types and not (types & expected_types):
            return False
    return True


def summarize_model(model: Mapping[str, Any], secret_values: Iterable[str] = ()) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for key in (
        "model_id",
        "name",
        "llm_name",
        "model_name",
        "provider_name",
        "model_provider",
        "instance_name",
        "model_instance",
        "model_type",
        "model_types",
        "status",
        "instance_status",
        "enable",
    ):
        if key in model and model[key] not in (None, "", []):
            summary[key] = model[key]
    return redact_obj(summary, secret_values)


def summarize_default_model(model: Mapping[str, Any], secret_values: Iterable[str] = ()) -> dict[str, Any]:
    keys = ("model_id", "model_type", "model_name", "model_provider", "model_instance", "enable", "status")
    return redact_obj({k: model[k] for k in keys if k in model}, secret_values)


def default_model_list(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    data = payload.get("data")
    if isinstance(data, Mapping) and isinstance(data.get("models"), list):
        return [item for item in data["models"] if isinstance(item, dict)]
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    return []


def model_list(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [item for item in _data_list(payload, ("models", "items", "list")) if isinstance(item, dict)]


def default_model_reference(model: Mapping[str, Any]) -> str | None:
    model_id = str(model.get("model_id") or "").strip()
    if model_id:
        return model_id
    name = str(model.get("model_name") or model.get("name") or "").strip()
    provider = str(model.get("model_provider") or model.get("provider_name") or "").strip()
    instance = str(model.get("model_instance") or model.get("instance_name") or "").strip()
    if name and provider:
        return f"{name}@{instance}@{provider}" if instance else f"{name}@{provider}"
    return None


def model_reference(model: Mapping[str, Any]) -> str | None:
    model_id = str(model.get("model_id") or "").strip()
    if re.fullmatch(r"[0-9a-fA-F]{32}", model_id):
        return model_id
    name = str(model.get("name") or model.get("model_name") or model.get("llm_name") or "").strip()
    if name and "__" in name:
        name = name.split("__", 1)[0]
    provider = str(model.get("provider_name") or model.get("model_provider") or "").strip()
    instance = str(model.get("instance_name") or model.get("model_instance") or "").strip()
    if name and provider:
        return f"{name}@{instance}@{provider}" if instance else f"{name}@{provider}"
    return model_id or None


def usage_summary(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise BlockerError("Go usage response is not an object")
    usage = raw.get("usage")
    if not isinstance(usage, Mapping):
        raise BlockerError("Go usage response has no usage object")
    meters: dict[str, Any] = {}
    ok = True
    for name in ("rolling", "weekly", "monthly"):
        item = usage.get(name)
        if not isinstance(item, Mapping):
            raise BlockerError(f"Go usage meter {name!r} is missing")
        status = item.get("status")
        percent = item.get("percent")
        meter = {
            "status": status,
            "percent": percent,
            "resetsAt": item.get("resetsAt"),
        }
        meters[name] = meter
        if status != "ok" or not isinstance(percent, (int, float)) or percent >= 100:
            ok = False
    return {"ok": ok, "meters": meters}


def fetch_go_usage(config: Config, *, timeout: float = 30) -> dict[str, Any]:
    if not config.opencode_api_key:
        raise BlockerError("OPENCODE_API_KEY is required for Go usage checks")
    status, payload = http_json(
        "GET",
        OPENCODE_USAGE_URL,
        headers={"Authorization": f"Bearer {config.opencode_api_key}"},
        timeout=timeout,
        secret_values=config.secrets,
    )
    if status != 200:
        raise ApiError(f"Go usage returned HTTP {status}", status=status)
    return usage_summary(payload)


def require_go_usage_ok(config: Config, stage: str, *, timeout: float = 30) -> dict[str, Any]:
    summary = fetch_go_usage(config, timeout=timeout)
    if not summary["ok"]:
        meters = ", ".join(
            f"{name}={m['status']}:{m['percent']}%" for name, m in summary["meters"].items()
        )
        raise BlockerError(f"Go usage is not ok before {stage}: {meters}")
    return summary


def dataset_list(payload: Mapping[str, Any]) -> tuple[list[dict[str, Any]], int | None]:
    data = payload.get("data")
    total = payload.get("total")
    if isinstance(total, int):
        pass
    elif isinstance(data, Mapping) and isinstance(data.get("total"), int):
        total = data["total"]
    else:
        total = None
    items = data if isinstance(data, list) else _data_list(payload, ("datasets", "items", "list"))
    return [item for item in items if isinstance(item, dict)], total


def list_datasets(client: RagflowClient, *, page_size: int = 100) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    page = 1
    while True:
        payload = client.request("GET", "/api/v1/datasets", params={"page": page, "page_size": page_size})
        items, total = dataset_list(payload)
        results.extend(items)
        if not items or len(items) < page_size:
            break
        if total is not None and len(results) >= total:
            break
        page += 1
    return results


def find_dataset(client: RagflowClient, name: str = DATASET_NAME) -> dict[str, Any] | None:
    matches = [item for item in list_datasets(client) if item.get("name") == name]
    if len(matches) > 1:
        raise BlockerError(f"multiple datasets named {name!r} exist; refusing to continue")
    return matches[0] if matches else None


def document_list(payload: Mapping[str, Any]) -> tuple[list[dict[str, Any]], int | None]:
    data = payload.get("data")
    total = payload.get("total")
    if isinstance(data, Mapping):
        if isinstance(data.get("total"), int):
            total = data["total"]
        docs = data.get("docs") or data.get("items") or data.get("list") or []
        return [item for item in docs if isinstance(item, dict)], total
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)], total
    return [], total


def list_documents(client: RagflowClient, dataset_id: str, *, page_size: int = 100) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    page = 1
    while True:
        payload = client.request(
            "GET",
            f"/api/v1/datasets/{dataset_id}/documents",
            params={"page": page, "page_size": page_size},
        )
        items, total = document_list(payload)
        results.extend(items)
        if not items or len(items) < page_size:
            break
        if total is not None and len(results) >= total:
            break
        page += 1
    return results


def find_document(client: RagflowClient, dataset_id: str, name: str = PDF_FILENAME) -> dict[str, Any] | None:
    matches = [item for item in list_documents(client, dataset_id) if item.get("name") == name]
    if len(matches) > 1:
        raise BlockerError(f"multiple documents named {name!r} exist; refusing to continue")
    return matches[0] if matches else None


def run_status(doc: Mapping[str, Any]) -> str:
    raw = doc.get("run")
    if raw in (None, ""):
        raw = doc.get("ingestion_status")
    text = str(raw or "").strip().upper()
    aliases = {
        "0": "UNSTART",
        "1": "RUNNING",
        "2": "CANCEL",
        "3": "DONE",
        "4": "FAIL",
        "5": "SCHEDULE",
        "COMPLETED": "DONE",
        "FAILED": "FAIL",
        "STOPPED": "CANCEL",
        "CANCELLED": "CANCEL",
        "CREATED": "SCHEDULE",
        "SCHEDULED": "SCHEDULE",
        "STOPPING": "RUNNING",
    }
    return aliases.get(text, text)


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def expected_pdf_sha256(root: Path = ROOT) -> str:
    questions = (root / "evaluation" / "questions.md").read_text(encoding="utf-8")
    match = re.search(r"SHA-256\s+`([0-9a-fA-F]{64})`", questions)
    if not match:
        raise BlockerError("expected PDF SHA-256 not found in evaluation/questions.md")
    return match.group(1).lower()


def verify_local_pdf(root: Path = ROOT) -> dict[str, Any]:
    path = root / PDF_REL_PATH
    if not path.is_file():
        raise BlockerError(f"PDF not found: {PDF_REL_PATH}")
    resolved = path.resolve()
    data_root = (root / "data" / "ksp-kirov").resolve()
    if data_root not in resolved.parents:
        raise BlockerError("PDF path escapes data/ksp-kirov")
    expected = expected_pdf_sha256(root)
    actual = file_sha256(resolved)
    if actual != expected:
        raise BlockerError(f"PDF SHA-256 mismatch: expected {expected}, got {actual}")
    return {"path": PDF_REL_PATH, "size": resolved.stat().st_size, "sha256": actual}


def check_no_llm_parser_config(parser_config: Any) -> list[str]:
    """Return reasons when parser_config enables automatic LLM/VLM/Extractor work."""
    reasons: list[str] = []
    if not isinstance(parser_config, Mapping):
        return reasons
    for component_id, raw_params in parser_config.items():
        if not isinstance(raw_params, Mapping):
            continue
        component_lower = str(component_id).lower()
        if component_lower.startswith("parser:"):
            if raw_params.get("enable_vision_enhancement") is True:
                reasons.append(f"{component_id}: enable_vision_enhancement=true")
            vlm = raw_params.get("vlm")
            if isinstance(vlm, Mapping) and str(vlm.get("llm_id") or "").strip():
                reasons.append(f"{component_id}: vlm.llm_id is set")
        if component_lower.startswith("extractor:") or component_lower.startswith("compiler:"):
            for group in ("keywords", "questions", "tags"):
                value = raw_params.get(group)
                if isinstance(value, Mapping):
                    top_n = value.get("top_n", 0)
                    if value.get("enabled") is True or (isinstance(top_n, (int, float)) and top_n > 0):
                        reasons.append(f"{component_id}: {group} enabled")
            for group in ("summary", "metadata"):
                value = raw_params.get(group)
                if isinstance(value, Mapping) and value.get("enabled") is True:
                    reasons.append(f"{component_id}: {group}.enabled=true")
    return reasons


def dataset_compatibility_issues(dataset: Mapping[str, Any]) -> list[str]:
    issues: list[str] = []
    if dataset.get("name") != DATASET_NAME:
        issues.append("name mismatch")
    if dataset.get("permission") != "me":
        issues.append(f"permission is {dataset.get('permission')!r}, expected 'me'")
    if dataset.get("parser_id") != PARSER_ID:
        issues.append(f"parser_id is {dataset.get('parser_id')!r}, expected {PARSER_ID!r}")
    if dataset.get("language") != LANGUAGE:
        issues.append(f"language is {dataset.get('language')!r}, expected {LANGUAGE!r}")
    embedding_ref = str(dataset.get("embedding_model") or dataset.get("embd_id") or "")
    if EMBEDDING_MODEL.lower() not in embedding_ref.lower():
        issues.append(f"embedding is {embedding_ref!r}, expected {EMBEDDING_MODEL!r}")
    issues.extend(check_no_llm_parser_config(dataset.get("parser_config")))
    return issues


def multipart_file_body(field_name: str, filename: str, content: bytes, content_type: str) -> tuple[bytes, str]:
    boundary = "----ragflow-practice-" + secrets.token_hex(16)
    header = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n"
    ).encode("utf-8")
    footer = f"\r\n--{boundary}--\r\n".encode("ascii")
    return header + content + footer, f"multipart/form-data; boundary={boundary}"


def document_status_snapshot(doc: Mapping[str, Any]) -> dict[str, Any]:
    keys = (
        "id",
        "name",
        "size",
        "run",
        "ingestion_status",
        "progress",
        "progress_msg",
        "chunk_count",
        "token_count",
        "status",
    )
    snapshot = {key: doc.get(key) for key in keys if key in doc}
    if "progress_msg" in snapshot and isinstance(snapshot["progress_msg"], str):
        snapshot["progress_msg"] = snapshot["progress_msg"][-2000:]
    return snapshot


def wait_for_document(
    client: RagflowClient,
    dataset_id: str,
    document_id: str,
    *,
    timeout: float = PARSE_TIMEOUT,
    poll_interval: float = POLL_INTERVAL,
    sleep: Callable[[float], None] | None = None,
    monotonic: Callable[[], float] | None = None,
) -> dict[str, Any]:
    sleep_fn = sleep or time.sleep
    monotonic_fn = monotonic or time.monotonic
    deadline = monotonic_fn() + timeout
    last: dict[str, Any] | None = None
    while True:
        docs = list_documents(client, dataset_id)
        doc = next((item for item in docs if str(item.get("id")) == document_id), None)
        if doc is None:
            raise BlockerError(f"document {document_id} disappeared from dataset {dataset_id}")
        last = doc
        status = run_status(doc)
        if status == "DONE":
            return doc
        if status in {"FAIL", "CANCEL"}:
            raise BlockerError(f"document parsing ended with status {status}: {document_status_snapshot(doc)}")
        if monotonic_fn() >= deadline:
            raise BlockerError(
                f"document parsing timed out after {timeout:.0f}s: {document_status_snapshot(doc)}"
            )
        sleep_fn(poll_interval)
