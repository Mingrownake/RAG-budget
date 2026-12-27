#!/usr/bin/env python3
"""Autonomous tests for the no-prompt OpenCode V2 diagnostic (mocked bridge runner)."""
from __future__ import annotations

import io
import json
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import opencode_v2_diagnose as diag  # noqa: E402

LOCATION = "/srv/opencode-agent"
STYLE = "posix"
MODEL_RESPONSE = {"id": "deepseek-v4.1-flash", "providerID": "opencode-go", "variant": "default"}
DENY = {"action": "*", "resource": "*", "effect": "deny"}
SECRET = "diagnostic-secret-token-value-never-output"


def good_checker(location):
    if location != LOCATION:
        raise ValueError("unexpected location")
    return STYLE, LOCATION


def session_payload(session_id="ses_diag_1"):
    return {
        "ok": True,
        "session_id": session_id,
        "parent_present": False,
        "fork_present": False,
        "model": dict(MODEL_RESPONSE),
        "location": {"directory": LOCATION},
        "permissions": [dict(DENY)],
    }


def base_responses():
    return {
        "service_info": {"ok": True, "version": "2.6.7", "pid": 123},
        "model_list": {
            "ok": True,
            "location": {"directory": LOCATION},
            "model_count": 32,
            "target_present": True,
            "target_type": "chat",
            "target_enabled": True,
            "target_status": "active",
        },
        "create_session": session_payload(),
        "get_session": session_payload(),
        "messages": {"ok": True, "count": 0, "cursor_next_present": False},
        "delete_session": {"ok": True},
        "verify_absent": {"ok": True, "absent": True},
    }


class FakeBridge:
    def __init__(self, responses=None, *, raw=None):
        self.responses = responses or base_responses()
        self.raw = raw or {}
        self.requests = []

    def __call__(self, request):
        req = dict(request)
        self.requests.append(req)
        op = req["operation"]
        if op in self.raw:
            value = self.raw[op]
            if callable(value):
                value = value(req)
            return value
        response = self.responses[op]
        if callable(response):
            response = response(req)
        return 0, json.dumps(response, ensure_ascii=False).encode("utf-8"), b""

    def ops(self):
        return [item["operation"] for item in self.requests]


class SuccessAndContractTests(unittest.TestCase):
    def test_success_flow_no_prompt_no_secret_or_raw_output(self):
        responses = base_responses()
        responses["service_info"]["secret"] = SECRET
        responses["create_session"]["raw_response"] = SECRET
        bridge = FakeBridge(responses)
        summary = diag.diagnose(LOCATION, bridge_runner=bridge, directory_checker=good_checker)
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["stage"], "complete")
        self.assertIsNone(summary["error_tag"])
        self.assertEqual(summary["service"], {"version": "2.6.7", "compatible_v2": True})
        self.assertEqual(summary["location"], LOCATION)
        self.assertTrue(summary["model_catalog"]["location_match"])
        self.assertTrue(summary["model_catalog"]["target_present"])
        self.assertTrue(summary["session"]["created"])
        self.assertTrue(summary["session"]["validated"])
        self.assertTrue(summary["session"]["messages_empty"])
        self.assertEqual(summary["cleanup"]["attempted"], True)
        self.assertTrue(summary["cleanup"]["session_delete_ok"])
        self.assertTrue(summary["cleanup"]["session_absent"])
        self.assertEqual(bridge.ops(), [
            "service_info", "model_list", "create_session", "get_session",
            "messages", "delete_session", "verify_absent",
        ])
        self.assertNotIn("prompt", bridge.ops())
        rendered = json.dumps(summary, ensure_ascii=False)
        self.assertNotIn(SECRET, rendered)
        self.assertNotIn("ses_diag_1", rendered)
        for request in bridge.requests:
            text = json.dumps(request, ensure_ascii=False).lower()
            self.assertNotIn("authorization", text)
            self.assertNotIn("token", text)
            self.assertNotIn("header", text)
            self.assertNotIn("prompt", text)

    def test_cli_prints_only_safe_summary(self):
        bridge = FakeBridge()
        out = io.StringIO()
        with redirect_stdout(out):
            rc = diag.main(
                ["--location", LOCATION],
                bridge_runner=bridge,
                directory_checker=good_checker,
            )
        self.assertEqual(rc, 0)
        payload = json.loads(out.getvalue())
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["stage"], "complete")
        self.assertNotIn(SECRET, out.getvalue())


