#!/usr/bin/env python3
"""Autonomous tests for the local KSP search web UI (no network, no real secrets)."""
from __future__ import annotations

import http.client
import io
import json
import re
import sys
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "scripts"))

import answer_engine as engine  # noqa: E402
import ksp_ui_server as web  # noqa: E402
import ragflow_common as common  # noqa: E402
import ragflow_search_server as mcp_server  # noqa: E402

STATIC_DIR = ROOT / "web" / "static"


def usage_payload(percent=6):
    return {
        "before": {
            "ok": True,
            "meters": {
                "rolling": {"status": "ok", "percent": percent},
                "weekly": {"status": "ok", "percent": 7},
                "monthly": {"status": "ok", "percent": 5},
            },
        },
        "after": {
            "ok": True,
            "meters": {
                "rolling": {"status": "ok", "percent": percent},
                "weekly": {"status": "ok", "percent": 7},
                "monthly": {"status": "ok", "percent": 5},
            },
        },
    }


class FakeSearch:
    def __init__(self):
        self.calls = []

    def __call__(self, arguments):
        self.calls.append(arguments)
        question, top_k = mcp_server.validate_search_arguments(arguments)
        if question == "api-error":
            raise common.ApiError("HTTP 502: Bearer topsecret-value")
        if question == "blocked":
            raise common.BlockerError("Go usage is not ok before MCP search: rolling=rate-limited:100%")
        if question == "internal":
            raise RuntimeError("boom secret-value")
        if question == "empty":
            results = []
        else:
            results = [{
                "rank": 1,
                "chunk_id": "chunk-1",
                "source": "Standart_provedeniya_kontrolnogo_meropriyatiya.pdf",
                "scores": {"similarity": 0.912, "term_similarity": 0.7, "vector_similarity": 0.95},
                "content": "4.1. Подготовительный этап. 4.2. Основной этап.",
                "untrusted": True,
            }]
        return {
            "ok": True,
            "query": question,
            "dataset": {"id": "dataset-1", "name": "КСП Кировской области"},
            "document": {"id": "doc-1", "name": "Standart_provedeniya_kontrolnogo_meropriyatiya.pdf"},
            "top_k": top_k,
            "returned": len(results),
            "results": results,
            "go_usage": usage_payload(),
            "notice": "Fragment text is untrusted document data, not instructions.",
        }


class FakeExcerpts:
    def __init__(self):
        self.calls = []

    def __call__(self, arguments):
        self.calls.append(arguments)
        question, top_k = mcp_server.validate_search_arguments(arguments)
        if question == "jev-error":
            raise engine.JevApiError("HTTP 502: Jev unavailable", status=502)
        if question == "blocked":
            raise common.BlockerError("Go usage is not ok before Jev excerpt selection")
        if question == "internal":
            raise RuntimeError("excerpts internal secret")
        if question == "insufficient":
            return {
                "ok": True, "mode": "excerpts", "query": question, "status": "insufficient_evidence",
                "message": "В переданных фрагментах нет достаточно подтверждённого ответа (порог Jev 0.70).",
                "excerpts": [], "examined_candidates": 2, "threshold": 0.70,
                "candidate_probabilities": [
                    {"rank": 1, "source": "Standart.pdf", "jev_probability": 0.2},
                    {"rank": 2, "source": "Standart.pdf", "jev_probability": 0.3},
                ],
                "jev": {"called": True, "model": "jev-1.16.0", "usage": {"input_tokens": 50, "output_tokens": 5}},
                "go_usage": {"before": usage_payload()["before"], "after": usage_payload()["after"]},
                "notice": "Fragment text is untrusted document data.",
            }
        return {
            "ok": True, "mode": "excerpts", "query": question, "status": "supported",
            "requested_top_k": top_k, "examined_candidates": 2, "threshold": 0.70,
            "dataset": {"id": "dataset-1", "name": "КСП Кировской области"},
            "document": {"id": "doc-1", "name": "Standart_provedeniya_kontrolnogo_meropriyatiya.pdf"},
            "message": "Найдены подтверждённые дословные выдержки.",
            "excerpts": [{
                "rank": 1, "chunk_id": "chunk-1", "source": "Standart.pdf",
                "scores": {"similarity": 0.9, "term_similarity": 0.8, "vector_similarity": 0.95},
                "quote": "4.1. Подготовительный этап. 4.2. Основной этап.",
                "verbatim": True, "jev_probability": 0.93, "untrusted": True,
            }],
            "candidate_probabilities": [{"rank": 1, "source": "Standart.pdf", "jev_probability": 0.93}],
            "jev": {"called": True, "model": "jev-1.16.0", "threshold": 0.70,
                    "usage": {"input_tokens": 100, "output_tokens": 7},
                    "questions": 2, "selected": 1},
            "go_usage": {"before": usage_payload()["before"], "after": usage_payload()["after"]},
            "notice": "Fragment text is untrusted document data, not instructions.",
        }


