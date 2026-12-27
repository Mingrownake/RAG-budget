#!/usr/bin/env python3
"""Autonomous tests for the RAGFlow practice scripts (no network, no secrets)."""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import ragflow_common as common  # noqa: E402
import create_dataset  # noqa: E402
import parse_document  # noqa: E402
import retrieval_test  # noqa: E402
import upload_document  # noqa: E402

DATASET_ID = "0481a877390d4bc3946c1d103eb7d4d5"
DOC_ID = "b76011964b024413adc6e51f80b1d628"
SAFE_CONFIG = {
    "Extractor:AutoExtractDefault": {
        "llm_id": "",
        "keywords": {"top_n": 0},
        "questions": {"top_n": 0},
        "tags": {"top_n": 0, "tag_file_id": ""},
        "summary": {"enabled": False},
        "metadata": {"enabled": False, "metadata": [], "built_in_metadata": []},
    },
    "Parser:HipSignsRhyme": {
        "enable_vision_enhancement": False,
        "vlm": {"llm_id": ""},
        "pdf": {"parse_method": "DeepDOC", "remove_toc": True},
    },
    "Tokenizer:PublicJobsTake": {"search_method": ["embedding", "full_text"]},
}


def compatible_dataset(**overrides):
    value = {
        "id": DATASET_ID,
        "name": common.DATASET_NAME,
        "language": common.LANGUAGE,
        "parser_id": common.PARSER_ID,
        "permission": "me",
        "embedding_model": "qwen3-embedding-8b@pencode-go-embedding@OpenAI-API-Compatible",
        "parser_config": json.loads(json.dumps(SAFE_CONFIG)),
        "document_count": 0,
        "chunk_count": 0,
    }
    value.update(overrides)
    return value