class FailureAndCleanupTests(unittest.TestCase):
    def test_invalid_or_nonempty_location_blocks_before_bridge(self):
        def bad_checker(_location):
            raise ValueError("must be empty")

        bridge = FakeBridge()
        summary = diag.diagnose(LOCATION, bridge_runner=bridge, directory_checker=bad_checker)
        self.assertFalse(summary["ok"])
        self.assertEqual(summary["stage"], "location")
        self.assertEqual(summary["error_tag"], "LocationInvalid")
        self.assertEqual(bridge.requests, [])
        self.assertFalse(summary["cleanup"]["attempted"])

    def test_service_unavailable_and_unsupported_version_block_before_model(self):
        cases = [
            ("unavailable", {"ok": False, "error": {"tag": "ServiceUnavailableError"}}, "bridge", "ServiceUnavailableError"),
            ("bad_version", {"ok": True, "version": "1.19.6"}, "service", "UnsupportedServiceVersion"),
            ("missing_version", {"ok": True, "version": None}, "service", "UnsupportedServiceVersion"),
        ]
        for name, service_response, stage, tag in cases:
            with self.subTest(name=name):
                responses = base_responses()
                responses["service_info"] = service_response
                bridge = FakeBridge(responses)
                summary = diag.diagnose(LOCATION, bridge_runner=bridge, directory_checker=good_checker)
                self.assertFalse(summary["ok"])
                self.assertEqual(summary["stage"], stage)
                self.assertEqual(summary["error_tag"], tag)
                self.assertEqual(bridge.ops(), ["service_info"])
                self.assertFalse(summary["session"]["created"])
                self.assertFalse(summary["cleanup"]["attempted"])

    def test_model_unavailable_or_location_mismatch_blocks_before_create(self):
        mutations = [
            ({"target_present": False}, "ModelUnavailable"),
            ({"target_enabled": False}, "ModelUnavailable"),
            ({"location": {"directory": "/srv/other-agent"}}, "LocationMismatch"),
        ]
        for mutation, tag in mutations:
            with self.subTest(mutation=mutation):
                responses = base_responses()
                responses["model_list"].update(mutation)
                bridge = FakeBridge(responses)
                summary = diag.diagnose(LOCATION, bridge_runner=bridge, directory_checker=good_checker)
                self.assertFalse(summary["ok"])
                self.assertEqual(summary["stage"], "model")
                self.assertEqual(summary["error_tag"], tag)
                self.assertEqual(bridge.ops(), ["service_info", "model_list"])
                self.assertFalse(summary["cleanup"]["attempted"])

    def test_create_failure_or_invalid_session_id_does_not_delete(self):
        for name, create_response, tag in [
            ("create_error", {"ok": False, "error": {"tag": "UnsupportedModelError"}}, "UnsupportedModelError"),
            ("invalid_id", {**session_payload(), "session_id": "not-a-session"}, "InvalidSessionID"),
            ("null_id", {**session_payload(), "session_id": None}, "InvalidSessionID"),
            ("slash_id", {**session_payload(), "session_id": "ses_x/parent"}, "InvalidSessionID"),
        ]:
            with self.subTest(name=name):
                responses = base_responses()
                responses["create_session"] = create_response
                bridge = FakeBridge(responses)
                summary = diag.diagnose(LOCATION, bridge_runner=bridge, directory_checker=good_checker)
                self.assertFalse(summary["ok"])
                self.assertEqual(summary["stage"], "bridge" if name == "create_error" else "create")
                self.assertEqual(summary["error_tag"], tag)
                self.assertEqual(bridge.ops(), ["service_info", "model_list", "create_session"])
                self.assertFalse(summary["cleanup"]["attempted"])

    def test_create_validation_failures_delete_without_prompt_or_messages(self):
        changes = [
            ("parent", {"parent_present": True}, "UnexpectedParent"),
            ("fork", {"fork_present": True}, "UnexpectedFork"),
            ("missing_model", {"model": None}, "ModelMismatch"),
            ("wrong_model", {"model": {"id": "gpt-6.3-astra", "providerID": "openai"}}, "ModelMismatch"),
            ("variant", {"model": {**MODEL_RESPONSE, "variant": "low"}}, "ModelMismatch"),
            ("location", {"location": {"directory": "/srv/other-agent"}}, "LocationMismatch"),
            ("permissions_null", {"permissions": None}, "PermissionsMismatch"),
            ("permissions_missing", {"permissions": []}, "PermissionsMismatch"),
            ("permissions_extra", {"permissions": [
                {"action": "*", "resource": "*", "effect": "allow"}, dict(DENY),
            ]}, "PermissionsMismatch"),
            ("permissions_wrong", {"permissions": [
                {"action": "read", "resource": "*", "effect": "deny"},
            ]}, "PermissionsMismatch"),
        ]
        for name, mutation, tag in changes:
            with self.subTest(name=name):
                responses = base_responses()
                responses["create_session"] = {**session_payload(), **mutation}
                bridge = FakeBridge(responses)
                summary = diag.diagnose(LOCATION, bridge_runner=bridge, directory_checker=good_checker)
                self.assertFalse(summary["ok"])
                self.assertEqual(summary["stage"], "create_validation")
                self.assertEqual(summary["error_tag"], tag)
                self.assertTrue(summary["session"]["created"])
                self.assertEqual(bridge.ops(), [
                    "service_info", "model_list", "create_session",
                    "delete_session", "verify_absent",
                ])
                self.assertNotIn("get_session", bridge.ops())
                self.assertNotIn("messages", bridge.ops())
                self.assertTrue(summary["cleanup"]["session_delete_ok"])
                self.assertTrue(summary["cleanup"]["session_absent"])
                self.assertEqual(bridge.requests[3], {
                    "operation": "delete_session", "session_id": "ses_diag_1",
                })

    def test_inspect_or_messages_failure_still_deletes_own_session(self):
        cases = [
            ("inspect_model", "get_session",
             {**session_payload(), "model": {"id": "gpt-6.3-astra", "providerID": "openai"}},
             "inspect", "ModelMismatch", False),
            ("inspect_permissions", "get_session",
             {**session_payload(), "permissions": [dict(DENY), dict(DENY)]},
             "inspect", "PermissionsMismatch", False),
            ("inspect_id", "get_session", session_payload("ses_diag_other"),
             "inspect", "SessionIDMismatch", False),
            ("messages_nonempty", "messages", {"ok": True, "count": 1, "cursor_next_present": False},
             "messages", "MessagesNotEmpty", True),
            ("messages_cursor", "messages", {"ok": True, "count": 0, "cursor_next_present": True},
             "messages", "MessagesNotEmpty", True),
            ("messages_bad_count", "messages", {"ok": True, "count": None, "cursor_next_present": False},
             "messages", "MessagesNotEmpty", True),
        ]
        for name, response_op, response, stage, tag, messages_called in cases:
            with self.subTest(name=name):
                responses = base_responses()
                responses[response_op] = response
                bridge = FakeBridge(responses)
                summary = diag.diagnose(LOCATION, bridge_runner=bridge, directory_checker=good_checker)
                self.assertFalse(summary["ok"])
                self.assertEqual(summary["stage"], stage)
                self.assertEqual(summary["error_tag"], tag)
                expected = ["service_info", "model_list", "create_session", "get_session"]
                if messages_called:
                    expected.append("messages")
                expected.extend(["delete_session", "verify_absent"])
                self.assertEqual(bridge.ops(), expected)
                self.assertTrue(summary["cleanup"]["attempted"])
                self.assertTrue(summary["cleanup"]["session_delete_ok"])
                self.assertTrue(summary["cleanup"]["session_absent"])

    def test_cleanup_failure_is_reported_and_main_failure_preserved(self):
        responses = base_responses()
        responses["delete_session"] = {"ok": False, "error": {"tag": "ServiceUnavailableError"}}
        bridge = FakeBridge(responses)
        summary = diag.diagnose(LOCATION, bridge_runner=bridge, directory_checker=good_checker)
        self.assertFalse(summary["ok"])
        self.assertEqual(summary["stage"], "cleanup")
        self.assertEqual(summary["error_tag"], "CleanupFailed")
        self.assertFalse(summary["cleanup"]["session_delete_ok"])
        self.assertTrue(summary["cleanup"]["session_absent"])
        self.assertEqual(summary["cleanup"]["error_tag"], "ServiceUnavailableError")
        self.assertEqual(bridge.ops()[-2:], ["delete_session", "verify_absent"])

        responses = base_responses()
        responses["verify_absent"] = {"ok": True, "absent": False}
        bridge = FakeBridge(responses)
        summary = diag.diagnose(LOCATION, bridge_runner=bridge, directory_checker=good_checker)
        self.assertFalse(summary["ok"])
        self.assertEqual(summary["stage"], "cleanup")
        self.assertTrue(summary["cleanup"]["session_delete_ok"])
        self.assertFalse(summary["cleanup"]["session_absent"])
        self.assertEqual(summary["cleanup"]["error_tag"], "SessionStillPresent")

        responses = base_responses()
        responses["get_session"] = {**session_payload(), "parent_present": True}
        responses["verify_absent"] = {"ok": False, "error": {"tag": "ServiceUnavailableError"}}
        bridge = FakeBridge(responses)
        summary = diag.diagnose(LOCATION, bridge_runner=bridge, directory_checker=good_checker)
        self.assertFalse(summary["ok"])
        self.assertEqual(summary["stage"], "inspect")
        self.assertEqual(summary["error_tag"], "UnexpectedParent")
        self.assertFalse(summary["cleanup"]["session_absent"])
        self.assertEqual(summary["cleanup"]["error_tag"], "ServiceUnavailableError")

    def test_bridge_failures_and_secret_values_are_not_leaked(self):
        cases = [
            ("timeout", lambda _r: (_ for _ in ()).throw(subprocess.TimeoutExpired("node", 1)),
             "BridgeTimeout"),
            ("missing_node", lambda _r: (_ for _ in ()).throw(FileNotFoundError(SECRET)),
             "BridgeUnavailable"),
            ("nonzero", lambda _r: (1, b"", ("stderr " + SECRET).encode()),
             "BridgeExitError"),
            ("invalid_json", lambda _r: (0, ("not json " + SECRET).encode(), b""),
             "BridgeInvalidJson"),
            ("too_large", lambda _r: (0, b"x" * (diag.MAX_BRIDGE_OUTPUT_BYTES + 1), b""),
             "BridgeResponseTooLarge"),
            ("non_object", lambda _r: (0, b"[]", b""), "BridgeInvalidResponse"),
            ("bad_error_tag", lambda _r: (0, json.dumps({
                "ok": False, "error": {"tag": SECRET + "\nmsg", "message": SECRET},
            }).encode(), b""), "UnknownError"),
        ]
        for name, raw_runner, tag in cases:
            with self.subTest(name=name):
                bridge = FakeBridge(raw={"service_info": raw_runner})
                summary = diag.diagnose(LOCATION, bridge_runner=bridge, directory_checker=good_checker)
                self.assertFalse(summary["ok"])
                self.assertEqual(summary["stage"], "bridge")
                self.assertEqual(summary["error_tag"], tag)
                rendered = json.dumps(summary, ensure_ascii=False)
                self.assertNotIn(SECRET, rendered)
                self.assertNotIn("not json", rendered)

        responses = base_responses()
        responses["service_info"] = {"ok": True, "version": SECRET}
        bridge = FakeBridge(responses)
        summary = diag.diagnose(LOCATION, bridge_runner=bridge, directory_checker=good_checker)
        self.assertFalse(summary["ok"])
        self.assertEqual(summary["stage"], "service")
        self.assertEqual(summary["error_tag"], "UnsupportedServiceVersion")
        self.assertNotIn(SECRET, json.dumps(summary, ensure_ascii=False))

    def test_default_runner_uses_node_bridge_without_shell_or_auth_data(self):
        completed = subprocess.CompletedProcess(
            args=["node"], returncode=0, stdout=b'{"ok":true}', stderr=b""
        )
        with mock.patch.object(diag.shutil, "which", return_value=r"C:\node\node.exe") as which:
            with mock.patch.object(diag.subprocess, "run", return_value=completed) as run:
                rc, stdout, stderr = diag._default_bridge_runner({"operation": "service_info"})
        self.assertEqual((rc, stdout, stderr), (0, b'{"ok":true}', b""))
        which.assert_called_once_with("node")
        args, kwargs = run.call_args
        self.assertEqual(args[0], [r"C:\node\node.exe", str(diag.BRIDGE_SCRIPT)])
        self.assertTrue(kwargs["capture_output"])
        self.assertEqual(kwargs["timeout"], diag.BRIDGE_TIMEOUT_SECONDS)
        self.assertEqual(kwargs["cwd"], str(diag.BRIDGE_DIR))
        self.assertNotIn("shell", kwargs)
        sent = json.loads(kwargs["input"].decode("utf-8"))
        self.assertEqual(sent, {"operation": "service_info"})
        self.assertNotIn("authorization", kwargs["input"].decode("utf-8").lower())
        with mock.patch.object(diag.shutil, "which", return_value=None):
            with self.assertRaises(FileNotFoundError):
                diag._default_bridge_runner({"operation": "service_info"})

    def test_bridge_js_exposes_no_prompt_or_generation_operation(self):
        source = (ROOT / "scripts" / "opencode_client_bridge" / "bridge.mjs").read_text(encoding="utf-8")
        for forbidden in ("client.session.prompt", "experimental.generate", "client.generate",
                          "console.log", "console.error", "authorization:"):
            self.assertNotIn(forbidden, source)
        self.assertIn("Service.discover()", source)
        self.assertIn("Service.headers(endpoint)", source)


if __name__ == "__main__":
    unittest.main()