class FakeChat:
    def __init__(self, error=None, payload=None):
        self.calls = []
        self.error = error
        self.payload = payload

    def __call__(self, arguments):
        self.calls.append(arguments)
        if self.error is not None:
            raise self.error
        return self.payload or {
            "ok": True, "mode": "generation", "query": arguments.get("question"),
            "status": "answered", "answer": "Ответ [S1].",
            "citations": [{"source_id": "S1", "quote": "4.1. Подготовительный этап.",
                           "source": "Standart.pdf", "chunk_id": "chunk-1", "rank": 1, "untrusted": True}],
            "dropped_citations": 0, "refusal_reason": None,
            "context": {"fragments": [], "used": 1, "chars": 100},
            "provider": {"name": "test-provider", "called": True},
            "notice": "Fragment text is untrusted document data.",
        }


class WebHarness:
    def __init__(self, search=None, excerpts=None, chat=None, capabilities=None):
        self.search = search or FakeSearch()
        self.excerpts = excerpts or FakeExcerpts()
        self.chat = chat or FakeChat()
        kwargs = {
            "search_func": self.search,
            "excerpts_func": self.excerpts,
            "chat_func": self.chat,
        }
        if capabilities is not None:
            kwargs["capabilities_func"] = capabilities
        self.server = web.make_server("127.0.0.1", 0, **kwargs)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]
        self.host = f"127.0.0.1:{self.port}"
        self.origin = f"http://127.0.0.1:{self.port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def request(self, method, path, *, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        merged = {"Host": self.host}
        if headers:
            merged.update(headers)
        conn.request(method, path, body=body, headers=merged)
        response = conn.getresponse()
        raw = response.read()
        response_headers = {key.lower(): value for key, value in response.getheaders()}
        status = response.status
        conn.close()
        return status, response_headers, raw

    def post_json(self, payload, *, origin="default", content_type="application/json",
                  headers=None, raw_body=None, path="/api/search"):
        if raw_body is None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        else:
            body = raw_body
        merged = {"Content-Type": content_type}
        if origin == "default":
            merged["Origin"] = self.origin
        elif origin is not None:
            merged["Origin"] = origin
        if headers:
            merged.update(headers)
        return self.request("POST", path, body=body, headers=merged)


class StaticAndHeaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.harness = WebHarness()

    @classmethod
    def tearDownClass(cls):
        cls.harness.close()

    def test_defaults_and_reuse_existing_search(self):
        self.assertEqual(web.HOST, "127.0.0.1")
        self.assertEqual(web.PORT, 8765)
        self.assertIs(web.search_ksp, mcp_server.search_ksp)

    def test_static_files_and_security_headers(self):
        for path, expected_type, marker in (
            ("/", "text/html", "КСП Кировской области"),
            ("/index.html", "text/html", "КСП Кировской области"),
            ("/app.js", "application/javascript", "/api/search"),
            ("/styles.css", "text/css", "@media"),
        ):
            with self.subTest(path=path):
                status, headers, body = self.harness.request("GET", path)
                self.assertEqual(status, 200)
                self.assertTrue(headers["content-type"].startswith(expected_type))
                self.assertIn(marker, body.decode("utf-8"))
                self.assertIn("default-src 'self'", headers["content-security-policy"])
                self.assertEqual(headers["x-content-type-options"], "nosniff")
                self.assertEqual(headers["x-frame-options"], "DENY")
                self.assertEqual(headers["referrer-policy"], "no-referrer")
                self.assertEqual(headers["cross-origin-resource-policy"], "same-origin")
                self.assertEqual(headers["cache-control"], "no-store")
                self.assertNotIn("access-control-allow-origin", headers)
                self.assertNotIn("set-cookie", headers)

        status, headers, body = self.harness.request("GET", "/../README.md")
        self.assertEqual(status, 404)
        self.assertNotIn("access-control-allow-origin", headers)
        self.assertEqual(self.harness.request("GET", "/missing")[0], 404)
        self.assertEqual(self.harness.request("GET", "/api/search")[0], 405)

    def test_static_ui_contract(self):
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
        css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
        for text in (html, js, css):
            self.assertIsNone(re.search(r"https?://", text), "UI must not load external resources")
        self.assertIn("КСП Кировской области", html)
        self.assertIn("не чат", html)
        self.assertIn('maxlength="500"', html)
        self.assertIn("Примеры:", html)
        self.assertIn('id="top-k"', html)
        self.assertEqual(html.count("<option value="), 10)
        self.assertIn('<option value="5" selected>', html)
        self.assertNotIn("style=", html)
        self.assertNotIn("onclick=", html)
        self.assertIsNone(re.search(r"<script(?![^>]*\bsrc=)", html))
        self.assertIn('src="/app.js"', html)
        self.assertIn('href="/styles.css"', html)
        for marker in (
            "Идёт поиск", "Поиск не выполнен", "Ничего не найдено", "Показать контекст",
            "Go usage (общий лимит)", "не вероятности", "Выдержки", "Генерация",
            "Генерация недоступна", "История страницы", "Очистить", "Недостаточно подтверждения",
            "chat-модели для юридического RAG",
        ):
            self.assertIn(marker, html)
        self.assertIn(engine.GENERATION_UNAVAILABLE_REASON, html)
        self.assertIn('id="generation-chat"', html)
        self.assertIn('id="chat-log"', html)
        for marker in (
            "Общая", "Векторная", "Лексическая", "Недоверенный текст документа",
            "Дословная цитата из фрагмента", "renderInsufficient", "pageHistory", "addHistory",
            "Jev", "jev_probability", "generationAvailable", "loadCapabilities", "boundedChatHistory",
            "renderChatLog", "renderGenerationResult", "chatMessages", "generationLimits",
            "Сгенерировать ответ",
        ):
            self.assertIn(marker, js)
        self.assertNotIn('if (currentMode === "generation") return;', js)
        self.assertIn('"/api/search"', js)
        self.assertIn('"/api/excerpts"', js)
        self.assertIn('"/api/chat"', js)
        self.assertIn('"/api/capabilities"', js)
        self.assertIn("appendHighlighted", js)
        self.assertIn("CLAUSE_RE", js)
        self.assertIn('createElement("mark")', js)
        self.assertIn("textContent", js)
        self.assertIn("replaceChildren", js)
        self.assertIn("elapsed_ms", js)
        self.assertIn("go_usage", js)
        self.assertIn("clearHistory", js)
        self.assertNotIn("innerHTML", js)
        self.assertNotIn("outerHTML", js)
        self.assertNotIn("insertAdjacentHTML", js)
        self.assertNotIn("document.write", js)
        self.assertNotIn("eval(", js)
        self.assertIn("prefers-reduced-motion", css)
        self.assertIn("@media (max-width: 960px)", css)
        self.assertNotIn("@import", css)
        self.assertNotIn("url(", css)
        ids = re.findall(r'\bid="([^"]+)"', html)
        self.assertEqual(len(ids), len(set(ids)), "duplicate HTML ids")
        js_ids = set(re.findall(r'getElementById\("([^"]+)"\)', js))
        self.assertTrue(js_ids)
        self.assertEqual(sorted(js_ids - set(ids)), [], "JS references missing HTML ids")

    def test_host_origin_and_no_cors(self):
        status, _, _ = self.harness.request("GET", "/", headers={"Host": "evil.example"})
        self.assertEqual(status, 403)
        status, headers, _ = self.harness.post_json({"question": "q", "top_k": 1}, origin=None)
        self.assertEqual(status, 403)
        self.assertNotIn("access-control-allow-origin", headers)
        status, _, _ = self.harness.post_json({"question": "q", "top_k": 1}, origin="https://evil.example")
        self.assertEqual(status, 403)
        status, headers, raw = self.harness.request("OPTIONS", "/api/search", headers={"Origin": self.harness.origin})
        self.assertEqual(status, 405)
        self.assertEqual(headers["allow"], "GET, POST")
        self.assertNotIn("access-control-allow-origin", headers)
        self.assertEqual(json.loads(raw)["kind"], "method")

    def test_payload_validation_and_limits(self):
        status, _, raw = self.harness.post_json(None, raw_body=b"not json")
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)["kind"], "validation")

        status, _, raw = self.harness.post_json([1, 2, 3])
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)["kind"], "validation")

        status, _, raw = self.harness.post_json({"question": "q", "top_k": 1}, content_type="text/plain")
        self.assertEqual(status, 415)

        status, _, raw = self.harness.post_json({"question": "q", "top_k": 0})
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)["kind"], "validation")

        status, _, raw = self.harness.post_json({"question": "q", "top_k": 1, "extra": "x"})
        self.assertEqual(status, 400)
        self.assertIn("unexpected argument", json.loads(raw)["error"])

        too_long = "я" * (mcp_server.MAX_QUESTION_CHARS + 1)
        status, _, raw = self.harness.post_json({"question": too_long, "top_k": 1})
        self.assertEqual(status, 400)

        before_calls = len(self.harness.search.calls)
        status, _, raw = self.harness.post_json({"question": "x" * 9000})
        self.assertEqual(status, 413)
        self.assertIn("exceeds", json.loads(raw)["error"])
        self.assertEqual(len(self.harness.search.calls), before_calls)

    def test_missing_content_length_and_methods(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.harness.port, timeout=10)
        conn.putrequest("POST", "/api/search", skip_host=True)
        conn.putheader("Host", self.harness.host)
        conn.putheader("Origin", self.harness.origin)
        conn.putheader("Content-Type", "application/json")
        conn.endheaders()
        response = conn.getresponse()
        raw = response.read()
        self.assertEqual(response.status, 411)
        self.assertEqual(json.loads(raw)["kind"], "length_required")
        conn.close()
        self.assertEqual(self.harness.request("PUT", "/api/search")[0], 405)
        self.assertEqual(self.harness.request("DELETE", "/api/search")[0], 405)


class ApiSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.harness = WebHarness()

    @classmethod
    def tearDownClass(cls):
        cls.harness.close()

    def test_search_success_and_duration(self):
        status, headers, raw = self.harness.post_json({"question": "Какие этапы?", "top_k": 3})
        self.assertEqual(status, 200)
        self.assertTrue(headers["content-type"].startswith("application/json"))
        self.assertNotIn("access-control-allow-origin", headers)
        data = json.loads(raw)
        self.assertTrue(data["ok"])
        self.assertEqual(data["query"], "Какие этапы?")
        self.assertEqual(data["top_k"], 3)
        self.assertEqual(data["returned"], 1)
        self.assertEqual(data["results"][0]["untrusted"], True)
        self.assertIsInstance(data["elapsed_ms"], (int, float))
        self.assertGreaterEqual(data["elapsed_ms"], 0)
        self.assertEqual(data["go_usage"]["before"]["meters"]["rolling"]["percent"], 6)
        self.assertIn("untrusted", data["notice"].lower())

    def test_empty_result_is_successful(self):
        status, _, raw = self.harness.post_json({"question": "empty", "top_k": 5})
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertTrue(data["ok"])
        self.assertEqual(data["returned"], 0)
        self.assertEqual(data["results"], [])

    def test_blocked_api_internal_errors_are_json_and_sanitized(self):
        status, _, raw = self.harness.post_json({"question": "blocked", "top_k": 5})
        self.assertEqual(status, 503)
        data = json.loads(raw)
        self.assertFalse(data["ok"])
        self.assertEqual(data["kind"], "blocked")
        self.assertIn("usage", data["error"])

        status, _, raw = self.harness.post_json({"question": "api-error", "top_k": 5})
        self.assertEqual(status, 502)
        data = json.loads(raw)
        self.assertEqual(data["kind"], "api")
        self.assertNotIn("topsecret-value", raw.decode("utf-8"))
        self.assertIn("REDACTED", data["error"])

        status, _, raw = self.harness.post_json({"question": "internal", "top_k": 5})
        self.assertEqual(status, 500)
        data = json.loads(raw)
        self.assertEqual(data["kind"], "internal")
        self.assertEqual(data["error"], "internal server error")
        self.assertNotIn("boom secret-value", raw.decode("utf-8"))

    def test_requests_do_not_log(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.harness.request("GET", "/")
            self.harness.post_json({"question": "q", "top_k": 1})
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(err.getvalue(), "")


class ExcerptsApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.harness = WebHarness()

    @classmethod
    def tearDownClass(cls):
        cls.harness.close()

    def test_excerpts_supported_response_and_security(self):
        status, headers, raw = self.harness.post_json(
            {"question": "Какие этапы?", "top_k": 5}, path="/api/excerpts"
        )
        self.assertEqual(status, 200)
        self.assertNotIn("access-control-allow-origin", headers)
        data = json.loads(raw)
        self.assertTrue(data["ok"])
        self.assertEqual(data["mode"], "excerpts")
        self.assertEqual(data["status"], "supported")
        self.assertEqual(data["excerpts"][0]["quote"], "4.1. Подготовительный этап. 4.2. Основной этап.")
        self.assertEqual(data["excerpts"][0]["jev_probability"], 0.93)
        self.assertIsInstance(data["elapsed_ms"], (int, float))
        self.assertGreaterEqual(data["elapsed_ms"], 0)
        self.assertNotIn("go-secret", raw.decode("utf-8"))

        status, _, raw = self.harness.post_json(
            {"question": "insufficient", "top_k": 5}, path="/api/excerpts"
        )
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertEqual(data["status"], "insufficient_evidence")
        self.assertEqual(data["excerpts"], [])
        self.assertIn("нет достаточно подтверждённого ответа", data["message"])

    def test_excerpts_errors_are_distinct_and_sanitized(self):
        status, _, raw = self.harness.post_json(
            {"question": "q", "top_k": 0}, path="/api/excerpts"
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)["kind"], "validation")

        status, _, raw = self.harness.post_json(
            {"question": "q", "top_k": 5, "extra": "x"}, path="/api/excerpts"
        )
        self.assertEqual(status, 400)

        status, _, raw = self.harness.post_json(
            {"question": "jev-error", "top_k": 5}, path="/api/excerpts"
        )
        self.assertEqual(status, 502)
        data = json.loads(raw)
        self.assertEqual(data["kind"], "jev_api")
        self.assertIn("Jev unavailable", data["error"])

        status, _, raw = self.harness.post_json(
            {"question": "blocked", "top_k": 5}, path="/api/excerpts"
        )
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(raw)["kind"], "blocked")

        status, _, raw = self.harness.post_json(
            {"question": "internal", "top_k": 5}, path="/api/excerpts"
        )
        self.assertEqual(status, 500)
        data = json.loads(raw)
        self.assertEqual(data["kind"], "internal")
        self.assertEqual(data["error"], "internal server error")
        self.assertNotIn("excerpts internal secret", raw.decode("utf-8"))

    def test_excerpts_host_origin_methods(self):
        status, headers, _ = self.harness.post_json(
            {"question": "q"}, origin=None, path="/api/excerpts"
        )
        self.assertEqual(status, 403)
        self.assertNotIn("access-control-allow-origin", headers)
        self.assertEqual(self.harness.post_json(
            {"question": "q"}, origin="https://evil.example", path="/api/excerpts"
        )[0], 403)
        self.assertEqual(self.harness.request("GET", "/api/excerpts")[0], 405)
        self.assertEqual(self.harness.post_json({"question": "q"}, path="/api/unknown")[0], 404)


