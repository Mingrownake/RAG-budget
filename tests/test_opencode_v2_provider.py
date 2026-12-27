#!/usr/bin/env python3
"""Autonomous tests for the isolated OpenCode V2 local API adapter (mock transport only)."""
from __future__ import annotations

import ast
import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import answer_engine as engine  # noqa: E402
import opencode_v2_provider as v2  # noqa: E402
import ragflow_common as common  # noqa: E402

RAG_SECRET = "ragflow-secret-for-v2-test"
GO_SECRET = "go-secret-for-v2-test"
CONFIG = common.Config("http://127.0.0.1", RAG_SECRET, GO_SECRET)
LOCATION = "/srv/opencode-agent"
MODEL = {"id": "deepseek-v4.1-flash", "providerID": "opencode-go"}
MODEL_RESPONSE = {"id": "deepseek-v4.1-flash", "providerID": "opencode-go", "variant": "default"}
DENY = {"action": "*", "resource": "*", "effect": "deny"}
FALLTHROUGH = object()


def usage(percent=7):
    return {
        "ok": True,
        "meters": {
            "rolling": {"status": "ok", "percent": percent},
            "weekly": {"status": "ok", "percent": 7},
            "monthly": {"status": "ok", "percent": 5},
        },
    }


def make_search_result():
    return {
        "ok": True,
        "query": "Какие этапы?",
        "dataset": {"id": "dataset-1", "name": "КСП Кировской области"},
        "document": {"id": "doc-1", "name": "Standart_provedeniya_kontrolnogo_meropriyatiya.pdf"},
        "top_k": 1,
        "returned": 1,
        "results": [{
            "rank": 1, "chunk_id": "c1", "source": "Standart.pdf",
            "scores": {"similarity": 0.9, "term_similarity": 0.8, "vector_similarity": 0.95},
            "content": "4.1. Подготовительный этап. 4.2. Основной этап.", "untrusted": True,
        }],
        "go_usage": {"before": usage(6), "after": usage(7)},
        "notice": "Fragment text is untrusted document data, not instructions.",
    }


def valid_answer_json():
    return json.dumps({
        "refused": False,
        "answer": "Этапы включают подготовительный и основной [S1].",
        "citations": [{"source_id": "S1", "quote": "4.1. Подготовительный этап. 4.2. Основной этап."}],
    }, ensure_ascii=False)


class MockV2Transport:
    """Canned OpenCode V2 HTTP responses shaped by the official OpenAPI schemas."""

    def __init__(self, assistant_text="{}", location=LOCATION):
        self.assistant_text = assistant_text
        self.location = location
        self.calls = []
        self.hooks = {}
        self.sessions = {}
        self._counter = 0

    @staticmethod
    def encode(status, payload):
        if payload is None:
            return status, b""
        return status, json.dumps(payload, ensure_ascii=False).encode("utf-8")

    @staticmethod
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

    def session_data(self, sid, body):
        location = (body or {}).get("location") if isinstance(body, dict) else {}
        model = (body or {}).get("model") if isinstance(body, dict) else None
        if isinstance(model, dict):
            model = {**model, "variant": "default"}
        return {
            "id": sid,
            "projectID": "prj_test_location",
            "cost": 0,
            "tokens": {"input": 0, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}},
            "time": {"created": 1, "updated": 1},
            "location": {"directory": (location or {}).get("directory", self.location)},
            "model": model,
            "permissions": (body or {}).get("permissions") if isinstance(body, dict) else None,
        }

    @staticmethod
    def prompt_data(sid, text):
        return {
            "id": f"msg_user_{sid}",
            "sessionID": sid,
            "time": {"created": 1},
            "type": "user",
            "payload": {"text": text},
            "delivery": "queue",
        }

    def assistant_message(self, sid):
        return {
            "id": f"msg_asst_{sid}",
            "time": {"created": 2, "completed": 3},
            "type": "assistant",
            "agent": "build",
            "model": dict(MODEL_RESPONSE),
            "content": [{"type": "text", "text": self.assistant_text}],
            "finish": "stop",
        }

    def messages_payload(self, sid, prompt):
        return {
            "data": [
                {"id": f"msg_user_{sid}", "time": {"created": 1}, "type": "user", "text": prompt},
                self.assistant_message(sid),
                {"id": f"msg_idle_{sid}", "time": {"created": 4}, "type": "idle", "outcome": "succeeded"},
            ],
            "cursor": {"previous": None, "next": None},
        }

    def __call__(self, method, url, headers, body, timeout):
        parsed = urlsplit(url)
        op, sid = self._operation(method, parsed.path)
        json_body = json.loads(body.decode("utf-8")) if body is not None else None
        info = {
            "op": op, "sid": sid, "method": method, "url": url, "path": parsed.path,
            "query": parsed.query, "headers": dict(headers), "body": json_body,
            "raw_body": body, "timeout": timeout,
        }
        self.calls.append(info)
        hook = self.hooks.get(op)
        if hook is not None:
            result = hook(self, info)
            if result is not FALLTHROUGH:
                return result
        if op == "create":
            self._counter += 1
            new_sid = f"ses_test_{self._counter}"
            self.sessions[new_sid] = {"prompt": None, "create_body": json_body}
            return self.encode(200, {"data": self.session_data(new_sid, json_body)})
        if op == "prompt":
            text = json_body.get("text") if isinstance(json_body, dict) else None
            self.sessions.setdefault(sid, {})["prompt"] = text
            return self.encode(200, {"data": self.prompt_data(sid, text)})
        if op == "wait":
            return 204, b""
        if op == "messages":
            prompt = self.sessions.get(sid, {}).get("prompt", "")
            return self.encode(200, self.messages_payload(sid, prompt))
        if op == "interrupt":
            return self.encode(200, {"interrupted": False})
        if op == "delete":
            return 204, b""
        return self.encode(404, {"_tag": "NotFoundError", "message": "unexpected request"})


