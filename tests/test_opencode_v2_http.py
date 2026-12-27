#!/usr/bin/env python3
"""Integration tests for the stdlib loopback HTTP transport (temporary local server only)."""
from __future__ import annotations

import ast
import io
import json
import os
import socket
import sys
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import answer_engine as engine  # noqa: E402
import opencode_v2_http as http_transport  # noqa: E402
import opencode_v2_provider as v2  # noqa: E402
import ragflow_common as common  # noqa: E402

RAG_SECRET = "ragflow-secret-for-http-test"
GO_SECRET = "go-secret-for-http-test"
HEADER_SECRET = "local-fixture-header-secret"
CONFIG = common.Config("http://127.0.0.1", RAG_SECRET, GO_SECRET)
LOCATION = "/srv/opencode-agent"
MODEL = {"id": "deepseek-v4.1-flash", "providerID": "opencode-go"}
MODEL_RESPONSE = {"id": "deepseek-v4.1-flash", "providerID": "opencode-go", "variant": "default"}
DENY = {"action": "*", "resource": "*", "effect": "deny"}
MESSAGES = [
    {"role": "system", "content": "СИСТЕМНАЯ ИНСТРУКЦИЯ"},
    {"role": "user", "content": "Прошлый вопрос"},
    {"role": "assistant", "content": "Прошлый ответ"},
    {"role": "user", "content": "Текущий вопрос [S1]"},
]
QUOTE1 = "4.1. Подготовительный этап. 4.2. Основной этап."
QUOTE2 = "7.2.6. Предельный объём отчёта."


def usage():
    return {
        "ok": True,
        "meters": {
            "rolling": {"status": "ok", "percent": 7},
            "weekly": {"status": "ok", "percent": 7},
            "monthly": {"status": "ok", "percent": 5},
        },
    }


def make_search_result(question, chunks):
    return {
        "ok": True,
        "query": question,
        "dataset": {"id": "dataset-1", "name": "КСП Кировской области"},
        "document": {"id": "doc-1", "name": "Standart_provedeniya_kontrolnogo_meropriyatiya.pdf"},
        "top_k": len(chunks),
        "returned": len(chunks),
        "results": chunks,
        "go_usage": {"before": usage(), "after": usage()},
        "notice": "Fragment text is untrusted document data, not instructions.",
    }


def chunk(chunk_id, content, rank=1):
    return {
        "rank": rank, "chunk_id": chunk_id, "source": "Standart.pdf",
        "scores": {"similarity": 0.9, "term_similarity": 0.8, "vector_similarity": 0.95},
        "content": content, "untrusted": True,
    }


def default_assistant_text(_sid, _prompt):
    return json.dumps({
        "refused": True, "answer": "В загруженном документе данных нет.",
        "citations": [], "refusal_reason": "no_data",
    }, ensure_ascii=False)


def assistant_for_quotes(_sid, prompt):
    if QUOTE1 in prompt:
        quote = QUOTE1
    elif QUOTE2 in prompt:
        quote = QUOTE2
    else:
        return default_assistant_text(_sid, prompt)
    return json.dumps({
        "refused": False,
        "answer": "Сведения подтверждаются переданным фрагментом [S1].",
        "citations": [{"source_id": "S1", "quote": quote}],
    }, ensure_ascii=False)


class FixtureV2:
    def __init__(self):
        self.location = LOCATION
        self.port = 0
        self.origin = ""
        self.requests = []
        self.sessions = {}
        self.counter = 0
        self.redirect_ops = set()
        self.redirect_target = "/redirect-target"
        self.redirect_hits = 0
        self.error_ops = {}
        self.raw_ops = {}
        self.delay_ops = {}
        self.assistant_factory = default_assistant_text


class _FixtureHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, fixture):
        self.fixture = fixture
        super().__init__(address, handler)


class _FixtureHTTPServerV6(_FixtureHTTPServer):
    address_family = socket.AF_INET6


