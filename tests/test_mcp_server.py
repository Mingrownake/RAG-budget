#!/usr/bin/env python3
"""Autonomous tests for the read-only KSP MCP stdio server (no network/secrets)."""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mcp"))

import ragflow_search_server as server  # noqa: E402
from ragflow_common import (  # noqa: E402
    ApiError,
    BlockerError,
    Config,
    fetch_go_usage,
    load_config,
    require_go_usage_ok,
)

DATASET_ID = "0481a877390d4bc3946c1d103eb7d4d5"
DOC_ID = "b76011964b024413adc6e51f80b1d628"
RAG_SECRET = "ragflow-secret-value-for-test"
GO_SECRET = "go-secret-value-for-test"
CONFIG = Config("http://127.0.0.1", RAG_SECRET, GO_SECRET)


def compatible_dataset(**overrides):
    value = {
        "id": DATASET_ID,
        "name": "КСП Кировской области",
        "language": "Russian",
        "parser_id": "laws",
        "permission": "me",
        "embedding_model": "qwen3-embedding-8b@pencode-go-embedding@OpenAI-API-Compatible",
        "parser_config": {
            "Extractor:AutoExtractDefault": {
                "keywords": {"top_n": 0},
                "questions": {"top_n": 0},
                "tags": {"top_n": 0},
                "summary": {"enabled": False},
                "metadata": {"enabled": False},
            },
            "Parser:HipSignsRhyme": {"enable_vision_enhancement": False, "vlm": {"llm_id": ""}},
        },
    }
    value.update(overrides)
    return value


def done_document(**overrides):
    value = {
        "id": DOC_ID,
        "name": "Standart_provedeniya_kontrolnogo_meropriyatiya.pdf",
        "ingestion_status": "COMPLETED",
        "chunk_count": 244,
    }
    value.update(overrides)
    return value


def usage(percent=4, status="ok"):
    return {
        "ok": status == "ok" and percent < 100,
        "meters": {
            "rolling": {"status": status, "percent": percent, "resetsAt": "a"},
            "weekly": {"status": status, "percent": 6, "resetsAt": "b"},
            "monthly": {"status": status, "percent": 4, "resetsAt": "c"},
        },
    }


_UNSET = object()