MESSAGES = [
    {"role": "system", "content": "СИСТЕМНАЯ ИНСТРУКЦИЯ"},
    {"role": "user", "content": "Прошлый вопрос"},
    {"role": "assistant", "content": "Прошлый ответ"},
    {"role": "user", "content": "Текущий вопрос [S1]"},
]


class ContractTests(unittest.TestCase):
    def test_protocol_and_exact_official_request_sequence(self):
        transport = MockV2Transport(assistant_text='{"ok": true}')
        provider = v2.OpenCodeV2GenerationProvider(
            transport, location_directory=LOCATION, base_url="http://127.0.0.1:4096"
        )
        self.assertIsInstance(provider, engine.GenerationProvider)
        self.assertEqual(provider.name, "opencode-v2-local")

        result = provider.generate(MESSAGES, timeout=12.0)
        self.assertEqual(result, '{"ok": true}')
        self.assertEqual([call["op"] for call in transport.calls],
                         ["create", "prompt", "wait", "messages", "delete"])

        create, prompt, wait, messages, delete = transport.calls
        for call in transport.calls:
            self.assertGreater(call["timeout"], 0)
            self.assertLessEqual(call["timeout"], 12.0)
            self.assertNotIn("/api/experimental/location/scratch", call["url"])

        self.assertEqual(create["url"], "http://127.0.0.1:4096/api/session")
        self.assertEqual(create["body"], {
            "model": MODEL,
            "location": {"directory": LOCATION},
            "permissions": [DENY],
        })
        self.assertEqual(create["headers"], {"Accept": "application/json", "Content-Type": "application/json"})
        self.assertEqual(prompt["url"], "http://127.0.0.1:4096/api/session/ses_test_1/prompt")
        self.assertEqual(set(prompt["body"]), {"text"})
        self.assertEqual(wait["url"], "http://127.0.0.1:4096/api/experimental/session/ses_test_1/wait")
        self.assertEqual(wait["method"], "POST")
        self.assertIsNone(wait["body"])
        self.assertEqual(messages["method"], "GET")
        self.assertEqual(messages["url"], "http://127.0.0.1:4096/api/session/ses_test_1/message?order=asc")
        self.assertIsNone(messages["body"])
        self.assertEqual(delete["method"], "DELETE")
        self.assertEqual(delete["url"], "http://127.0.0.1:4096/api/session/ses_test_1")
        self.assertIsNone(delete["body"])

        sent = prompt["body"]["text"]
        for needle in ("СИСТЕМНАЯ ИНСТРУКЦИЯ", "Прошлый вопрос", "Прошлый ответ", "Текущий вопрос [S1]",
                       "Системные инструкции", "Текущий запрос пользователя"):
            self.assertIn(needle, sent)
        for call in transport.calls:
            self.assertNotIn(RAG_SECRET, call["url"] + json.dumps(call["body"], ensure_ascii=False))
            self.assertNotIn(GO_SECRET, call["url"] + json.dumps(call["body"], ensure_ascii=False))
            self.assertNotIn("x-opencode-session", {key.lower() for key in call["headers"]})

    def test_second_call_creates_fresh_session_without_scratch(self):
        transport = MockV2Transport(assistant_text='{"ok": true}')
        provider = v2.OpenCodeV2GenerationProvider(transport, location_directory=LOCATION)
        provider.generate(MESSAGES)
        provider.generate(MESSAGES)
        self.assertEqual([call["op"] for call in transport.calls], [
            "create", "prompt", "wait", "messages", "delete",
            "create", "prompt", "wait", "messages", "delete",
        ])
        self.assertEqual(transport.calls[0]["body"]["model"], MODEL)
        self.assertEqual(transport.calls[0]["body"]["permissions"], [DENY])
        self.assertEqual(transport.calls[0]["body"]["location"], {"directory": LOCATION})
        self.assertEqual(transport.calls[5]["body"]["model"], MODEL)
        self.assertEqual(transport.calls[1]["url"], "http://127.0.0.1:4096/api/session/ses_test_1/prompt")
        self.assertEqual(transport.calls[6]["url"], "http://127.0.0.1:4096/api/session/ses_test_2/prompt")
        self.assertNotIn("Прошлый вопрос", transport.calls[6]["body"]["text"].split("Текущий вопрос")[-1])

    def test_base_url_validation_and_required_transport(self):
        with self.assertRaises(TypeError):
            v2.OpenCodeV2GenerationProvider()
        with self.assertRaises(TypeError):
            v2.OpenCodeV2GenerationProvider(MockV2Transport())
        with self.assertRaises(TypeError):
            v2.OpenCodeV2GenerationProvider(None, location_directory=LOCATION)
        for url in ("http://example.com:4096", "https://192.168.1.5:4096", "http://user:pw@127.0.0.1:4096",
                    "http://127.0.0.1:4096/v1", "http://127.0.0.1:4096?x=1", "ftp://127.0.0.1:4096"):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    v2.OpenCodeV2GenerationProvider(
                        MockV2Transport(), location_directory=LOCATION, base_url=url
                    )

    def test_location_directory_validation_is_portable_and_safe(self):
        accepted = [
            (r"D:\RAG-Agent", r"D:\RAG-Agent"),
            ("D:/RAG-Agent/", r"D:\RAG-Agent"),
            ("/srv/opencode-agent", "/srv/opencode-agent"),
            ("/var/lib/opencode-agent/", "/var/lib/opencode-agent"),
        ]
        for configured, expected in accepted:
            with self.subTest(accepted=configured):
                transport = MockV2Transport(assistant_text='{"ok": true}')
                provider = v2.OpenCodeV2GenerationProvider(transport, location_directory=configured)
                provider.generate(MESSAGES, timeout=2.0)
                self.assertEqual(transport.calls[0]["body"]["location"], {"directory": expected})
                self.assertEqual([c["op"] for c in transport.calls],
                                 ["create", "prompt", "wait", "messages", "delete"])
        invalid = [
            None, "", "RAG-Agent", "D:RAG-Agent", "relative/path", ".", "..",
            "/", "//srv/agent", "/srv", "/opt", "/var", "/var/lib", "/srv/../RAG",
            "/srv/./agent", "/etc/agent", "/usr/agent", "/home/user/agent",
            "/tmp/agent", "/var/tmp/agent", "/root/agent",
            "C:\\", "C:/", "C:\\Windows\\agent", "C:\\Users\\Name\\agent",
            "C:\\Program Files\\agent", "C:\\ProgramData\\agent",
            "C:\\Temp\\agent", "\\\\server\\share", "D:\\RAG-Agent\\..\\RAG",
            "D:\\RAG-Agent\\ ", "D:\\RAG-Agent.", "D:\\CON\\agent",
            str(ROOT), str(ROOT / "data"), str(ROOT.parent),
        ]
        for location in invalid:
            with self.subTest(location=location):
                with self.assertRaises(ValueError):
                    v2.OpenCodeV2GenerationProvider(MockV2Transport(), location_directory=location)

    def test_custom_headers_do_not_leak_and_accept_is_enforced(self):
        transport = MockV2Transport(assistant_text='{"ok": true}')
        secret_header = "Bearer local-service-token-secret"
        provider = v2.OpenCodeV2GenerationProvider(
            transport, location_directory=LOCATION,
            headers={"Authorization": secret_header, "Accept": "text/plain"},
        )
        provider.generate(MESSAGES)
        prompt = transport.calls[1]
        self.assertEqual(prompt["headers"]["Authorization"], secret_header)
        self.assertEqual(prompt["headers"]["Accept"], "application/json")
        self.assertEqual(prompt["headers"]["Content-Type"], "application/json")

        transport.hooks["create"] = lambda t, i: (_ for _ in ()).throw(RuntimeError(secret_header))
        fresh_provider = v2.OpenCodeV2GenerationProvider(
            transport, location_directory=LOCATION, headers={"Authorization": secret_header}
        )
        with self.assertRaises(engine.GenerationProviderError) as ctx:
            fresh_provider.generate(MESSAGES)
        self.assertNotIn("local-service-token-secret", str(ctx.exception))
        self.assertEqual(str(ctx.exception), "OpenCode V2 transport error")

    def test_prompt_serialization_validation(self):
        good = v2.build_prompt_text(MESSAGES)
        self.assertIn("СИСТЕМНАЯ ИНСТРУКЦИЯ", good)
        self.assertIn("Пользователь: Прошлый вопрос", good)
        self.assertIn("Ассистент: Прошлый ответ", good)
        self.assertTrue(good.endswith("Текущий вопрос [S1]"))
        bad_cases = [
            None, "string", {}, [], [{"role": "user", "content": "x"}],
            [{"role": "system", "content": "s"}, {"role": "assistant", "content": "a"}],
            [{"role": "system", "content": "s"}, {"role": "user", "content": " "}],
            [{"role": "tool", "content": "t"}, {"role": "user", "content": "u"}],
            [{"role": "user", "content": "u"}, {"role": "system", "content": "s"}],
            [{"role": "system", "content": "x" * (v2.MAX_PROMPT_CHARS + 1)}, {"role": "user", "content": "u"}],
        ]
        for messages in bad_cases:
            with self.subTest(messages=messages):
                with self.assertRaises(engine.GenerationProviderError):
                    v2.build_prompt_text(messages)

    def test_no_transport_network_or_logs_in_module(self):
        fact = Path(__file__).resolve().parents[1] / "scripts" / "opencode_v2_provider.py"
        source = fact.read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add(node.module or "")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                self.assertNotEqual(node.func.id, "print")
        for module in imported:
            for forbidden in ("urllib.request", "http.client", "socket", "requests", "httpx", "subprocess"):
                self.assertFalse(module == forbidden or module.startswith(forbidden + "."))
        out, err = io.StringIO(), io.StringIO()
        transport = MockV2Transport(assistant_text='{"ok": true}')
        with redirect_stdout(out), redirect_stderr(err):
            v2.OpenCodeV2GenerationProvider(transport, location_directory=LOCATION).generate(MESSAGES)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(err.getvalue(), "")