class FakeClient:
    def __init__(self, responder):
        self.calls: list[tuple[str, str, dict]] = []
        self.responder = responder

    def request(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        return self.responder(method, path, kwargs)

    def methods_paths(self):
        return [(m, p) for m, p, _ in self.calls]


class ValidationAndSecretsTests(unittest.TestCase):
    def test_loopback_base_url_only(self):
        self.assertEqual(common.normalize_loopback_base_url("http://127.0.0.1/"), "http://127.0.0.1")
        self.assertEqual(common.normalize_loopback_base_url("http://127.0.0.1:9380"), "http://127.0.0.1:9380")
        for bad in ("http://example.com", "http://127.0.0.1.evil.test", "http://user@127.0.0.1", "http://127.0.0.1/?x=1"):
            with self.assertRaises(common.BlockerError):
                common.normalize_loopback_base_url(bad)

    def test_outbound_allowlist(self):
        common._validate_outbound_url("http://127.0.0.1/api/v1/models")
        common._validate_outbound_url(common.OPENCODE_USAGE_URL)
        for bad in ("https://example.com/", "https://opencode.ai.evil.test/inference/go/v1/usage", "http://opencode.ai/inference/go/v1/usage"):
            with self.assertRaises(common.BlockerError):
                common._validate_outbound_url(bad)

    def test_redirect_blocked(self):
        with self.assertRaises(common.ApiError):
            common._NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://example.com/")

    def test_redaction_removes_secret_values_and_sensitive_keys(self):
        secret = "super-secret-value-123"
        obj = {
            "api_key": secret,
            "nested": {"Authorization": "Bearer " + secret, "note": "token=" + secret},
            "safe": "qwen3-embedding-8b",
        }
        rendered = json.dumps(common.redact_obj(obj, [secret]), ensure_ascii=False)
        self.assertNotIn(secret, rendered)
        self.assertNotIn("super-secret", rendered)
        self.assertIn("qwen3-embedding-8b", rendered)
        self.assertNotIn(secret, common.redact_text("failed " + secret, [secret]))

    def test_emit_does_not_leak_secret(self):
        secret = "emit-secret-value"
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            common.emit({"ok": False, "error": "bad " + secret, "key": secret}, [secret])
        output = buffer.getvalue()
        self.assertNotIn(secret, output)
        self.assertIn("[REDACTED]", output)

    def test_http_error_is_sanitized(self):
        secret = "error-secret-value"

        def fake_open(*_args, **_kwargs):
            body = io.BytesIO(('{"message":"rejected ' + secret + '"}').encode())
            raise urllib.error.HTTPError("http://127.0.0.1/api/v1/models", 403, "Forbidden", {}, body)

        cfg = common.Config("http://127.0.0.1", secret)
        with mock.patch.object(common, "_open_url", side_effect=fake_open):
            with self.assertRaises(common.ApiError) as ctx:
                common.ragflow_request(cfg, "GET", "/api/v1/models")
        self.assertEqual(ctx.exception.status, 403)
        self.assertNotIn(secret, str(ctx.exception))

    def test_api_code_error_is_sanitized(self):
        secret = "api-code-secret"

        def fake_open(*_args, **_kwargs):
            return 200, {}, json.dumps({"code": 102, "message": "bad " + secret}).encode()

        cfg = common.Config("http://127.0.0.1", secret)
        with mock.patch.object(common, "_open_url", side_effect=fake_open):
            with self.assertRaises(common.ApiError) as ctx:
                common.ragflow_request(cfg, "GET", "/api/v1/models")
        self.assertEqual(ctx.exception.code, 102)
        self.assertNotIn(secret, str(ctx.exception))

    def test_invalid_json_is_sanitized(self):
        secret = "json-secret-value"

        def fake_open(*_args, **_kwargs):
            return 200, {}, ("not-json " + secret).encode()

        cfg = common.Config("http://127.0.0.1", secret)
        with mock.patch.object(common, "_open_url", side_effect=fake_open):
            with self.assertRaises(common.ApiError) as ctx:
                common.ragflow_request(cfg, "GET", "/api/v1/models")
        self.assertNotIn(secret, str(ctx.exception))

    def test_keys_are_sent_only_to_their_own_hosts(self):
        ragflow_secret, go_secret = "ragflow-only-secret", "go-only-secret"
        captured = []

        def fake_open(method, url, headers, body, timeout):
            captured.append((url, dict(headers)))
            if url.startswith("https://opencode.ai/"):
                return 200, {}, json.dumps({"usage": {
                    "rolling": {"status": "ok", "percent": 1, "resetsAt": "x"},
                    "weekly": {"status": "ok", "percent": 2, "resetsAt": "x"},
                    "monthly": {"status": "ok", "percent": 3, "resetsAt": "x"},
                }}).encode()
            return 200, {}, b'{"code":0,"data":[]}'

        cfg = common.Config("http://127.0.0.1", ragflow_secret, go_secret)
        with mock.patch.object(common, "_open_url", side_effect=fake_open):
            common.ragflow_request(cfg, "GET", "/api/v1/models")
            usage = common.fetch_go_usage(cfg)
        self.assertTrue(usage["ok"])
        rag_url, rag_headers = captured[0]
        go_url, go_headers = captured[1]
        self.assertTrue(rag_url.startswith("http://127.0.0.1/"))
        self.assertEqual(rag_headers["Authorization"], "Bearer " + ragflow_secret)
        self.assertNotIn(go_secret, json.dumps(rag_headers))
        self.assertEqual(go_url, common.OPENCODE_USAGE_URL)
        self.assertEqual(go_headers["Authorization"], "Bearer " + go_secret)
        self.assertNotIn(ragflow_secret, json.dumps(go_headers))
        self.assertNotIn("x-opencode-session", {k.lower() for k in go_headers})

    def test_usage_validation(self):
        ok_payload = {"usage": {
            "rolling": {"status": "ok", "percent": 3, "resetsAt": "a"},
            "weekly": {"status": "ok", "percent": 6, "resetsAt": "b"},
            "monthly": {"status": "ok", "percent": 100, "resetsAt": "c"},
        }}
        self.assertFalse(common.usage_summary(ok_payload)["ok"])
        ok_payload["usage"]["monthly"]["percent"] = 50
        self.assertTrue(common.usage_summary(ok_payload)["ok"])
        with self.assertRaises(common.BlockerError):
            common.usage_summary({"usage": {"rolling": {"status": "ok", "percent": 1}}})


class ParserConfigTests(unittest.TestCase):
    def test_safe_config_has_no_llm_triggers(self):
        self.assertEqual(common.check_no_llm_parser_config(SAFE_CONFIG), [])

    def test_enabled_extractor_or_vlm_is_reported(self):
        cfg = json.loads(json.dumps(SAFE_CONFIG))
        cfg["Extractor:AutoExtractDefault"]["keywords"]["top_n"] = 5
        cfg["Parser:HipSignsRhyme"]["enable_vision_enhancement"] = True
        cfg["Parser:HipSignsRhyme"]["vlm"]["llm_id"] = "some-vlm"
        reasons = common.check_no_llm_parser_config(cfg)
        self.assertEqual(len(reasons), 3)

    def test_compatibility_checks_fields(self):
        self.assertEqual(common.dataset_compatibility_issues(compatible_dataset()), [])
        bad = compatible_dataset(parser_id="general", language="English", permission="team", embedding_model="other")
        issues = common.dataset_compatibility_issues(bad)
        self.assertEqual(len(issues), 4)


class CreateDatasetTests(unittest.TestCase):
    def test_creates_once_and_reuses_existing(self):
        state = {"datasets": []}

        def responder(method, path, kwargs):
            if path == "/api/v1/models/default":
                return {"code": 0, "data": {"models": [{
                    "model_id": "2f4d157f05f3485ba9b09f052fe35b8e",
                    "model_type": "embedding",
                    "model_name": "qwen3-embedding-8b",
                    "enable": True,
                }]}}
            if path == "/api/v1/datasets" and method == "GET":
                return {"code": 0, "data": state["datasets"], "total": len(state["datasets"])}
            if path == "/api/v1/datasets" and method == "POST":
                payload = kwargs["json_body"]
                dataset = compatible_dataset(
                    name=payload["name"],
                    language=payload["language"],
                    parser_id=payload["parser_id"],
                    permission=payload["permission"],
                    id="new-dataset-id",
                )
                state["datasets"].append(dataset)
                return {"code": 0, "data": dataset}
            raise AssertionError((method, path))

        client = FakeClient(responder)
        first = create_dataset.ensure_dataset(client)
        self.assertTrue(first["created"])
        self.assertEqual(first["dataset"]["id"], "new-dataset-id")
        post_calls = [c for c in client.calls if c[0] == "POST"]
        self.assertEqual(len(post_calls), 1)
        self.assertEqual(post_calls[0][2]["json_body"]["embedding_model"], "2f4d157f05f3485ba9b09f052fe35b8e")
        second = create_dataset.ensure_dataset(client)
        self.assertFalse(second["created"])
        self.assertEqual(len([c for c in client.calls if c[0] == "POST"]), 1)
        self.assertFalse(any(m in {"DELETE", "PATCH", "PUT"} for m, _, _ in client.calls))

    def test_existing_incompatible_or_duplicate_is_blocker(self):
        incompatible = compatible_dataset(parser_id="general")
        client = FakeClient(lambda m, p, k: {"code": 0, "data": [incompatible], "total": 1})
        with self.assertRaises(common.BlockerError):
            create_dataset.ensure_dataset(client)
        self.assertFalse(any(m == "POST" for m, _, _ in client.calls))

        duplicate = [compatible_dataset(), compatible_dataset(id="other-id")]
        client = FakeClient(lambda m, p, k: {"code": 0, "data": duplicate, "total": 2})
        with self.assertRaises(common.BlockerError):
            create_dataset.ensure_dataset(client)
        self.assertFalse(any(m == "POST" for m, _, _ in client.calls))

    def test_missing_embedding_model_is_blocker(self):
        def responder(method, path, kwargs):
            if path == "/api/v1/datasets":
                return {"code": 0, "data": [], "total": 0}
            if path in {"/api/v1/models/default", "/api/v1/models"}:
                return {"code": 0, "data": {"models": []} if path.endswith("default") else []}
            raise AssertionError((method, path))

        client = FakeClient(responder)
        with self.assertRaises(common.BlockerError):
            create_dataset.ensure_dataset(client)
        self.assertFalse(any(m == "POST" for m, _, _ in client.calls))


class UploadDocumentTests(unittest.TestCase):
    def _make_root(self, data: bytes, expected_sha: str | None = None):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        (root / "evaluation").mkdir()
        (root / "data" / "ksp-kirov").mkdir(parents=True)
        sha = expected_sha or common.hashlib.sha256(data).hexdigest()
        (root / "evaluation" / "questions.md").write_text(
            f"File: `x.pdf` (SHA-256 `{sha}`).\n", encoding="utf-8"
        )
        (root / common.PDF_REL_PATH).write_bytes(data)
        return temp, root

    def test_hash_mismatch_blocks_before_upload(self):
        temp, root = self._make_root(b"pdf-data", expected_sha="0" * 64)
        try:
            client = FakeClient(lambda m, p, k: self.fail("API must not be called on SHA mismatch"))
            with self.assertRaises(common.BlockerError):
                upload_document.upload_if_missing(client, root=root)
            self.assertEqual(client.calls, [])
        finally:
            temp.cleanup()

    def test_existing_same_size_skips_upload_and_different_size_blocks(self):
        data = b"%PDF-1.5 test"
        temp, root = self._make_root(data)
        try:
            existing = {"id": DOC_ID, "name": common.PDF_FILENAME, "size": len(data)}
            def responder_existing(method, path, kwargs):
                if path == "/api/v1/datasets":
                    return {"code": 0, "data": [compatible_dataset()], "total": 1}
                if path == f"/api/v1/datasets/{DATASET_ID}/documents":
                    return {"code": 0, "data": {"docs": [existing], "total": 1}}
                raise AssertionError((method, path))
            client = FakeClient(responder_existing)
            res = upload_document.upload_if_missing(client, root=root)
            self.assertFalse(res["uploaded"])
            self.assertFalse(any(m == "POST" for m, _, _ in client.calls))

            existing["size"] = len(data) + 1
            client = FakeClient(responder_existing)
            with self.assertRaises(common.BlockerError):
                upload_document.upload_if_missing(client, root=root)
            self.assertFalse(any(m == "POST" for m, _, _ in client.calls))
        finally:
            temp.cleanup()

    def test_upload_once_then_reuse(self):
        data = b"%PDF-1.5 test"
        temp, root = self._make_root(data)
        try:
            state = {"docs": []}
            uploaded_payloads = []
            def responder(method, path, kwargs):
                if path == "/api/v1/datasets":
                    return {"code": 0, "data": [compatible_dataset()], "total": 1}
                if path == f"/api/v1/datasets/{DATASET_ID}/documents" and method == "GET":
                    return {"code": 0, "data": {"docs": state["docs"], "total": len(state["docs"])}}
                if path == f"/api/v1/datasets/{DATASET_ID}/documents" and method == "POST":
                    uploaded_payloads.append(kwargs)
                    doc = {"id": DOC_ID, "name": common.PDF_FILENAME, "size": len(data), "ingestion_status": "UNSTART"}
                    state["docs"].append(doc)
                    return {"code": 0, "data": [doc]}
                raise AssertionError((method, path))
            client = FakeClient(responder)
            first = upload_document.upload_if_missing(client, root=root)
            self.assertTrue(first["uploaded"])
            self.assertEqual(len(uploaded_payloads), 1)
            self.assertIn(b'name="file"', uploaded_payloads[0]["raw_body"])
            self.assertIn(b"PDF-1.5 test", uploaded_payloads[0]["raw_body"])
            second = upload_document.upload_if_missing(client, root=root)
            self.assertFalse(second["uploaded"])
            self.assertEqual(len(uploaded_payloads), 1)
            self.assertFalse(any(m in {"DELETE", "PATCH", "PUT"} for m, _, _ in client.calls))
        finally:
            temp.cleanup()


class ParseDocumentTests(unittest.TestCase):
    def _doc(self, status="UNSTART", **extra):
        value = {
            "id": DOC_ID,
            "name": common.PDF_FILENAME,
            "size": 12,
            "ingestion_status": status,
            "chunk_count": 0,
            "parser_config": json.loads(json.dumps(SAFE_CONFIG)),
        }
        value.update(extra)
        return value

    def test_status_aliases_from_go_api(self):
        self.assertEqual(common.run_status({"ingestion_status": "COMPLETED"}), "DONE")
        self.assertEqual(common.run_status({"ingestion_status": "FAILED"}), "FAIL")
        self.assertEqual(common.run_status({"ingestion_status": "STOPPED"}), "CANCEL")
        self.assertEqual(common.run_status({"ingestion_status": "CREATED"}), "SCHEDULE")
        self.assertEqual(common.run_status({"ingestion_status": "STOPPING"}), "RUNNING")
        self.assertEqual(common.run_status({"run": "3"}), "DONE")

    def test_completed_document_is_not_reparsed(self):
        docs = [self._doc("COMPLETED", chunk_count=244)]
        def responder(method, path, kwargs):
            if path == "/api/v1/datasets":
                return {"code": 0, "data": [compatible_dataset()], "total": 1}
            if path == f"/api/v1/datasets/{DATASET_ID}/documents":
                return {"code": 0, "data": {"docs": docs, "total": 1}}
            raise AssertionError((method, path))
        client = FakeClient(responder)
        with mock.patch.object(parse_document, "verify_local_pdf", return_value={"size": 12}):
            result = parse_document.parse_document(client, None, timeout=1, poll_interval=0)
        self.assertTrue(result["skipped_start"])
        self.assertEqual(result["document"]["chunk_count"], 244)
        self.assertFalse(any(m == "POST" for m, _, _ in client.calls))

    def test_done_document_is_not_reparsed(self):
        docs = [self._doc("DONE", chunk_count=10)]
        def responder(method, path, kwargs):
            if path == "/api/v1/datasets":
                return {"code": 0, "data": [compatible_dataset()], "total": 1}
            if path == f"/api/v1/datasets/{DATASET_ID}/documents":
                return {"code": 0, "data": {"docs": docs, "total": 1}}
            raise AssertionError((method, path))
        client = FakeClient(responder)
        with mock.patch.object(parse_document, "verify_local_pdf", return_value={"size": 12}):
            result = parse_document.parse_document(client, None, timeout=1, poll_interval=0)
        self.assertTrue(result["skipped_start"])
        self.assertFalse(any(m == "POST" for m, _, _ in client.calls))

    def test_usage_not_ok_blocks_start(self):
        docs = [self._doc("UNSTART")]
        def responder(method, path, kwargs):
            if path == "/api/v1/datasets":
                return {"code": 0, "data": [compatible_dataset()], "total": 1}
            if path == f"/api/v1/datasets/{DATASET_ID}/documents":
                return {"code": 0, "data": {"docs": docs, "total": 1}}
            raise AssertionError((method, path))
        client = FakeClient(responder)
        fake_cfg = common.Config("http://127.0.0.1", "x", "y")
        with mock.patch.object(parse_document, "verify_local_pdf", return_value={"size": 12}), \
             mock.patch.object(parse_document, "fetch_go_usage", return_value={"ok": True, "meters": {}}), \
             mock.patch.object(parse_document, "require_go_usage_ok", side_effect=common.BlockerError("limits not ok")):
            with self.assertRaises(common.BlockerError):
                parse_document.parse_document(client, fake_cfg, timeout=1, poll_interval=0)
        self.assertFalse(any(m == "POST" for m, _, _ in client.calls))

    def test_llm_enabled_doc_blocks(self):
        bad = self._doc("UNSTART")
        bad["parser_config"]["Extractor:AutoExtractDefault"]["keywords"]["top_n"] = 5
        def responder(method, path, kwargs):
            if path == "/api/v1/datasets":
                return {"code": 0, "data": [compatible_dataset()], "total": 1}
            if path == f"/api/v1/datasets/{DATASET_ID}/documents":
                return {"code": 0, "data": {"docs": [bad], "total": 1}}
            raise AssertionError((method, path))
        client = FakeClient(responder)
        with mock.patch.object(parse_document, "verify_local_pdf", return_value={"size": 12}):
            with self.assertRaises(common.BlockerError):
                parse_document.parse_document(client, None, timeout=1, poll_interval=0)
        self.assertFalse(any(m == "POST" for m, _, _ in client.calls))

    def test_start_once_then_wait_done(self):
        state = {"status": "UNSTART", "posts": 0}
        def responder(method, path, kwargs):
            if path == "/api/v1/datasets":
                return {"code": 0, "data": [compatible_dataset()], "total": 1}
            if path == f"/api/v1/datasets/{DATASET_ID}/documents":
                status = "DONE" if state["status"] == "DONE" else state["status"]
                doc = self._doc(status, chunk_count=7 if status == "DONE" else 0)
                return {"code": 0, "data": {"docs": [doc], "total": 1}}
            if path == f"/api/v1/datasets/{DATASET_ID}/chunks" and method == "POST":
                state["posts"] += 1
                state["status"] = "DONE"
                return {"code": 0, "data": {"success_count": 1}}
            raise AssertionError((method, path))
        client = FakeClient(responder)
        fake_cfg = common.Config("http://127.0.0.1", "x", "y")
        usage_ok = {"ok": True, "meters": {"rolling": {"status": "ok", "percent": 1}}}
        with mock.patch.object(parse_document, "verify_local_pdf", return_value={"size": 12}), \
             mock.patch.object(parse_document, "fetch_go_usage", return_value=usage_ok), \
             mock.patch.object(parse_document, "require_go_usage_ok", return_value=usage_ok):
            result = parse_document.parse_document(
                client, fake_cfg, timeout=5, poll_interval=0, sleep=lambda _: None
            )
        self.assertEqual(state["posts"], 1)
        self.assertFalse(result["skipped_start"])
        self.assertEqual(result["document"]["chunk_count"], 7)
        self.assertEqual(result["usage_before"], usage_ok)
        self.assertEqual(result["usage_after"], usage_ok)

    def test_timeout_is_blocker(self):
        docs = [self._doc("RUNNING")]
        def responder(method, path, kwargs):
            if path == "/api/v1/datasets":
                return {"code": 0, "data": [compatible_dataset()], "total": 1}
            if path == f"/api/v1/datasets/{DATASET_ID}/documents":
                return {"code": 0, "data": {"docs": docs, "total": 1}}
            raise AssertionError((method, path))
        client = FakeClient(responder)
        clock = iter([0.0, 0.0, 2.0])
        with mock.patch.object(parse_document, "verify_local_pdf", return_value={"size": 12}), \
             mock.patch.object(common.time, "monotonic", side_effect=lambda: next(clock, 99.0)):
            with self.assertRaises(common.BlockerError):
                parse_document.parse_document(
                    client, None, timeout=1, poll_interval=0, sleep=lambda _: None
                )


class RetrievalTests(unittest.TestCase):
    def test_target_clause_detection(self):
        spec = retrieval_test.QUESTIONS[0]
        chunks = [
            {"content": "Общие положения без нужного пункта", "id": "c1"},
            {"content": "4.2. Основной этап включает контрольные действия.", "id": "c2"},
        ]
        result = retrieval_test.evaluate_chunks(spec, chunks)
        self.assertEqual(result["first_hit_rank"], 2)
        self.assertTrue(result["hit_in_top_k"])
        self.assertEqual(result["top_chunks"][1]["matched_clause"], "4.2")
        negative = retrieval_test.evaluate_chunks(retrieval_test.QUESTIONS[-1], chunks)
        self.assertIsNone(negative["first_hit_rank"])

    def test_payload_does_not_trigger_llm_options(self):
        payload = retrieval_test.retrieval_payload(DATASET_ID, "вопрос")
        self.assertFalse(payload["keyword"])
        self.assertEqual(payload["cross_languages"], [])
        self.assertEqual(payload["rerank_id"], "")
        self.assertFalse(payload["use_kg"])
        self.assertFalse(payload["include_knowledge_compilation"])
        self.assertNotIn("search_id", payload)
        self.assertNotIn("meta_data_filter", payload)

    def test_retrieval_blocks_when_usage_not_ok_before_request(self):
        doc = {"id": DOC_ID, "name": common.PDF_FILENAME, "ingestion_status": "DONE", "chunk_count": 3}
        def responder(method, path, kwargs):
            if path == "/api/v1/datasets":
                return {"code": 0, "data": [compatible_dataset()], "total": 1}
            if path == f"/api/v1/datasets/{DATASET_ID}/documents":
                return {"code": 0, "data": {"docs": [doc], "total": 1}}
            raise AssertionError((method, path))
        client = FakeClient(responder)
        fake_cfg = common.Config("http://127.0.0.1", "x", "y")
        with mock.patch.object(retrieval_test, "require_go_usage_ok", side_effect=common.BlockerError("not ok")):
            with self.assertRaises(common.BlockerError):
                retrieval_test.run_retrieval(client, fake_cfg)
        self.assertFalse(any(p == "/api/v1/retrieval" for _, p, _ in client.calls))

    def test_retrieval_sends_only_safe_read_request(self):
        doc = {"id": DOC_ID, "name": common.PDF_FILENAME, "ingestion_status": "DONE", "chunk_count": 3}
        chunks = [{"content": "4.1. Этапы мероприятия.", "id": "c1", "similarity": 0.9}]
        def responder(method, path, kwargs):
            if path == "/api/v1/datasets":
                return {"code": 0, "data": [compatible_dataset()], "total": 1}
            if path == f"/api/v1/datasets/{DATASET_ID}/documents":
                return {"code": 0, "data": {"docs": [doc], "total": 1}}
            if path == "/api/v1/retrieval":
                return {"code": 0, "data": {"chunks": chunks, "total": 1}}
            raise AssertionError((method, path))
        client = FakeClient(responder)
        fake_cfg = common.Config("http://127.0.0.1", "x", "y")
        usage_ok = {"ok": True, "meters": {"rolling": {"status": "ok", "percent": 1}}}
        with mock.patch.object(retrieval_test, "require_go_usage_ok", return_value=usage_ok), \
             mock.patch.object(retrieval_test, "fetch_go_usage", return_value=usage_ok):
            result = retrieval_test.run_retrieval(client, fake_cfg, top_k=2, selected_ids={"Q01"})
        self.assertTrue(result["results"][0]["hit_in_top_k"])
        retrieval_calls = [c for c in client.calls if c[1] == "/api/v1/retrieval"]
        self.assertEqual(len(retrieval_calls), 1)
        self.assertFalse(retrieval_calls[0][2]["json_body"]["keyword"])
        self.assertEqual(retrieval_calls[0][2]["json_body"]["cross_languages"], [])


if __name__ == "__main__":
    unittest.main()