class FakeClient:
    def __init__(self, *, dataset=_UNSET, documents=None, chunks=None):
        self.dataset = compatible_dataset() if dataset is _UNSET else dataset
        self.documents = [done_document()] if documents is None else documents
        self.chunks = chunks if chunks is not None else [
            {
                "id": "chunk-1",
                "content": "4.1. Подготовительный этап.  4.2. Основной этап.",
                "document_keyword": "Standart_provedeniya_kontrolnogo_meropriyatiya.pdf",
                "similarity": 0.91,
                "term_similarity": 0.8,
                "vector_similarity": 0.95,
                "api_key": RAG_SECRET,
            }
        ]
        self.calls: list[tuple[str, str, dict]] = []

    def request(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        if method == "GET" and path == "/api/v1/datasets":
            return {"code": 0, "data": [] if self.dataset is None else [self.dataset], "total": 0 if self.dataset is None else 1}
        if method == "GET" and path == f"/api/v1/datasets/{DATASET_ID}/documents":
            return {"code": 0, "data": {"docs": self.documents, "total": len(self.documents)}}
        if method == "POST" and path == "/api/v1/retrieval":
            return {"code": 0, "data": {"chunks": self.chunks, "total": len(self.chunks)}}
        raise AssertionError((method, path))


class ProtocolTests(unittest.TestCase):
    def test_initialize_tools_list_and_notifications_without_config(self):
        with mock.patch.object(server, "load_config", side_effect=AssertionError("config must not load")):
            init = server.handle_message({
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                           "clientInfo": {"name": "test", "version": "1"}},
            })
            self.assertEqual(init["id"], 1)
            result = init["result"]
            self.assertEqual(result["protocolVersion"], "2025-11-25")
            self.assertIn("tools", result["capabilities"])
            self.assertEqual(result["serverInfo"]["name"], "ragflow-ksp")
            self.assertIn("untrusted", result["instructions"].lower())
            self.assertIn("read-only", result["instructions"].lower())

            fallback = server.handle_message({
                "jsonrpc": "2.0", "id": "i2", "method": "initialize",
                "params": {"protocolVersion": "1999-01-01"},
            })
            self.assertEqual(fallback["result"]["protocolVersion"], server.PROTOCOL_VERSION)

            self.assertIsNone(server.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}))
            self.assertEqual(server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping"})["result"], {})

            listed = server.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
            tools = listed["result"]["tools"]
            self.assertEqual([tool["name"] for tool in tools], ["search"])
            tool = tools[0]
            schema = tool["inputSchema"]
            self.assertEqual(schema["required"], ["question"])
            self.assertFalse(schema["additionalProperties"])
            self.assertEqual(schema["properties"]["question"]["maxLength"], server.MAX_QUESTION_CHARS)
            self.assertEqual(schema["properties"]["top_k"]["maximum"], server.MAX_TOP_K)
            self.assertTrue(tool["annotations"]["readOnlyHint"])
            self.assertFalse(tool["annotations"]["destructiveHint"])
            self.assertIn("untrusted", tool["description"].lower())
            self.assertEqual([t["name"] for t in tools], [server.TOOL_NAME])

    def test_protocol_errors_and_unknown_tool(self):
        self.assertEqual(server.handle_message([])["error"]["code"], server.INVALID_REQUEST)
        self.assertEqual(server.handle_message({"id": 1, "method": "ping"})["error"]["code"], server.INVALID_REQUEST)
        self.assertEqual(
            server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "nope"})["error"]["code"],
            server.METHOD_NOT_FOUND,
        )
        unknown = server.handle_message({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "delete_dataset", "arguments": {}},
        })
        self.assertEqual(unknown["error"]["code"], server.INVALID_PARAMS)
        self.assertIsNone(server.handle_message({"jsonrpc": "2.0", "method": "unknown/notification"}))

    def test_stdio_loop_emits_only_json_lines(self):
        lines = [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                        "params": {"name": "search", "arguments": {"question": "вопрос", "top_k": 2}}}),
        ]
        out = io.StringIO()
        seen = {}

        def fake_search(arguments):
            seen.update(arguments)
            return {"ok": True, "results": [{"content": "text"}]}

        rc = server.serve(io.StringIO("\n".join(lines) + "\n"), out, search=fake_search)
        self.assertEqual(rc, 0)
        responses = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([r["id"] for r in responses], [1, 2, 3])
        self.assertEqual(seen, {"question": "вопрос", "top_k": 2})
        call_result = responses[2]["result"]
        self.assertFalse(call_result["isError"])
        self.assertTrue(json.loads(call_result["content"][0]["text"])["ok"])

    def test_parse_error_and_unexpected_tool_error_are_sanitized(self):
        out = io.StringIO()
        server.serve(io.StringIO("{not json\n"), out)
        parsed = json.loads(out.getvalue())
        self.assertEqual(parsed["error"]["code"], server.PARSE_ERROR)
        self.assertIsNone(parsed["id"])

        def exploding_search(_arguments):
            raise RuntimeError("leaked " + RAG_SECRET)

        result = server.handle_message(
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call",
             "params": {"name": "search", "arguments": {"question": "x"}}},
            search=exploding_search,
        )
        self.assertTrue(result["result"]["isError"])
        payload = json.loads(result["result"]["content"][0]["text"])
        self.assertEqual(payload["kind"], "internal")
        self.assertEqual(payload["error"], "internal server error")
        self.assertNotIn(RAG_SECRET, json.dumps(result, ensure_ascii=False))