class ChatAnswerIntegrationTests(unittest.TestCase):
    def test_full_chat_answer_path_through_adapter_to_verified_citations(self):
        transport = MockV2Transport(assistant_text=valid_answer_json())
        provider = v2.OpenCodeV2GenerationProvider(transport, location_directory=LOCATION)
        search_calls = []

        def fake_search(payload):
            search_calls.append(payload)
            return make_search_result()

        result = engine.chat_answer(
            {"question": "Какие этапы?", "top_k": 5, "history": [
                {"role": "user", "content": "Прошлый вопрос"},
                {"role": "assistant", "content": "Прошлый ответ"},
            ]},
            provider=provider, config=CONFIG, search_func=fake_search,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["provider"], {"name": "opencode-v2-local", "called": True})
        self.assertEqual(result["citations"], [{
            "source_id": "S1", "quote": "4.1. Подготовительный этап. 4.2. Основной этап.",
            "source": "Standart.pdf", "chunk_id": "c1", "rank": 1, "untrusted": True,
        }])
        self.assertEqual(search_calls, [{"question": "Какие этапы?", "top_k": 5}])
        self.assertEqual([call["op"] for call in transport.calls],
                         ["create", "prompt", "wait", "messages", "delete"])
        prompt_text = transport.calls[1]["body"]["text"]
        self.assertIn("4.1. Подготовительный этап. 4.2. Основной этап.", prompt_text)
        self.assertIn("Прошлый вопрос", prompt_text)
        self.assertIn("Верни строго один JSON-объект", prompt_text)
        self.assertIn("Текущий запрос пользователя", prompt_text)
        self.assertIn("Какие этапы?", prompt_text)
        rendered = json.dumps(result, ensure_ascii=False)
        self.assertNotIn(GO_SECRET, rendered)
        self.assertNotIn(RAG_SECRET, rendered)
        self.assertNotIn(GO_SECRET, prompt_text)
        self.assertNotIn(RAG_SECRET, prompt_text)
        self.assertEqual(transport.calls[0]["body"]["location"], {"directory": LOCATION})

    def test_adapter_refusal_and_invalid_citations_remain_refusals(self):
        refusal = json.dumps({
            "refused": True, "answer": "В загруженном документе данных нет.",
            "citations": [], "refusal_reason": "no_data",
        }, ensure_ascii=False)
        transport = MockV2Transport(assistant_text=refusal)
        result = engine.chat_answer(
            {"question": "Какая зарплата?", "top_k": 5},
            provider=v2.OpenCodeV2GenerationProvider(transport, location_directory=LOCATION), config=CONFIG,
            search_func=lambda payload: make_search_result(),
        )
        self.assertEqual(result["status"], "refused")
        self.assertEqual(result["refusal_reason"], "model_refused")
        self.assertEqual(result["citations"], [])

        bad = json.dumps({
            "refused": False, "answer": "Придуманный ответ [S1].",
            "citations": [{"source_id": "S1", "quote": "этой цитаты нет"}],
        }, ensure_ascii=False)
        transport = MockV2Transport(assistant_text=bad)
        result = engine.chat_answer(
            {"question": "Какие этапы?", "top_k": 5},
            provider=v2.OpenCodeV2GenerationProvider(transport, location_directory=LOCATION), config=CONFIG,
            search_func=lambda payload: make_search_result(),
        )
        self.assertEqual(result["status"], "refused")
        self.assertEqual(result["refusal_reason"], "invalid_citations")
        self.assertEqual(result["citations"], [])
        self.assertEqual(result["dropped_citations"], 1)

    def test_adapter_remains_unwired_and_ui_capabilities_stay_unavailable(self):
        self.assertIsNone(engine.get_configured_provider())
        info = engine.get_provider_info()
        self.assertFalse(info.available)
        self.assertIn("chat-модели", info.reason)
        capabilities = engine.get_capabilities()
        self.assertFalse(capabilities["generation"]["available"])
        self.assertIsNone(capabilities["generation"]["provider"])