def _operation(method, path):
    if method == "POST" and path == "/api/session":
        return "create", None
    parts = [part for part in path.split("/") if part]
    if parts[:3] == ["api", "experimental", "session"] and len(parts) == 5:
        if method == "POST" and parts[4] == "wait":
            return "wait", parts[3]
    if parts[:2] == ["api", "session"] and len(parts) >= 3:
        sid = parts[2]
        if method == "POST" and len(parts) == 4 and parts[3] == "prompt":
            return "prompt", sid
        if method == "POST" and len(parts) == 4 and parts[3] == "interrupt":
            return "interrupt", sid
        if method == "GET" and len(parts) == 4 and parts[3] == "message":
            return "messages", sid
        if method == "DELETE" and len(parts) == 3:
            return "delete", sid
    return "unknown", None


class _FixtureHandler(BaseHTTPRequestHandler):
    server_version = "OpenCodeV2Fixture"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # noqa: A002
        return

    def log_request(self, code="-", size="-"):
        return

    def log_error(self, format, *args):  # noqa: A002
        return

    def _read_body(self):
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            return b""
        try:
            length = int(raw_length)
        except ValueError:
            return b""
        return self.rfile.read(length) if length > 0 else b""

    def _write(self, status, raw=b"", content_type=None, extra_headers=None):
        try:
            self.send_response(status)
            if content_type:
                self.send_header("Content-Type", content_type)
            for key, value in (extra_headers or {}).items():
                self.send_header(key, value)
            if status != 204:
                self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            if raw:
                self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _send_json(self, status, payload):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._write(status, raw, "application/json; charset=utf-8")

    def _dispatch(self, method):
        fixture = self.server.fixture
        parsed = urlsplit(self.path)
        path, query = parsed.path, parsed.query
        raw_body = self._read_body()
        try:
            json_body = json.loads(raw_body.decode("utf-8")) if raw_body else None
        except (UnicodeDecodeError, ValueError):
            json_body = None
        if path == fixture.redirect_target:
            fixture.redirect_hits += 1
            fixture.requests.append({
                "method": method, "op": "redirect-target", "sid": None, "path": path, "query": query,
                "headers": {k.lower(): v for k, v in self.headers.items()}, "body": json_body,
            })
            self._send_json(200, {"followed": True})
            return
        op, sid = _operation(method, path)
        fixture.requests.append({
            "method": method, "op": op, "sid": sid, "path": path, "query": query,
            "headers": {k.lower(): v for k, v in self.headers.items()},
            "body": json_body, "raw_body": raw_body,
        })
        delay = fixture.delay_ops.get(op, 0)
        if delay:
            time.sleep(delay)
        if op in fixture.redirect_ops:
            location = f"{fixture.origin}{fixture.redirect_target}"
            self._write(302, b"redirect secret body", "text/plain", {"Location": location})
            return
        if op in fixture.raw_ops:
            status, raw = fixture.raw_ops[op]
            self._write(status, raw, "application/json; charset=utf-8")
            return
        if op in fixture.error_ops:
            status, payload = fixture.error_ops[op]
            if isinstance(payload, (bytes, bytearray)):
                self._write(status, bytes(payload), "application/json; charset=utf-8")
            else:
                self._send_json(status, payload)
            return
        if op == "create":
            fixture.counter += 1
            new_sid = f"ses_http_{fixture.counter}"
            fixture.sessions[new_sid] = {"prompt": None, "create_body": json_body}
            location = (json_body or {}).get("location") if isinstance(json_body, dict) else {}
            model = (json_body or {}).get("model") if isinstance(json_body, dict) else None
            if isinstance(model, dict):
                model = {**model, "variant": "default"}
            self._send_json(200, {"data": {
                "id": new_sid,
                "projectID": "prj_http_fixture",
                "cost": 0,
                "tokens": {"input": 0, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}},
                "time": {"created": 1, "updated": 1},
                "location": {"directory": (location or {}).get("directory", fixture.location)},
                "model": model,
                "permissions": (json_body or {}).get("permissions") if isinstance(json_body, dict) else None,
            }})
            return
        if op == "prompt":
            if sid not in fixture.sessions:
                self._send_json(404, {"_tag": "SessionNotFoundError", "sessionID": sid, "message": "no session"})
                return
            text = (json_body or {}).get("text") if isinstance(json_body, dict) else None
            fixture.sessions[sid]["prompt"] = text
            self._send_json(200, {"data": {
                "id": f"msg_user_{sid}", "sessionID": sid, "time": {"created": 1}, "type": "user",
                "payload": {"text": text}, "delivery": "queue",
            }})
            return
        if op == "wait":
            if sid not in fixture.sessions:
                self._send_json(404, {"_tag": "SessionNotFoundError", "sessionID": sid, "message": "no session"})
                return
            self._write(204)
            return
        if op == "messages":
            if sid not in fixture.sessions:
                self._send_json(404, {"_tag": "SessionNotFoundError", "sessionID": sid, "message": "no session"})
                return
            prompt = fixture.sessions[sid]["prompt"] or ""
            assistant_text = fixture.assistant_factory(sid, prompt)
            self._send_json(200, {
                "data": [
                    {"id": f"msg_user_{sid}", "time": {"created": 1}, "type": "user", "text": prompt},
                    {
                        "id": f"msg_asst_{sid}", "time": {"created": 2, "completed": 3},
                        "type": "assistant", "agent": "build", "model": dict(MODEL_RESPONSE),
                        "content": [{"type": "text", "text": assistant_text}], "finish": "stop",
                    },
                    {"id": f"msg_idle_{sid}", "time": {"created": 4}, "type": "idle", "outcome": "succeeded"},
                ],
                "cursor": {"previous": None, "next": None},
            })
            return
        if op == "interrupt":
            if sid not in fixture.sessions:
                self._send_json(404, {"_tag": "SessionNotFoundError", "sessionID": sid, "message": "no session"})
                return
            self._send_json(200, {"interrupted": True})
            return
        if op == "delete":
            if sid not in fixture.sessions:
                self._send_json(404, {"_tag": "SessionNotFoundError", "sessionID": sid, "message": "no session"})
                return
            fixture.sessions.pop(sid, None)
            self._write(204)
            return
        self._send_json(404, {"_tag": "NotFoundError", "message": "not found"})

    def do_GET(self):  # noqa: N802
        self._dispatch("GET")

    def do_POST(self):  # noqa: N802
        self._dispatch("POST")

    def do_DELETE(self):  # noqa: N802
        self._dispatch("DELETE")

    def do_PUT(self):  # noqa: N802
        self._dispatch("PUT")