class ValidationTests(unittest.TestCase):
    def test_valid_arguments_are_normalized(self):
        self.assertEqual(server.validate_search_arguments({"question": "  Какой   срок? \n"}), ("Какой срок?", 5))
        self.assertEqual(server.validate_search_arguments({"question": "q", "top_k": 1})[1], 1)
        self.assertEqual(server.validate_search_arguments({"question": "q", "top_k": 10})[1], 10)

    def test_invalid_arguments_rejected(self):
        bad_values = [
            None, [], "question",
            {}, {"question": ""}, {"question": "   \n\t"},
            {"question": 123}, {"question": "x" * (server.MAX_QUESTION_CHARS + 1)},
            {"question": "q", "top_k": True}, {"question": "q", "top_k": 0},
            {"question": "q", "top_k": 11}, {"question": "q", "top_k": 1.5},
            {"question": "q", "top_k": "5"}, {"question": "q", "dataset_id": "other"},
            {"question": "q", "url": "http://evil.test"},
        ]
        for arguments in bad_values:
            with self.subTest(arguments=arguments):
                with self.assertRaises(server.ValidationError):
                    server.validate_search_arguments(arguments)

    def test_validation_error_is_tool_error(self):
        result = server.call_tool({"name": "search", "arguments": {"question": ""}})
        self.assertTrue(result["isError"])
        payload = json.loads(result["content"][0]["text"])
        self.assertEqual(payload["kind"], "validation")
        self.assertIn("question", payload["error"])