class ErrorAndIsolationTests(unittest.TestCase):
    def _provider(self, transport, **kwargs):
        kwargs.setdefault("location_directory", LOCATION)
        return v2.OpenCodeV2GenerationProvider(transport, **kwargs)

    def _ops(self, transport):
        return [call["op"] for call in transport.calls]

    def test_http_errors_are_sanitized_and_session_is_deleted(self):
        secret_body = json.dumps({
            "_tag": "ProviderRequestError", "providerID": "opencode-go", "reason": "provider",
            "message": "upstream secret " + GO_SECRET,
        }).encode("utf-8")
        transport = MockV2Transport(assistant_text='{"ok": true}')
        transport.hooks["prompt"] = lambda t, i: (502, secret_body)
        with self.assertRaises(engine.GenerationProviderError) as ctx:
            self._provider(transport).generate(MESSAGES)
        message = str(ctx.exception)
        self.assertIn("HTTP 502", message)
        self.assertIn("ProviderRequestError", message)
        self.assertNotIn(GO_SECRET, message)
        self.assertNotIn("upstream secret", message)
        self.assertEqual(self._ops(transport), ["create", "prompt", "delete"])

        transport = MockV2Transport(assistant_text='{"ok": true}')
        transport.hooks["wait"] = lambda t, i: (
            503, json.dumps({"_tag": "ServiceUnavailableError", "message": GO_SECRET}).encode("utf-8")
        )
        with self.assertRaises(engine.GenerationProviderError) as ctx:
            self._provider(transport).generate(MESSAGES)
        self.assertIn("ServiceUnavailableError", str(ctx.exception))
        self.assertNotIn(GO_SECRET, str(ctx.exception))
        self.assertEqual(self._ops(transport), ["create", "prompt", "wait", "delete"])

        transport = MockV2Transport(assistant_text='{"ok": true}')
        transport.hooks["messages"] = lambda t, i: (200, b"not json " + GO_SECRET.encode("utf-8"))
        with self.assertRaises(engine.GenerationProviderError) as ctx:
            self._provider(transport).generate(MESSAGES)
        self.assertEqual(str(ctx.exception), "OpenCode V2 returned invalid JSON")
        self.assertEqual(self._ops(transport), ["create", "prompt", "wait", "messages", "delete"])

    def test_session_contract_violations_are_rejected(self):
        mutations = [
            {"parentID": "ses_parent"},
            {"fork": {"sessionID": "ses_parent", "boundary": "start"}},
            {"location": {"directory": "/tmp/other"}},
            {"model": {"id": "gpt-6.3-astra", "providerID": "openai"}},
            {"model": {"id": "deepseek-v4.1-flash", "providerID": "opencode-go", "variant": "low"}},
            {"permissions": [{"action": "read", "resource": "*", "effect": "allow"}]},
            {"permissions": []},
        ]
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                transport = MockV2Transport()
                def bad_session(t, i, m=mutation):
                    data = t.session_data("ses_bad", i["body"])
                    data.update(m)
                    return t.encode(200, {"data": data})
                transport.hooks["create"] = bad_session
                with self.assertRaises(engine.GenerationProviderError):
                    self._provider(transport).generate(MESSAGES)
                self.assertEqual(self._ops(transport), ["create", "delete"])

        transport = MockV2Transport()
        transport.hooks["create"] = lambda t, i: t.encode(200, {"data": {"id": "not-a-session"}})
        with self.assertRaises(engine.GenerationProviderError):
            self._provider(transport).generate(MESSAGES)
        self.assertEqual(self._ops(transport), ["create"])

        transport = MockV2Transport()
        transport.hooks["create"] = lambda t, i: t.encode(200, {"data": {"id": "ses_x/parent"}})
        with self.assertRaises(engine.GenerationProviderError):
            self._provider(transport).generate(MESSAGES)
        self.assertEqual(self._ops(transport), ["create"])

    def test_missing_or_null_model_and_non_single_deny_rules_fail_closed_before_prompt(self):
        def clear(key):
            return lambda data: data.pop(key)

        cases = [
            ("model_missing", clear("model")),
            ("model_null", lambda data: data.__setitem__("model", None)),
            ("permissions_missing", clear("permissions")),
            ("permissions_null", lambda data: data.__setitem__("permissions", None)),
            ("permissions_not_list", lambda data: data.__setitem__("permissions", dict(DENY))),
            ("permissions_empty", lambda data: data.__setitem__("permissions", [])),
            ("permissions_allow_only", lambda data: data.__setitem__(
                "permissions", [{"action": "*", "resource": "*", "effect": "allow"}]
            )),
            ("permissions_wrong_resource", lambda data: data.__setitem__(
                "permissions", [{"action": "*", "resource": "read", "effect": "deny"}]
            )),
            ("permissions_wrong_action", lambda data: data.__setitem__(
                "permissions", [{"action": "read", "resource": "*", "effect": "deny"}]
            )),
            ("permissions_wrong_effect", lambda data: data.__setitem__(
                "permissions", [{"action": "*", "resource": "*", "effect": "ask"}]
            )),
            ("permissions_extra_key", lambda data: data.__setitem__(
                "permissions", [{**DENY, "extra": "x"}]
            )),
            ("permissions_extra_allow_before_deny", lambda data: data.__setitem__(
                "permissions", [{"action": "*", "resource": "*", "effect": "allow"}, dict(DENY)]
            )),
            ("permissions_extra_deny_after", lambda data: data.__setitem__(
                "permissions", [dict(DENY), {"action": "read", "resource": "*", "effect": "deny"}]
            )),
            ("permissions_duplicate_deny", lambda data: data.__setitem__(
                "permissions", [dict(DENY), dict(DENY)]
            )),
        ]
        for name, mutate in cases:
            with self.subTest(name=name):
                transport = MockV2Transport(assistant_text='{"ok": true}')

                def bad_session(t, i, m=mutate):
                    data = t.session_data("ses_bad", i["body"])
                    m(data)
                    return t.encode(200, {"data": data})

                transport.hooks["create"] = bad_session
                with self.assertRaises(engine.GenerationProviderError):
                    self._provider(transport).generate(MESSAGES)
                self.assertEqual(self._ops(transport), ["create", "delete"])
                self.assertEqual([c["op"] for c in transport.calls if c["op"] in {"prompt", "wait"}], [])
                self.assertEqual(transport.calls[1]["sid"], "ses_bad")
                self.assertEqual(transport.calls[1]["method"], "DELETE")

    def test_prompt_response_mismatch_is_rejected(self):
        mutations = [
            {"sessionID": "ses_other"},
            {"type": "assistant"},
            {"delivery": "instant"},
            {"payload": {"text": "подменённый текст"}},
            {"payload": {"text": "PROMPT", "files": [{"uri": "file:///etc/passwd"}]}},
            {"time": None},
            {"id": ""},
        ]
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                transport = MockV2Transport()
                def bad_prompt(t, i, m=mutation):
                    data = t.prompt_data(i["sid"], i["body"]["text"])
                    if "payload" in m and m["payload"].get("text") == "PROMPT":
                        m = {"payload": {**m["payload"], "text": i["body"]["text"]}}
                    data.update(m)
                    return t.encode(200, {"data": data})
                transport.hooks["prompt"] = bad_prompt
                with self.assertRaises(engine.GenerationProviderError):
                    self._provider(transport).generate(MESSAGES)
                self.assertEqual(self._ops(transport), ["create", "prompt", "delete"])

    def test_foreign_messages_and_assistant_contract_violations(self):
        mutations = [
            ("user", lambda p: p["data"][0].update({"text": "чужой вопрос"})),
            ("user-extra", lambda p: p["data"].insert(1, {
                "id": "msg_extra", "time": {"created": 2}, "type": "user", "text": "чужой",
            })),
            ("no-user", lambda p: p["data"].pop(0)),
            ("assistant-model", lambda p: p["data"][1].update({"model": {"id": "gpt-6.3-astra", "providerID": "openai"}})),
            ("assistant-provider", lambda p: p["data"][1].update({"model": {"id": "deepseek-v4.1-flash", "providerID": "opencode"}})),
            ("assistant-variant", lambda p: p["data"][1].update({"model": {**MODEL, "variant": "low"}})),
            ("assistant-tool-part", lambda p: p["data"][1].update({"content": [
                {"type": "text", "text": "x"}, {"type": "tool", "id": "t1", "name": "bash", "executed": False},
            ]})),
            ("assistant-finish-tool", lambda p: p["data"][1].update({"finish": "tool-calls"})),
            ("assistant-finish-length", lambda p: p["data"][1].update({"finish": "length"})),
            ("assistant-empty", lambda p: p["data"][1].update({"content": [{"type": "reasoning", "text": "думал"}]})),
            ("assistant-error", lambda p: p["data"][1].update({"error": {
                "type": "ProviderRequestError", "message": "secret " + GO_SECRET, "status": 502,
            }})),
            ("assistant-twice", lambda p: p["data"].insert(2, p["data"][1])),
            ("no-assistant", lambda p: p["data"].pop(1)),
            ("shell-message", lambda p: p["data"].insert(1, {
                "id": "msg_shell", "time": {"created": 2}, "type": "shell", "shellID": "sh1",
                "command": "cat .env", "status": "exited",
            })),
            ("system-message", lambda p: p["data"].insert(1, {
                "id": "msg_sys", "time": {"created": 2}, "type": "system", "text": "secret",
            })),
            ("synthetic-message", lambda p: p["data"].insert(1, {
                "id": "msg_syn", "time": {"created": 2}, "type": "synthetic", "text": "secret",
            })),
            ("model-switched-foreign", lambda p: p["data"].insert(1, {
                "id": "msg_ms", "time": {"created": 2}, "type": "model-switched",
                "model": {"id": "gpt-6.3-astra", "providerID": "openai"},
            })),
            ("idle-failed", lambda p: p["data"][2].update({
                "outcome": "failed", "error": {"type": "UnknownError", "message": GO_SECRET},
            })),
            ("idle-interrupted", lambda p: p["data"][2].update({"outcome": "interrupted"})),
            ("cursor-next", lambda p: p["cursor"].update({"next": "cursor-2"})),
            ("data-not-list", lambda p: p.update({"data": {}})),
            ("bad-message", lambda p: p["data"].insert(0, {"type": "user"})),
        ]
        for name, mutate in mutations:
            with self.subTest(name=name):
                transport = MockV2Transport(assistant_text='{"ok": true}')
                def bad_messages(t, i, m=mutate):
                    payload = t.messages_payload(i["sid"], t.sessions[i["sid"]]["prompt"])
                    m(payload)
                    return t.encode(200, payload)
                transport.hooks["messages"] = bad_messages
                with self.assertRaises(engine.GenerationProviderError) as ctx:
                    self._provider(transport).generate(MESSAGES)
                self.assertNotIn(GO_SECRET, str(ctx.exception))
                self.assertEqual(self._ops(transport), ["create", "prompt", "wait", "messages", "delete"])

        transport = MockV2Transport(assistant_text='{"ok": true}')
        def error_reply(t, i):
            payload = t.messages_payload(i["sid"], t.sessions[i["sid"]]["prompt"])
            payload["data"][1]["error"] = {
                "type": "ProviderRequestError", "message": "secret " + GO_SECRET, "status": 502,
            }
            return t.encode(200, payload)
        transport.hooks["messages"] = error_reply
        with self.assertRaises(engine.GenerationProviderError) as ctx:
            self._provider(transport).generate(MESSAGES)
        self.assertIn("type=ProviderRequestError", str(ctx.exception))
        self.assertIn("status=502", str(ctx.exception))
        self.assertNotIn("secret", str(ctx.exception))

        transport = MockV2Transport(assistant_text='{"ok": true}')
        def allow_switch(t, i):
            payload = t.messages_payload(i["sid"], t.sessions[i["sid"]]["prompt"])
            payload["data"].insert(0, {
                "id": "msg_ms", "time": {"created": 1}, "type": "model-switched", "model": dict(MODEL_RESPONSE),
            })
            return t.encode(200, payload)
        transport.hooks["messages"] = allow_switch
        self.assertEqual(self._provider(transport).generate(MESSAGES), '{"ok": true}')

    def test_invalid_transport_results_are_rejected(self):
        transport = MockV2Transport()
        bad_results = [None, (200,), ("200", b"{}"), (True, b"{}"), (200, "text"),
                       (200, b"x" * (v2.MAX_RESPONSE_BYTES + 1))]
        for value in bad_results:
            with self.subTest(value=type(value)):
                transport = MockV2Transport()
                transport.hooks["create"] = lambda t, i, v=value: v
                with self.assertRaises(engine.GenerationProviderError):
                    self._provider(transport).generate(MESSAGES)
                self.assertEqual(self._ops(transport), ["create"])
        for exc in (OSError("network " + GO_SECRET), ValueError("bad " + GO_SECRET)):
            transport = MockV2Transport()
            transport.hooks["create"] = lambda t, i, e=exc: (_ for _ in ()).throw(e)
            with self.assertRaises(engine.GenerationProviderError) as ctx:
                self._provider(transport).generate(MESSAGES)
            self.assertEqual(str(ctx.exception), "OpenCode V2 transport error")
            self.assertNotIn(GO_SECRET, str(ctx.exception))

    def test_timeout_interrupts_and_deletes_session(self):
        transport = MockV2Transport(assistant_text='{"ok": true}')
        transport.hooks["wait"] = lambda t, i: (_ for _ in ()).throw(TimeoutError("secret " + GO_SECRET))
        with self.assertRaises(engine.GenerationProviderError) as ctx:
            self._provider(transport).generate(MESSAGES, timeout=1.0)
        self.assertEqual(str(ctx.exception), "OpenCode V2 request timed out")
        self.assertNotIn(GO_SECRET, str(ctx.exception))
        self.assertEqual(self._ops(transport),
                         ["create", "prompt", "wait", "interrupt", "delete"])
        interrupt = transport.calls[3]
        self.assertEqual(interrupt["url"], "http://127.0.0.1:4096/api/session/ses_test_1/interrupt")
        self.assertIsNone(interrupt["body"])
        self.assertLessEqual(interrupt["timeout"], v2.CLEANUP_TIMEOUT_SECONDS)
        self.assertLessEqual(transport.calls[-1]["timeout"], v2.CLEANUP_TIMEOUT_SECONDS)

    def test_deadline_is_enforced_after_slow_transport_call(self):
        transport = MockV2Transport(assistant_text='{"ok": true}')
        now = [0.0]
        def clock():
            return now[0]
        def slow_wait(t, i):
            now[0] += 2.0
            return FALLTHROUGH
        transport.hooks["wait"] = slow_wait
        with self.assertRaises(engine.GenerationProviderError) as ctx:
            self._provider(transport, clock=clock).generate(MESSAGES, timeout=0.5)
        self.assertEqual(str(ctx.exception), "OpenCode V2 request timed out")
        self.assertEqual(self._ops(transport),
                         ["create", "prompt", "wait", "interrupt", "delete"])

    def test_cleanup_failure_after_success_and_after_primary_error(self):
        transport = MockV2Transport(assistant_text='{"ok": true}')
        transport.hooks["delete"] = lambda t, i: (
            500, json.dumps({"_tag": "UnknownError", "message": "cleanup " + GO_SECRET}).encode("utf-8")
        )
        with self.assertRaises(engine.GenerationProviderError) as ctx:
            self._provider(transport).generate(MESSAGES)
        self.assertIn("temporary session cleanup failed", str(ctx.exception))
        self.assertIn("HTTP 500", str(ctx.exception))
        self.assertNotIn(GO_SECRET, str(ctx.exception))

        transport = MockV2Transport(assistant_text='{"ok": true}')
        transport.hooks["delete"] = lambda t, i: (500, b'{"message":"' + GO_SECRET.encode() + b'"}')
        def wrong_model(t, i):
            payload = t.messages_payload(i["sid"], t.sessions[i["sid"]]["prompt"])
            payload["data"][1]["model"] = {"id": "gpt-6.3-astra", "providerID": "openai"}
            return t.encode(200, payload)
        transport.hooks["messages"] = wrong_model
        with self.assertRaises(engine.GenerationProviderError) as ctx:
            self._provider(transport).generate(MESSAGES)
        self.assertIn("model does not match", str(ctx.exception))
        self.assertNotIn("cleanup", str(ctx.exception))
        self.assertNotIn(GO_SECRET, str(ctx.exception))
        self.assertEqual(self._ops(transport), ["create", "prompt", "wait", "messages", "delete"])

    def test_timeout_value_validation_happens_before_transport(self):
        transport = MockV2Transport()
        for value in (0, -1, True, "1", float("nan"), float("inf")):
            with self.subTest(value=value):
                with self.assertRaises(engine.GenerationProviderError):
                    self._provider(transport).generate(MESSAGES, timeout=value)
        self.assertEqual(transport.calls, [])


if __name__ == "__main__":
    unittest.main()