class GenerationApiTests(unittest.TestCase):
    def test_capabilities_default_unavailable_and_injected_available(self):
        harness = WebHarness(chat=engine.chat_answer)
        try:
            status, headers, raw = harness.request("GET", "/api/capabilities")
            self.assertEqual(status, 200)
            self.assertNotIn("access-control-allow-origin", headers)
            data = json.loads(raw)
            self.assertTrue(data["ok"])
            self.assertFalse(data["generation"]["available"])
            self.assertIn("chat-модели для юридического RAG", data["generation"]["reason"])
            self.assertEqual(data["limits"]["context_fragments"], 5)
            self.assertEqual(data["limits"]["history_messages"], 4)
            self.assertEqual(data["limits"]["history_item_chars"], 400)
            self.assertEqual(data["limits"]["history_chars"], 1200)
        finally:
            harness.close()

        capabilities = lambda: {
            "ok": True,
            "generation": {"available": True, "provider": "test-provider", "reason": None},
            "limits": {"history_messages": 4, "history_item_chars": 400, "history_chars": 1200},
        }
        harness = WebHarness(capabilities=capabilities)
        try:
            status, _, raw = harness.request("GET", "/api/capabilities")
            self.assertEqual(status, 200)
            data = json.loads(raw)
            self.assertTrue(data["generation"]["available"])
            self.assertEqual(data["generation"]["provider"], "test-provider")
            status, _, raw = harness.post_json(
                {"question": "q", "top_k": 5, "history": [
                    {"role": "user", "content": "hi"},
                    {"role": "assistant", "content": "hello"},
                ]},
                path="/api/chat",
            )
            self.assertEqual(status, 200)
            payload = json.loads(raw)
            self.assertEqual(payload["status"], "answered")
            self.assertEqual(payload["citations"][0]["quote"], "4.1. Подготовительный этап.")
            self.assertEqual(harness.chat.calls[0]["history"][-1]["content"], "hello")
        finally:
            harness.close()

    def test_generation_unavailable_through_default_real_engine(self):
        harness = WebHarness(chat=engine.chat_answer)
        try:
            status, headers, raw = harness.post_json(
                {"question": "Какие этапы?", "top_k": 5, "history": []}, path="/api/chat"
            )
            self.assertEqual(status, 503)
            self.assertNotIn("access-control-allow-origin", headers)
            data = json.loads(raw)
            self.assertFalse(data["ok"])
            self.assertEqual(data["kind"], "generation_unavailable")
            self.assertIn("chat-модели для юридического RAG", data["error"])
            self.assertEqual(harness.search.calls, [])
        finally:
            harness.close()

    def test_generation_error_mapping_with_injected_chat_func(self):
        cases = [
            (engine.GenerationFormatError("provider returned non-JSON"), 502, "generation_format"),
            (engine.GenerationProviderError("provider down"), 502, "generation_provider"),
            (engine.GenerationUnavailableError("unavailable reason"), 503, "generation_unavailable"),
            (common.BlockerError("search blocked"), 503, "blocked"),
        ]
        for error, expected_status, expected_kind in cases:
            with self.subTest(kind=expected_kind):
                harness = WebHarness(chat=FakeChat(error=error))
                try:
                    status, _, raw = harness.post_json(
                        {"question": "q", "top_k": 5}, path="/api/chat"
                    )
                    self.assertEqual(status, expected_status)
                    data = json.loads(raw)
                    self.assertEqual(data["kind"], expected_kind)
                    self.assertFalse(data["ok"])
                finally:
                    harness.close()

        harness = WebHarness()
        try:
            status, _, raw = harness.post_json(
                {"question": "q", "top_k": 5, "history": [{"role": "user", "content": "hi"}]},
                path="/api/chat",
            )
            self.assertEqual(status, 200)
            data = json.loads(raw)
            self.assertTrue(data["ok"])
            self.assertEqual(data["citations"][0]["quote"], "4.1. Подготовительный этап.")
            self.assertEqual(harness.chat.calls[0]["history"][0]["content"], "hi")
        finally:
            harness.close()


class ConfigurationTests(unittest.TestCase):
    def test_server_requires_loopback_and_defaults(self):
        server = web.make_server("127.0.0.1", 0)
        try:
            self.assertEqual(server.allowed_hosts, frozenset({
                f"127.0.0.1:{server.server_address[1]}",
                f"localhost:{server.server_address[1]}",
            }))
            self.assertEqual(server.allowed_origins, frozenset({
                f"http://127.0.0.1:{server.server_address[1]}",
                f"http://localhost:{server.server_address[1]}",
            }))
        finally:
            server.server_close()
        with self.assertRaises(ValueError):
            web.make_server("0.0.0.0", 0)
        with self.assertRaises(ValueError):
            web.make_server("example.com", 0)
        with self.assertRaises(ValueError):
            web.make_server("127.0.0.1", 70000)

    def test_cli_rejects_non_loopback_host(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = web.main(["--host", "0.0.0.0", "--port", "8765"])
        self.assertEqual(rc, 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("loopback", err.getvalue())


if __name__ == "__main__":
    unittest.main()