class FixtureServer:
    def __init__(self, host="127.0.0.1"):
        self.state = FixtureV2()
        server_class = _FixtureHTTPServerV6 if host == "::1" else _FixtureHTTPServer
        self.httpd = server_class((host, 0), _FixtureHandler, self.state)
        self.port = self.httpd.server_address[1]
        self.state.port = self.port
        literal = f"[{host}]" if ":" in host else host
        self.base_url = f"http://{literal}:{self.port}"
        self.state.origin = self.base_url
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def ops(self):
        return [item["op"] for item in self.state.requests]


def provider_for(fixture, *, headers=None, max_response_bytes=http_transport.MAX_RESPONSE_BYTES):
    transport = http_transport.LoopbackHttpTransport(
        fixture.base_url, max_response_bytes=max_response_bytes
    )
    return v2.OpenCodeV2GenerationProvider(
        transport, location_directory=fixture.state.location,
        base_url=fixture.base_url, headers=headers,
    )


class LoopbackTransportValidationTests(unittest.TestCase):
    def test_constructor_requires_fixed_ipv4_or_ipv6_origin_with_explicit_port(self):
        http_transport.LoopbackHttpTransport("http://127.0.0.1:4096")
        http_transport.LoopbackHttpTransport("http://[::1]:4096")
        invalid = [
            "", None, "http://localhost:4096", "http://127.0.0.1", "http://[::1]",
            "http://127.0.0.1:0", "http://127.0.0.1:70000", "http://127.0.0.1:4096/",
            "http://127.0.0.1:4096/api", "https://127.0.0.1:4096", "http://0.0.0.0:4096",
            "http://[::]:4096", "http://127.0.0.2:4096", "http://user:pw@127.0.0.1:4096",
            "http://127.0.0.1:04096", "http://127.0.0.1:4096?x=1", "http://127.0.0.1:4096#x",
            "ftp://127.0.0.1:4096",
        ]
        for base_url in invalid:
            with self.subTest(base_url=base_url):
                with self.assertRaises(ValueError):
                    http_transport.LoopbackHttpTransport(base_url)
        for value in (0, -1, True, "10", 1.5):
            with self.subTest(max_response_bytes=value):
                with self.assertRaises(ValueError):
                    http_transport.LoopbackHttpTransport("http://127.0.0.1:4096", max_response_bytes=value)
        with self.assertRaises(TypeError):
            http_transport.LoopbackHttpTransport()
        ipv6 = http_transport.LoopbackHttpTransport("http://[::1]:4096")
        with self.assertRaises(http_transport.LoopbackTransportError):
            ipv6("POST", "http://127.0.0.1:4096/api/session", {"Accept": "application/json"}, b"{}", 1.0)

    def test_disallowed_origin_methods_routes_queries_and_bodies_never_reach_server(self):
        fixture = FixtureServer()
        try:
            base = fixture.base_url
            transport = http_transport.LoopbackHttpTransport(base)
            other = f"http://127.0.0.1:{fixture.port + 1 if fixture.port < 65535 else 1}"
            cases = [
                ("GET", base + "/api/session", None),
                ("POST", base + "/api/session/ses_1/command", b"{}"),
                ("POST", base + "/api/session/ses_1/shell", b"{}"),
                ("GET", base + "/api/fs/read/etc/passwd", None),
                ("POST", base + "/api/session", None),
                ("POST", base + "/api/session/ses_test_1/prompt", None),
                ("POST", base + "/api/session/ses_test_1/prompt", b""),
                ("POST", base + "/api/experimental/location/scratch", None),
                ("POST", base + "/api/experimental/location/scratch", b"{}"),
                ("GET", base + "/api/session/ses_test_1/message?order=asc", b"x"),
                ("GET", base + "/api/session/ses_test_1/message", None),
                ("GET", base + "/api/session/ses_test_1/message?order=desc", None),
                ("GET", base + "/api/session/ses_test_1/message?order=asc&x=1", None),
                ("DELETE", base + "/api/session/ses_test_1%2Fprompt", None),
                ("PUT", base + "/api/session/ses_test_1", None),
                ("PATCH", base + "/api/session/ses_test_1", None),
                ("POST", base.replace("127.0.0.1", "localhost") + "/api/session", b"{}"),
                ("POST", other + "/api/session", b"{}"),
                ("POST", base.replace("http://", "https://") + "/api/session", b"{}"),
                ("POST", "http://[::1]:" + str(fixture.port) + "/api/session", b"{}"),
            ]
            for method, url, body in cases:
                with self.subTest(method=method, url=url, body=body):
                    with self.assertRaises(http_transport.LoopbackTransportError):
                        transport(method, url, {"Accept": "application/json"}, body, 1.0)
            self.assertEqual(fixture.state.requests, [])
        finally:
            fixture.close()

    def test_header_validation_and_no_header_leak(self):
        fixture = FixtureServer()
        try:
            transport = http_transport.LoopbackHttpTransport(fixture.base_url)
            url = fixture.base_url + "/api/session"
            body = b"{}"
            bad_headers = [
                {"Host": "evil.example"}, {"Content-Length": "0"}, {"Connection": "keep-alive"},
                {"Transfer-Encoding": "chunked"}, {"Proxy-Authorization": "Bearer " + HEADER_SECRET},
                {"Expect": "100-continue"}, {"X-Test": "bad\r\nInjected: 1"},
                {"X-Test": "bad\nvalue"}, {"Bad Name": "x"}, {"X-Test": 1},
                {"Accept": "a", "accept": "b"}, {"X-Test": "x" * 4097},
                {f"X-H{i}": "v" for i in range(33)},
                {"X-Test": "caf\u00e9"}, {"X-Test": "tab\tok\nno"},
            ]
            for headers in bad_headers:
                with self.subTest(headers=list(headers)[:2]):
                    with self.assertRaises(http_transport.LoopbackTransportError) as ctx:
                        transport("POST", url, headers, body, 2.0)
                    self.assertNotIn(HEADER_SECRET, str(ctx.exception))
            self.assertEqual(fixture.state.requests, [])

            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                status, raw = transport(
                    "POST", url, {"Accept": "application/json", "Authorization": "Bearer " + HEADER_SECRET},
                    body, 2.0,
                )
            self.assertEqual(status, 200)
            parsed = json.loads(raw.decode("utf-8"))
            self.assertEqual(parsed["data"]["location"]["directory"], fixture.state.location)
            self.assertEqual(fixture.state.requests[0]["headers"]["authorization"], "Bearer " + HEADER_SECRET)
            self.assertEqual(fixture.state.requests[0]["headers"]["host"], f"127.0.0.1:{fixture.port}")
            self.assertNotIn(HEADER_SECRET, raw.decode("utf-8"))
            self.assertEqual(out.getvalue(), "")
            self.assertEqual(err.getvalue(), "")
        finally:
            fixture.close()

    def test_environment_proxy_is_ignored(self):
        fixture = FixtureServer()
        try:
            transport = http_transport.LoopbackHttpTransport(fixture.base_url)
            env = {
                "HTTP_PROXY": "http://127.0.0.1:1", "http_proxy": "http://127.0.0.1:1",
                "HTTPS_PROXY": "http://127.0.0.1:1", "ALL_PROXY": "http://127.0.0.1:1",
            }
            with mock.patch.dict(os.environ, env, clear=False):
                status, raw = transport(
                    "POST", fixture.base_url + "/api/session",
                    {"Accept": "application/json"}, b"{}", 2.0,
                )
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(raw.decode("utf-8"))["data"]["location"]["directory"], fixture.state.location)
        finally:
            fixture.close()

    def test_response_size_limit_declared_and_streamed_and_direct_timeout(self):
        fixture = FixtureServer()
        try:
            fixture.state.raw_ops["create"] = (200, b"x" * 65)
            transport = http_transport.LoopbackHttpTransport(fixture.base_url, max_response_bytes=64)
            with self.assertRaises(http_transport.LoopbackTransportError) as ctx:
                transport(
                    "POST", fixture.base_url + "/api/session",
                    {"Accept": "application/json"}, b"{}", 2.0,
                )
            self.assertIn("too large", str(ctx.exception))
            self.assertEqual(fixture.ops(), ["create"])

            fixture.state.raw_ops.clear()
            fixture.state.delay_ops["create"] = 0.5
            started = time.monotonic()
            with self.assertRaises(TimeoutError) as ctx:
                transport(
                    "POST", fixture.base_url + "/api/session",
                    {"Accept": "application/json"}, b"{}", 0.1,
                )
            elapsed = time.monotonic() - started
            self.assertEqual(str(ctx.exception), "OpenCode V2 loopback HTTP timeout")
            self.assertLess(elapsed, 0.45)
        finally:
            fixture.close()

    def test_ipv6_loopback_origin_works_over_real_http(self):
        try:
            fixture = FixtureServer(host="::1")
        except OSError as exc:
            self.skipTest(f"IPv6 loopback unavailable: {exc}")
        self.addCleanup(fixture.close)
        probe = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        try:
            probe.settimeout(1.0)
            probe.connect(("::1", fixture.port))
        except OSError as exc:
            self.skipTest(f"IPv6 loopback connect unavailable: {exc}")
        finally:
            probe.close()
        provider = provider_for(fixture)
        result = provider.generate(MESSAGES, timeout=2.0)
        self.assertIn('"refused": true', result)
        self.assertEqual(fixture.ops(), ["create", "prompt", "wait", "messages", "delete"])
        self.assertEqual(fixture.state.requests[0]["headers"]["host"], f"[::1]:{fixture.port}")
        self.assertEqual(fixture.state.sessions, {})

    def test_redirect_is_returned_without_following_or_leaking_location(self):
        fixture = FixtureServer()
        try:
            fixture.state.redirect_ops.add("create")
            transport = http_transport.LoopbackHttpTransport(fixture.base_url)
            status, raw = transport(
                "POST", fixture.base_url + "/api/session",
                {"Accept": "application/json"}, b"{}", 2.0,
            )
            self.assertEqual(status, 302)
            self.assertIn(b"redirect secret body", raw)
            self.assertEqual(fixture.ops(), ["create"])
            self.assertEqual(fixture.state.redirect_hits, 0)
        finally:
            fixture.close()

    def test_programmatic_injection_only_and_generator_stays_disabled(self):
        source = (ROOT / "scripts" / "opencode_v2_http.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add(node.module or "")
        self.assertNotIn("os", imported)
        self.assertNotIn("subprocess", imported)
        for forbidden in ("os.environ", "getenv", "sys.argv", "print("):
            self.assertNotIn(forbidden, source)
        provider_source = (ROOT / "scripts" / "opencode_v2_provider.py").read_text(encoding="utf-8")
        provider_tree = ast.parse(provider_source)
        provider_imports = set()
        for node in ast.walk(provider_tree):
            if isinstance(node, ast.Import):
                provider_imports.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                provider_imports.add(node.module or "")
        self.assertFalse(any("http" in name or "opencode_v2_http" in name for name in provider_imports))
        self.assertIsNone(engine.get_configured_provider())
        self.assertFalse(engine.get_provider_info().available)


class RealHttpIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = FixtureServer()
        self.addCleanup(self.fixture.close)

    def test_chat_answer_over_http_returns_structural_russian_citations(self):
        fixture = self.fixture.state
        fixture.assistant_factory = lambda sid, prompt: json.dumps({
            "refused": False,
            "answer": "Подготовительный и основной этапы предусмотрены пунктом 4.1 [S1].",
            "citations": [{"source_id": "S1", "quote": QUOTE1}],
        }, ensure_ascii=False)
        provider = provider_for(self.fixture, headers={"Authorization": "Bearer " + HEADER_SECRET})
        calls = []

        def fake_search(payload):
            calls.append(payload)
            return make_search_result(payload["question"], [chunk("c1", QUOTE1)])

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = engine.chat_answer(
                {"question": "Какие этапы включает контрольное мероприятие?", "top_k": 5},
                provider=provider, config=CONFIG, search_func=fake_search,
            )
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(result["status"], "answered")
        self.assertIn("подготовительный и основной", result["answer"].lower())
        self.assertEqual(result["citations"], [{
            "source_id": "S1", "quote": QUOTE1, "source": "Standart.pdf",
            "chunk_id": "c1", "rank": 1, "untrusted": True,
        }])
        self.assertEqual(result["provider"], {"name": "opencode-v2-local", "called": True})
        self.assertEqual(calls, [{"question": "Какие этапы включает контрольное мероприятие?", "top_k": 5}])
        self.assertEqual(self.fixture.ops(), ["create", "prompt", "wait", "messages", "delete"])
        self.assertEqual(fixture.sessions, {})
        create = fixture.requests[0]
        self.assertEqual(create["body"], {
            "model": MODEL, "location": {"directory": fixture.location}, "permissions": [DENY],
        })
        self.assertEqual(fixture.requests[0]["headers"]["authorization"], "Bearer " + HEADER_SECRET)
        self.assertIn(QUOTE1, fixture.requests[1]["body"]["text"])
        self.assertIn("Верни строго один JSON-объект", fixture.requests[1]["body"]["text"])
        self.assertEqual(fixture.requests[3]["query"], "order=asc")
        self.assertEqual(fixture.requests[4]["method"], "DELETE")
        rendered = json.dumps(result, ensure_ascii=False)
        for secret in (GO_SECRET, RAG_SECRET, HEADER_SECRET):
            self.assertNotIn(secret, rendered)
            self.assertNotIn(secret, fixture.requests[1]["body"]["text"])

    def test_two_requests_are_isolated_with_fresh_sessions_and_contexts(self):
        fixture = self.fixture.state
        fixture.assistant_factory = assistant_for_quotes
        provider = provider_for(self.fixture)
        search_results = {
            "Какие этапы включает контрольное мероприятие?": [
                chunk("c1", QUOTE1),
            ],
            "Какой предельный объём отчёта?": [
                chunk("c2", QUOTE2),
            ],
        }

        def fake_search(payload):
            return make_search_result(payload["question"], search_results[payload["question"]])

        first = engine.chat_answer(
            {"question": "Какие этапы включает контрольное мероприятие?", "top_k": 5,
             "history": [{"role": "user", "content": "Прошлый вопрос первого запроса"}]},
            provider=provider, config=CONFIG, search_func=fake_search,
        )
        second = engine.chat_answer(
            {"question": "Какой предельный объём отчёта?", "top_k": 5},
            provider=provider, config=CONFIG, search_func=fake_search,
        )
        self.assertEqual(first["status"], "answered")
        self.assertEqual(second["status"], "answered")
        self.assertEqual(first["citations"][0]["quote"], QUOTE1)
        self.assertEqual(second["citations"][0]["quote"], QUOTE2)
        self.assertEqual(fixture.sessions, {})
        creates = [item for item in fixture.requests if item["op"] == "create"]
        prompts = [item for item in fixture.requests if item["op"] == "prompt"]
        self.assertEqual(len(creates), 2)
        self.assertEqual(len(prompts), 2)
        self.assertEqual(len([item for item in fixture.requests if item["op"] == "delete"]), 2)
        self.assertEqual(creates[0]["body"], creates[1]["body"])
        self.assertEqual(creates[0]["body"]["location"], {"directory": fixture.location})
        self.assertFalse(any(item["op"] == "scratch" for item in fixture.requests))
        self.assertEqual([item["op"] for item in fixture.requests], [
            "create", "prompt", "wait", "messages", "delete",
            "create", "prompt", "wait", "messages", "delete",
        ])
        first_prompt, second_prompt = prompts[0]["body"]["text"], prompts[1]["body"]["text"]
        self.assertNotEqual(prompts[0]["sid"], prompts[1]["sid"])
        self.assertIn(QUOTE1, first_prompt)
        self.assertNotIn(QUOTE2, first_prompt)
        self.assertIn("Прошлый вопрос первого запроса", first_prompt)
        self.assertIn(QUOTE2, second_prompt)
        self.assertNotIn(QUOTE1, second_prompt)
        self.assertNotIn("Прошлый вопрос первого запроса", second_prompt)
        self.assertNotIn("Какие этапы включает контрольное мероприятие?", second_prompt)

    def test_http_errors_and_invalid_json_are_sanitized_and_sessions_deleted(self):
        fixture = self.fixture.state
        provider = provider_for(self.fixture)
        fixture.error_ops["prompt"] = (502, {
            "_tag": "ProviderRequestError", "providerID": "opencode-go",
            "reason": "provider", "message": "upstream " + GO_SECRET,
        })
        with self.assertRaises(engine.GenerationProviderError) as ctx:
            provider.generate(MESSAGES)
        message = str(ctx.exception)
        self.assertIn("HTTP 502", message)
        self.assertIn("ProviderRequestError", message)
        self.assertNotIn(GO_SECRET, message)
        self.assertEqual(self.fixture.ops(), ["create", "prompt", "delete"])
        self.assertEqual(fixture.sessions, {})

        fixture.requests.clear()
        fixture.error_ops.clear()
        fixture.raw_ops["messages"] = (200, b"not json " + GO_SECRET.encode("utf-8"))
        with self.assertRaises(engine.GenerationProviderError) as ctx:
            provider.generate(MESSAGES)
        self.assertEqual(str(ctx.exception), "OpenCode V2 returned invalid JSON")
        self.assertNotIn(GO_SECRET, str(ctx.exception))
        self.assertEqual(self.fixture.ops(), ["create", "prompt", "wait", "messages", "delete"])
        self.assertEqual(fixture.sessions, {})

    def test_cleanup_failure_after_success_is_safe(self):
        fixture = self.fixture.state
        fixture.assistant_factory = assistant_for_quotes
        fixture.error_ops["delete"] = (500, {"_tag": "UnknownError", "message": "cleanup " + GO_SECRET})
        provider = provider_for(self.fixture)
        custom_messages = [
            {"role": "system", "content": "СИСТЕМА"},
            {"role": "user", "content": QUOTE1},
        ]
        with self.assertRaises(engine.GenerationProviderError) as ctx:
            provider.generate(custom_messages)
        message = str(ctx.exception)
        self.assertIn("temporary session cleanup failed", message)
        self.assertIn("HTTP 500", message)
        self.assertNotIn(GO_SECRET, message)
        self.assertEqual(self.fixture.ops(), ["create", "prompt", "wait", "messages", "delete"])

    def test_timeout_over_real_http_interrupts_and_deletes_session(self):
        fixture = self.fixture.state
        fixture.delay_ops["wait"] = 0.8
        provider = provider_for(self.fixture)
        started = time.monotonic()
        with self.assertRaises(engine.GenerationProviderError) as ctx:
            provider.generate(MESSAGES, timeout=0.15)
        elapsed = time.monotonic() - started
        self.assertEqual(str(ctx.exception), "OpenCode V2 request timed out")
        self.assertLess(elapsed, 0.7)
        self.assertEqual(self.fixture.ops(),
                         ["create", "prompt", "wait", "interrupt", "delete"])
        self.assertEqual(fixture.sessions, {})

    def test_redirect_response_is_refused_and_session_deleted(self):
        fixture = self.fixture.state
        fixture.redirect_ops.add("wait")
        provider = provider_for(self.fixture)
        with self.assertRaises(engine.GenerationProviderError) as ctx:
            provider.generate(MESSAGES, timeout=2.0)
        message = str(ctx.exception)
        self.assertIn("HTTP 302", message)
        self.assertNotIn("redirect secret", message)
        self.assertEqual(self.fixture.ops(), ["create", "prompt", "wait", "delete"])
        self.assertEqual(fixture.redirect_hits, 0)
        self.assertEqual(fixture.sessions, {})

    def test_oversized_http_response_fails_safely_through_provider(self):
        fixture = self.fixture.state
        fixture.raw_ops["create"] = (200, b"x" * 65)
        provider = provider_for(self.fixture, max_response_bytes=64)
        with self.assertRaises(engine.GenerationProviderError) as ctx:
            provider.generate(MESSAGES)
        self.assertEqual(str(ctx.exception), "OpenCode V2 transport error")
        self.assertEqual(self.fixture.ops(), ["create"])
        self.assertEqual(fixture.sessions, {})


if __name__ == "__main__":
    unittest.main()