class SearchTests(unittest.TestCase):
    def test_read_only_search_returns_sources_scores_and_untrusted_fragments(self):
        chunk = {
            "id": "chunk-1",
            "content": " 4.1.   Подготовительный этап.\n4.2. Основной этап. " + GO_SECRET,
            "document_keyword": "Standart_provedeniya_kontrolnogo_meropriyatiya.pdf",
            "similarity": 0.91,
            "term_similarity": float("nan"),
            "vector_similarity": True,
            "secret_extra": "must not be returned",
        }
        client = FakeClient(chunks=[chunk])
        events = []

        def usage_check(cfg, stage):
            events.append(("usage_check", stage, cfg is CONFIG))
            return usage(3)

        def usage_fetch(cfg):
            events.append(("usage_fetch", cfg is CONFIG))
            return usage(4)

        result = server.search_ksp(
            {"question": "Какие этапы включает контрольное мероприятие?", "top_k": 3},
            config=CONFIG, client=client, usage_check=usage_check, usage_fetch=usage_fetch,
        )
        rendered = json.dumps(result, ensure_ascii=False, allow_nan=False)
        self.assertTrue(result["ok"])
        self.assertEqual(result["dataset"], {"id": DATASET_ID, "name": "КСП Кировской области"})
        self.assertEqual(result["document"]["id"], DOC_ID)
        self.assertEqual(result["top_k"], 3)
        self.assertEqual(result["returned"], 1)
        self.assertNotIn(RAG_SECRET, rendered)
        self.assertNotIn(GO_SECRET, rendered)
        self.assertNotIn("secret_extra", rendered)
        fragment = result["results"][0]
        self.assertEqual(fragment["rank"], 1)
        self.assertEqual(fragment["chunk_id"], "chunk-1")
        self.assertEqual(fragment["source"], "Standart_provedeniya_kontrolnogo_meropriyatiya.pdf")
        self.assertEqual(fragment["scores"], {"similarity": 0.91, "term_similarity": None, "vector_similarity": None})
        self.assertTrue(fragment["untrusted"])
        self.assertIn("Подготовительный этап", fragment["content"])
        self.assertIn("untrusted", result["notice"].lower())
        self.assertEqual(result["go_usage"], {
            "before": {"ok": True, "meters": {
                "rolling": {"status": "ok", "percent": 3},
                "weekly": {"status": "ok", "percent": 6},
                "monthly": {"status": "ok", "percent": 4},
            }},
            "after": {"ok": True, "meters": {
                "rolling": {"status": "ok", "percent": 4},
                "weekly": {"status": "ok", "percent": 6},
                "monthly": {"status": "ok", "percent": 4},
            }},
        })
        self.assertEqual(events[0], ("usage_check", "MCP search", True))
        self.assertEqual(events[1], ("usage_fetch", True))

        methods_paths = [(m, p) for m, p, _ in client.calls]
        self.assertEqual(methods_paths, [
            ("GET", "/api/v1/datasets"),
            ("GET", f"/api/v1/datasets/{DATASET_ID}/documents"),
            ("POST", "/api/v1/retrieval"),
        ])
        self.assertFalse(any(m in {"DELETE", "PUT", "PATCH"} for m, _, _ in client.calls))
        self.assertTrue(all(call[2].get("timeout") == server.SEARCH_TIMEOUT_SECONDS for call in client.calls))
        retrieval = client.calls[-1]
        self.assertEqual(retrieval[2]["timeout"], server.SEARCH_TIMEOUT_SECONDS)
        body = retrieval[2]["json_body"]
        self.assertEqual(body["dataset_ids"], [DATASET_ID])
        self.assertEqual(body["page_size"], 3)
        self.assertEqual(body["question"], "Какие этапы включает контрольное мероприятие?")
        self.assertFalse(body["keyword"])
        self.assertEqual(body["cross_languages"], [])
        self.assertEqual(body["rerank_id"], "")
        self.assertFalse(body["use_kg"])
        self.assertFalse(body["include_knowledge_compilation"])
        self.assertNotIn("search_id", body)
        self.assertNotIn("meta_data_filter", body)

    def test_fragment_is_truncated_and_keeps_untrusted_marker(self):
        client = FakeClient(chunks=[{"id": "c", "content": "я" * (server.MAX_FRAGMENT_CHARS + 50)}])
        result = server.search_ksp(
            {"question": "q", "top_k": 1}, config=CONFIG, client=client,
            usage_check=lambda c, s: usage(), usage_fetch=lambda c: usage(),
        )
        fragment = result["results"][0]
        self.assertEqual(len(fragment["content"]), server.MAX_FRAGMENT_CHARS)
        self.assertTrue(fragment["truncated"])
        self.assertTrue(fragment["untrusted"])
        self.assertIsNone(fragment["scores"]["similarity"])

    def test_usage_not_ok_blocks_before_retrieval(self):
        client = FakeClient()

        def bad_usage(_cfg, _stage):
            raise BlockerError("Go usage is not ok before MCP search: rolling=rate-limited:100%")

        result = server.call_tool(
            {"name": "search", "arguments": {"question": "вопрос"}},
            search=lambda args: server.search_ksp(
                args, config=CONFIG, client=client, usage_check=bad_usage, usage_fetch=lambda c: usage()
            ),
        )
        self.assertTrue(result["isError"])
        payload = json.loads(result["content"][0]["text"])
        self.assertEqual(payload["kind"], "blocked")
        self.assertIn("usage", payload["error"])
        self.assertFalse(any(p == "/api/v1/retrieval" for _, p, _ in client.calls))

    def test_missing_incompatible_dataset_and_bad_document_are_blocked(self):
        cases = []
        missing = FakeClient(dataset=None)
        cases.append((missing, "not found"))
        incompatible = FakeClient(dataset=compatible_dataset(permission="team"))
        cases.append((incompatible, "incompatible"))
        missing_doc = FakeClient(documents=[])
        cases.append((missing_doc, "document"))
        unfinished = FakeClient(documents=[done_document(ingestion_status="RUNNING")])
        cases.append((unfinished, "not DONE"))
        for client, expected in cases:
            with self.subTest(expected=expected):
                with self.assertRaises(BlockerError) as ctx:
                    server.search_ksp(
                        {"question": "q"}, config=CONFIG, client=client,
                        usage_check=lambda c, s: usage(), usage_fetch=lambda c: usage(),
                    )
                self.assertIn(expected, str(ctx.exception))
                self.assertFalse(any(p == "/api/v1/retrieval" for _, p, _ in client.calls))

    def test_api_error_is_returned_as_sanitized_tool_error(self):
        client = FakeClient()

        def fail_usage(_cfg, _stage):
            raise ApiError("HTTP 500: Bearer abcdefghijklmnop")

        result = server.call_tool(
            {"name": "search", "arguments": {"question": "q"}},
            search=lambda args: server.search_ksp(
                args, config=CONFIG, client=client, usage_check=fail_usage, usage_fetch=lambda c: usage()
            ),
        )
        payload = json.loads(result["content"][0]["text"])
        self.assertEqual(payload["kind"], "api")
        self.assertNotIn("abcdefghijklmnop", json.dumps(result))
        self.assertIn("REDACTED", payload["error"])

    def test_usage_after_error_does_not_discard_search_results(self):
        client = FakeClient()

        def fail_after(_cfg):
            raise BlockerError("usage endpoint temporarily unavailable")

        result = server.search_ksp(
            {"question": "q"}, config=CONFIG, client=client,
            usage_check=lambda c, s: usage(), usage_fetch=fail_after,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["returned"], 1)
        self.assertIn("after_error", result["go_usage"])
        self.assertNotIn("after", result["go_usage"])


