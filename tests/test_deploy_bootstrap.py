#!/usr/bin/env python3
"""Autonomous tests for deploy/bootstrap.py (no network, no Docker start)."""
from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "deploy"))

import bootstrap  # noqa: E402


def _required_docker_entries():
    entries = {
        "docker/docker-compose.yml": b"services: {}\n",
        "docker/docker-compose-base.yml": b"services: {}\n",
        "docker/service_conf.yaml.template": b"general: {}\n",
        "docker/entrypoint.sh": b"#!/bin/sh\n",
        "docker/nginx/nginx.conf": b"events {}\n",
        "docker/kvrocks-entrypoint.sh": b"#!/bin/sh\n",
        "docker/init.sql": b"-- init\n",
        "docker/.env": b"SHOULD_NOT_EXTRACT=1\n",
        "README.md": b"top-level ignored\n",
    }
    return entries


def _make_archive(path: Path, files: dict[str, bytes], *, root: str = "ragflow-1.1.0", symlinks: dict[str, str] | None = None) -> Path:
    with tarfile.open(path, "w:gz") as tar:
        for name, content in files.items():
            data = content
            info = tarfile.TarInfo(f"{root}/{name}")
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))
        for name, linkname in (symlinks or {}).items():
            info = tarfile.TarInfo(f"{root}/{name}")
            info.type = tarfile.SYMTYPE
            info.linkname = linkname
            tar.addfile(info)
    return path


class SafeExtractionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_extracts_only_docker_and_skips_official_env(self):
        archive = _make_archive(self.root / "fixture.tar.gz", _required_docker_entries())
        dest = self.root / "deploy" / "docker"
        dest.parent.mkdir()
        count = bootstrap.safe_extract_docker(archive, dest)
        self.assertGreater(count, 0)
        self.assertTrue((dest / "docker-compose.yml").is_file())
        self.assertTrue((dest / "nginx" / "nginx.conf").is_file())
        self.assertFalse((dest / ".env").exists())
        self.assertFalse((self.root / "deploy" / "README.md").exists())
        self.assertTrue((dest / "docker-compose.yml").is_file())
        if os.name != "nt":
            self.assertEqual(os.stat(dest / "docker-compose.yml").st_mode & 0o777, 0o644)

    def test_refuses_overwrite_existing_destination(self):
        archive = _make_archive(self.root / "fixture.tar.gz", _required_docker_entries())
        dest = self.root / "deploy" / "docker"
        dest.mkdir(parents=True)
        with self.assertRaises(bootstrap.BootstrapError):
            bootstrap.safe_extract_docker(archive, dest)

    def test_rejects_traversal_symlink_and_case_collision(self):
        bad_paths = [
            {"docker/../evil.txt": b"x"},
        ]
        for index, extra in enumerate(bad_paths):
            archive = _make_archive(self.root / f"traversal{index}.tar.gz", {**_required_docker_entries(), **extra})
            dest = self.root / f"out{index}" / "docker"
            dest.parent.mkdir()
            with self.assertRaises(bootstrap.BootstrapError):
                bootstrap.safe_extract_docker(archive, dest)

        archive = _make_archive(
            self.root / "symlink.tar.gz",
            _required_docker_entries(),
            symlinks={"docker/evil": "/etc/passwd"},
        )
        dest = self.root / "symlink-out" / "docker"
        dest.parent.mkdir()
        with self.assertRaises(bootstrap.BootstrapError):
            bootstrap.safe_extract_docker(archive, dest)

        case_files = _required_docker_entries()
        case_files["docker/Readme"] = b"a"
        case_files["docker/readme"] = b"b"
        archive = _make_archive(self.root / "case.tar.gz", case_files)
        dest = self.root / "case-out" / "docker"
        dest.parent.mkdir()
        with self.assertRaises(bootstrap.BootstrapError):
            bootstrap.safe_extract_docker(archive, dest)


class EnvAndPrepareTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.archive = _make_archive(self.root / "fixture.tar.gz", _required_docker_entries())
        self.archive_sha = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        self.deploy_dir = self.root / "runtime"

    def tearDown(self):
        self.temp.cleanup()

    def test_env_has_unique_random_secrets_and_is_exclusive(self):
        docker_dir = self.root / "docker"
        docker_dir.mkdir()
        self.assertTrue(bootstrap.ensure_env(docker_dir))
        env_path = docker_dir / ".env"
        values = bootstrap._env_values(env_path)
        secrets = [values[key] for key in bootstrap.SECRET_ENV_KEYS]
        self.assertTrue(all(len(value) >= 32 for value in secrets))
        self.assertEqual(len(set(secrets)), len(secrets))
        self.assertNotIn("infini_rag_flow", secrets)
        self.assertNotEqual(values["ADMIN_DEFAULT_PASSWORD"], "admin")
        self.assertTrue(values["RAGFLOW_CONNECTOR_KEY"])
        self.assertEqual(values["COMPOSE_PROFILES"], "elasticsearch,cpu,metadata-mysql")
        before = env_path.read_bytes()
        self.assertFalse(bootstrap.ensure_env(docker_dir))
        self.assertEqual(before, env_path.read_bytes())
        if os.name != "nt":
            self.assertEqual(env_path.stat().st_mode & 0o777, 0o600)

    def test_prepare_is_idempotent_and_does_not_print_secrets(self):
        with mock.patch.object(bootstrap, "ARCHIVE_SHA256", self.archive_sha):
            first = bootstrap.prepare_runtime(self.deploy_dir, archive_override=self.archive, skip_pdf=True)
            env_path = self.deploy_dir / "docker" / ".env"
            env_bytes = env_path.read_bytes()
            first_files = {
                str(path.relative_to(self.deploy_dir)): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in self.deploy_dir.rglob("*") if path.is_file()
            }
            second = bootstrap.prepare_runtime(self.deploy_dir, archive_override=self.archive, skip_pdf=True)
            second_files = {
                str(path.relative_to(self.deploy_dir)): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in self.deploy_dir.rglob("*") if path.is_file()
            }
        self.assertEqual(first["env"], "created")
        self.assertEqual(second["env"], "reused")
        self.assertEqual(second["docker"], "reused")
        self.assertEqual(second["compose_override"], "reused")
        self.assertEqual(first_files, second_files)
        self.assertEqual(env_bytes, env_path.read_bytes())
        self.assertNotIn("SHOULD_NOT_EXTRACT", env_path.read_text(encoding="utf-8"))
        values = bootstrap._env_values(env_path)
        serialized = json.dumps(first) + json.dumps(second)
        for secret_value in (values[key] for key in bootstrap.SECRET_ENV_KEYS):
            self.assertNotIn(secret_value, serialized)

    def test_existing_env_is_preserved(self):
        with mock.patch.object(bootstrap, "ARCHIVE_SHA256", self.archive_sha):
            bootstrap.prepare_runtime(self.deploy_dir, archive_override=self.archive, skip_pdf=True)
        env_path = self.deploy_dir / "docker" / ".env"
        text = env_path.read_text(encoding="utf-8").replace("TZ=UTC", "TZ=Europe/Moscow")
        env_path.write_text(text, encoding="utf-8")
        before = env_path.read_bytes()
        with mock.patch.object(bootstrap, "ARCHIVE_SHA256", self.archive_sha):
            result = bootstrap.prepare_runtime(self.deploy_dir, archive_override=self.archive, skip_pdf=True)
        self.assertEqual(result["env"], "reused")
        self.assertEqual(env_path.read_bytes(), before)

    def test_docker_without_state_is_not_overwritten(self):
        (self.deploy_dir / "docker").mkdir(parents=True)
        (self.deploy_dir / "docker" / "keep.txt").write_text("keep", encoding="utf-8")
        with mock.patch.object(bootstrap, "ARCHIVE_SHA256", self.archive_sha):
            with self.assertRaises(bootstrap.BootstrapError):
                bootstrap.prepare_runtime(self.deploy_dir, archive_override=self.archive, skip_pdf=True)
        self.assertEqual((self.deploy_dir / "docker" / "keep.txt").read_text(encoding="utf-8"), "keep")

    def test_archive_sha_mismatch_refuses(self):
        with mock.patch.object(bootstrap, "ARCHIVE_SHA256", "0" * 64):
            with self.assertRaises(bootstrap.BootstrapError):
                bootstrap.prepare_runtime(self.deploy_dir, archive_override=self.archive, skip_pdf=True)
        self.assertFalse((self.deploy_dir / "docker").exists())

    def test_weak_existing_env_refused(self):
        docker_dir = self.root / "weak" / "docker"
        docker_dir.mkdir(parents=True)
        text = bootstrap._env_lines().replace("ADMIN_DEFAULT_PASSWORD=", "ADMIN_DEFAULT_PASSWORD=admin\n#")
        (docker_dir / ".env").write_text(text, encoding="utf-8")
        with self.assertRaises(bootstrap.BootstrapError):
            bootstrap.ensure_env(docker_dir)


class PdfTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.pdf_bytes = b"%PDF-1.5\nfake-public-test\n"
        self.pdf_sha = hashlib.sha256(self.pdf_bytes).hexdigest()
        (self.root / "evaluation").mkdir()
        (self.root / "evaluation" / "questions.md").write_text(
            f"- **Файл:** `x.pdf` (SHA-256 `{self.pdf_sha}`).\n", encoding="utf-8"
        )
        self.target = self.root / bootstrap.PDF_REL_PATH

    def tearDown(self):
        self.temp.cleanup()

    def test_manual_copy_verified_and_never_overwrites(self):
        manual = self.root / "manual.pdf"
        manual.write_bytes(self.pdf_bytes)
        bad = self.root / "bad.pdf"
        bad.write_bytes(b"wrong")
        with mock.patch.object(bootstrap, "PDF_SHA256", self.pdf_sha):
            with self.assertRaises(bootstrap.PdfUnavailable):
                bootstrap.ensure_pdf(manual_file=bad, allow_download=False, root=self.root)
            self.assertFalse(self.target.exists())
            result = bootstrap.ensure_pdf(manual_file=manual, allow_download=False, root=self.root)
            self.assertEqual(result["status"], "installed_manual")
            self.assertEqual(self.target.read_bytes(), self.pdf_bytes)
            again = bootstrap.ensure_pdf(manual_file=manual, allow_download=False, root=self.root)
            self.assertEqual(again["status"], "verified")
            self.assertEqual(self.target.read_bytes(), self.pdf_bytes)

    def test_download_failure_is_manual_blocker(self):
        class FailingOpener:
            def open(self, *_args, **_kwargs):
                raise OSError("network unavailable")

        with mock.patch.object(bootstrap, "PDF_SHA256", self.pdf_sha), \
             mock.patch.object(bootstrap, "expected_pdf_sha256", return_value=self.pdf_sha), \
             mock.patch.object(bootstrap, "_no_proxy_opener", return_value=FailingOpener()), \
             mock.patch.object(bootstrap, "PDF_URL", bootstrap.PDF_URL):
            with self.assertRaises(bootstrap.PdfUnavailable) as ctx:
                bootstrap.ensure_pdf(root=self.root, timeout=0.1)
        self.assertIn("manual-file", str(ctx.exception))
        self.assertFalse(self.target.exists())

    def test_url_validation_and_redirect_block(self):
        bootstrap._validate_download_url(bootstrap.PDF_URL, "www.ksp43.ru", "/assets/files/")
        for bad in ("http://www.ksp43.ru/x.pdf", "https://web.archive.org/x.pdf", "https://www.ksp43.ru.evil.test/x.pdf"):
            with self.assertRaises(bootstrap.BootstrapError):
                bootstrap._validate_download_url(bad, "www.ksp43.ru", "/assets/files/")
        with self.assertRaises(bootstrap.BootstrapError):
            bootstrap.NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://web.archive.org/x.pdf")


class ComposePolicyTests(unittest.TestCase):
    def _config(self):
        return {
            "services": {
                "ragflow-cpu": {
                    "profiles": ["cpu"],
                    "ports": [
                        {"host_ip": "127.0.0.1", "published": "80", "target": 80},
                        {"host_ip": "127.0.0.1", "published": "9380", "target": 9380},
                    ],
                    "volumes": ["./entrypoint.sh:/ragflow/entrypoint.sh", "./ragflow-logs:/ragflow/logs"],
                },
                "es01": {"profiles": ["elasticsearch"], "volumes": ["esdata01:/usr/share/elasticsearch/data"]},
                "mysql": {"profiles": ["mysql", "metadata-mysql"], "volumes": ["mysql_data:/var/lib/mysql"]},
                "minio": {"volumes": ["minio_data:/data"]},
                "kvrocks": {"volumes": ["kvrocks_data:/var/lib/kvrocks"]},
                "nats": {"volumes": ["nats_data:/data"]},
                "sandbox-executor-manager": {
                    "profiles": ["sandbox"],
                    "privileged": True,
                    "ports": [{"host_ip": "127.0.0.1", "published": "9385", "target": 9385}],
                    "volumes": ["/var/run/docker.sock:/var/run/docker.sock"],
                },
            }
        }

    def test_accepts_loopback_only_active_services(self):
        summary = bootstrap.validate_compose_config(self._config(), {"elasticsearch", "cpu", "metadata-mysql"})
        self.assertEqual(summary["active_services"], sorted(bootstrap.ACTIVE_SERVICES))
        self.assertEqual(summary["ragflow_ports"], 2)

    def test_rejects_public_port_internal_port_privileged_socket_gpu(self):
        cases = []
        cfg = copy.deepcopy(self._config()); cfg["services"]["ragflow-cpu"]["ports"][0]["host_ip"] = "0.0.0.0"; cases.append(cfg)
        cfg = copy.deepcopy(self._config()); cfg["services"]["ragflow-cpu"]["ports"][0].pop("host_ip"); cases.append(cfg)
        cfg = copy.deepcopy(self._config()); cfg["services"]["mysql"]["ports"] = [{"host_ip": "127.0.0.1", "published": "3306", "target": 3306}]; cases.append(cfg)
        cfg = copy.deepcopy(self._config()); cfg["services"]["ragflow-cpu"]["privileged"] = True; cases.append(cfg)
        cfg = copy.deepcopy(self._config()); cfg["services"]["ragflow-cpu"]["volumes"].append("/var/run/docker.sock:/var/run/docker.sock"); cases.append(cfg)
        cfg = copy.deepcopy(self._config()); cfg["services"]["ragflow-cpu"]["deploy"] = {"resources": {"reservations": {"devices": [{"driver": "nvidia"}]}}}; cases.append(cfg)
        cfg = copy.deepcopy(self._config()); cfg["services"]["sandbox-executor-manager"]["profiles"] = []; cases.append(cfg)
        for cfg in cases:
            with self.assertRaises(bootstrap.BootstrapError):
                bootstrap.validate_compose_config(cfg, {"elasticsearch", "cpu", "metadata-mysql"})


if __name__ == "__main__":
    unittest.main()