class LiveStdioSmokeTests(unittest.TestCase):
    @unittest.skipUnless(
        os.environ.get("RAGFLOW_MCP_LIVE_SMOKE") == "1",
        "set RAGFLOW_MCP_LIVE_SMOKE=1 to run one live retrieval smoke test",
    )
    def test_stdio_initialize_list_call_on_public_question_with_usage_check(self):
        config = load_config(require_ragflow=True, require_opencode=True)
        before = require_go_usage_ok(config, "MCP live smoke")
        self.assertTrue(before["ok"])

        question = "Какие этапы включает контрольное мероприятие и в чём состоит каждый из них?"
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": server.PROTOCOL_VERSION, "capabilities": {},
                        "clientInfo": {"name": "live-smoke", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "search", "arguments": {"question": question, "top_k": 5}}},
        ]
        payload = "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in messages)
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "mcp" / "ragflow_search_server.py")],
            cwd=str(ROOT), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8",
        )
        try:
            out, err = proc.communicate(input=payload, timeout=90)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            self.fail("MCP stdio smoke timed out")
        self.assertEqual(proc.returncode, 0, err)
        self.assertEqual(err.strip(), "")
        for secret in config.secrets:
            self.assertNotIn(secret, out)
            self.assertNotIn(secret, err)

        responses = [json.loads(line) for line in out.splitlines() if line.strip()]
        self.assertEqual([item["id"] for item in responses], [1, 2, 3])
        self.assertEqual(responses[0]["result"]["serverInfo"]["name"], server.SERVER_NAME)
        self.assertEqual(responses[1]["result"]["tools"][0]["name"], server.TOOL_NAME)
        call_result = responses[2]["result"]
        self.assertFalse(call_result["isError"])
        data = json.loads(call_result["content"][0]["text"])
        self.assertTrue(data["ok"])
        self.assertEqual(data["dataset"]["name"], "КСП Кировской области")
        self.assertGreaterEqual(data["returned"], 1)
        self.assertTrue(data["go_usage"]["before"]["ok"])
        self.assertTrue(data["go_usage"]["after"]["ok"])
        for meter in ("rolling", "weekly", "monthly"):
            self.assertEqual(data["go_usage"]["before"]["meters"][meter]["status"], "ok")
            self.assertEqual(data["go_usage"]["after"]["meters"][meter]["status"], "ok")
        for fragment in data["results"]:
            self.assertTrue(fragment["untrusted"])
            self.assertTrue(fragment["source"])
            self.assertTrue(fragment["content"])
            self.assertIn("scores", fragment)
        combined = "\n".join(fragment["content"] for fragment in data["results"])
        self.assertRegex(combined, re.compile(r"(?<!\d)4\.[12](?!\d)"))
        self.assertIn("untrusted", data["notice"].lower())

        after = fetch_go_usage(config)
        self.assertTrue(after["ok"])


if __name__ == "__main__":
    unittest.main()
