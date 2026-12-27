#!/usr/bin/env python3
"""Safe no-prompt OpenCode V2 diagnostic via the official @opencode/client.

The Python process never receives auth headers, credentials or raw API
responses. A local Node bridge imports the pinned official @opencode/client,
uses Service.discover() (never starts a service) and Service.headers() inside
Node, and returns only selected non-secret fields. This command is standalone
and is not wired into the web UI or answer_engine.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for extra_path in (ROOT / "scripts", ROOT / "mcp"):
    if str(extra_path) not in sys.path:
        sys.path.insert(0, str(extra_path))

from opencode_v2_provider import (  # noqa: E402
    DENY_ALL_RULE,
    _location_matches,
    _model_matches,
    _validate_location_directory,
)

BRIDGE_DIR = ROOT / "scripts" / "opencode_client_bridge"
BRIDGE_SCRIPT = BRIDGE_DIR / "bridge.mjs"
DEFAULT_LOCATION = r"D:\RAG-Agent" if os.name == "nt" else "/srv/opencode-agent"
BRIDGE_TIMEOUT_SECONDS = 20
MAX_BRIDGE_OUTPUT_BYTES = 64 * 1024
SAFE_TAG_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,63}$")
SAFE_LABEL_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
SESSION_ID_RE = re.compile(r"^ses[!-~]{1,252}$")
BridgeRunner = Callable[[Mapping[str, Any]], tuple[int, Any, Any]]
DirectoryChecker = Callable[[str], tuple[str, str]]


class DiagnosticError(Exception):
    def __init__(self, stage: str, tag: str):
        super().__init__(tag)
        self.stage = stage
        self.tag = tag


def _safe_tag(value: Any) -> str:
    if isinstance(value, str) and SAFE_TAG_RE.fullmatch(value):
        return value
    return "UnknownError"


def _default_bridge_runner(request: Mapping[str, Any]) -> tuple[int, bytes, bytes]:
    node = shutil.which("node")
    if not node:
        raise FileNotFoundError("node_unavailable")
    if not BRIDGE_SCRIPT.is_file():
        raise FileNotFoundError("bridge_missing")
    payload = json.dumps(dict(request), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    completed = subprocess.run(
        [node, str(BRIDGE_SCRIPT)],
        input=payload,
        capture_output=True,
        timeout=BRIDGE_TIMEOUT_SECONDS,
        cwd=str(BRIDGE_DIR),
    )
    return completed.returncode, completed.stdout, completed.stderr


def _check_empty_directory(location: str) -> tuple[str, str]:
    style, normalized = _validate_location_directory(location)
    local_style = "windows" if os.name == "nt" else "posix"
    if style != local_style:
        raise ValueError("location_directory must match the local platform")
    path = Path(normalized)
    if path.is_symlink() or not path.is_dir():
        raise ValueError("location_directory must be an existing non-symlink directory")
    try:
        with os.scandir(path) as entries:
            if next(entries, None) is not None:
                raise ValueError("location_directory must be empty")
    except OSError:
        raise ValueError("location_directory is not accessible") from None
    return style, normalized


def _bridge_call(
    request: Mapping[str, Any],
    runner: BridgeRunner,
) -> dict[str, Any]:
    try:
        result = runner(request)
    except subprocess.TimeoutExpired:
        raise DiagnosticError("bridge", "BridgeTimeout") from None
    except (FileNotFoundError, OSError):
        raise DiagnosticError("bridge", "BridgeUnavailable") from None
    except Exception:  # noqa: BLE001 - never leak bridge details or secrets
        raise DiagnosticError("bridge", "BridgeFailed") from None
    if not isinstance(result, tuple) or len(result) != 3:
        raise DiagnosticError("bridge", "BridgeInvalidResponse")
    returncode, stdout, _stderr = result
    if isinstance(returncode, bool) or not isinstance(returncode, int) or returncode != 0:
        raise DiagnosticError("bridge", "BridgeExitError")
    if isinstance(stdout, bytes):
        raw = stdout
    elif isinstance(stdout, str):
        raw = stdout.encode("utf-8")
    else:
        raise DiagnosticError("bridge", "BridgeInvalidResponse")
    if len(raw) > MAX_BRIDGE_OUTPUT_BYTES:
        raise DiagnosticError("bridge", "BridgeResponseTooLarge")
    try:
        response = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise DiagnosticError("bridge", "BridgeInvalidJson") from None
    if not isinstance(response, dict) or not isinstance(response.get("ok"), bool):
        raise DiagnosticError("bridge", "BridgeInvalidResponse")
    if response["ok"] is not True:
        error = response.get("error")
        tag = _safe_tag(error.get("tag")) if isinstance(error, Mapping) else "UnknownError"
        raise DiagnosticError("bridge", tag)
    return response


def _valid_session_id(value: Any) -> bool:
    return (
        isinstance(value, str)
        and SESSION_ID_RE.fullmatch(value) is not None
        and not any(ch in "/\\?#" for ch in value)
        and value.startswith("ses")
    )


def _validate_session_fields(
    response: Mapping[str, Any],
    *,
    location: str,
    style: str,
    expected_session_id: str | None = None,
) -> None:
    if expected_session_id is not None and response.get("session_id") != expected_session_id:
        raise DiagnosticError("inspect", "SessionIDMismatch")
    if response.get("parent_present") is not False:
        raise DiagnosticError("validate", "UnexpectedParent")
    if response.get("fork_present") is not False:
        raise DiagnosticError("validate", "UnexpectedFork")
    if not _model_matches(response.get("model")):
        raise DiagnosticError("validate", "ModelMismatch")
    actual_location = response.get("location")
    directory = actual_location.get("directory") if isinstance(actual_location, Mapping) else None
    if not _location_matches(directory, location, style):
        raise DiagnosticError("validate", "LocationMismatch")
    permissions = response.get("permissions")
    if (
        not isinstance(permissions, list)
        or len(permissions) != 1
        or not isinstance(permissions[0], Mapping)
        or dict(permissions[0]) != DENY_ALL_RULE
    ):
        raise DiagnosticError("validate", "PermissionsMismatch")


def diagnose(
    location: str | None = None,
    *,
    bridge_runner: BridgeRunner | None = None,
    directory_checker: DirectoryChecker | None = None,
) -> dict[str, Any]:
    runner = bridge_runner or _default_bridge_runner
    checker = directory_checker or _check_empty_directory
    requested_location = DEFAULT_LOCATION if location is None else location
    summary: dict[str, Any] = {
        "ok": False,
        "stage": "init",
        "error_tag": None,
        "service": {"version": None, "compatible_v2": False},
        "location": None,
        "model_catalog": {
            "location_match": False,
            "target_present": False,
            "target_enabled": False,
            "target_type": None,
            "target_status": None,
            "model_count": None,
        },
        "session": {
            "created": False,
            "validated": False,
            "messages_empty": False,
            "model_match": False,
            "location_match": False,
            "permissions_deny_all_only": False,
            "parent_absent": False,
            "fork_absent": False,
        },
        "cleanup": {
            "attempted": False,
            "session_delete_ok": False,
            "session_absent": False,
            "error_tag": None,
        },
    }
    session_id: str | None = None
    try:
        try:
            style, normalized_location = checker(requested_location)
        except ValueError:
            raise DiagnosticError("location", "LocationInvalid") from None
        summary["location"] = normalized_location

        service = _bridge_call({"operation": "service_info"}, runner)
        version = service.get("version")
        compatible = isinstance(version, str) and re.fullmatch(r"2\.\d+\.\d+", version) is not None
        summary["service"] = {
            "version": version if compatible else None,
            "compatible_v2": compatible,
        }
        if not compatible:
            raise DiagnosticError("service", "UnsupportedServiceVersion")

        catalog = _bridge_call(
            {"operation": "model_list", "location": normalized_location}, runner
        )
        catalog_location = catalog.get("location")
        catalog_directory = (
            catalog_location.get("directory") if isinstance(catalog_location, Mapping) else None
        )
        location_match = _location_matches(catalog_directory, normalized_location, style)
        target_present = catalog.get("target_present") is True
        target_enabled = catalog.get("target_enabled") is True
        target_type = catalog.get("target_type")
        target_status = catalog.get("target_status")
        model_count = catalog.get("model_count")
        summary["model_catalog"] = {
            "location_match": location_match,
            "target_present": target_present,
            "target_enabled": target_enabled,
            "target_type": target_type if isinstance(target_type, str) and SAFE_LABEL_RE.fullmatch(target_type) else None,
            "target_status": target_status if isinstance(target_status, str) and SAFE_LABEL_RE.fullmatch(target_status) else None,
            "model_count": model_count if isinstance(model_count, int) and not isinstance(model_count, bool) else None,
        }
        if not location_match:
            raise DiagnosticError("model", "LocationMismatch")
        if not target_present or not target_enabled:
            raise DiagnosticError("model", "ModelUnavailable")

        created = _bridge_call(
            {"operation": "create_session", "location": normalized_location}, runner
        )
        candidate_id = created.get("session_id")
        if not _valid_session_id(candidate_id):
            raise DiagnosticError("create", "InvalidSessionID")
        session_id = candidate_id
        summary["session"]["created"] = True
        try:
            _validate_session_fields(
                created, location=normalized_location, style=style
            )
        except DiagnosticError as exc:
            raise DiagnosticError("create_validation", exc.tag) from None
        summary["session"].update({
            "model_match": True,
            "location_match": True,
            "permissions_deny_all_only": True,
            "parent_absent": True,
            "fork_absent": True,
        })

        inspected = _bridge_call(
            {"operation": "get_session", "session_id": session_id}, runner
        )
        try:
            _validate_session_fields(
                inspected,
                location=normalized_location,
                style=style,
                expected_session_id=session_id,
            )
        except DiagnosticError as exc:
            raise DiagnosticError("inspect", exc.tag) from None

        messages = _bridge_call(
            {"operation": "messages", "session_id": session_id}, runner
        )
        count = messages.get("count")
        if (
            isinstance(count, bool)
            or not isinstance(count, int)
            or count != 0
            or messages.get("cursor_next_present") is not False
        ):
            raise DiagnosticError("messages", "MessagesNotEmpty")
        summary["session"]["validated"] = True
        summary["session"]["messages_empty"] = True
        summary["stage"] = "complete"
        summary["ok"] = True
    except DiagnosticError as exc:
        summary["stage"] = exc.stage
        summary["error_tag"] = exc.tag
    except Exception:  # noqa: BLE001 - never leak traceback or internals
        summary["stage"] = "internal"
        summary["error_tag"] = "InternalError"
    finally:
        if session_id is not None:
            summary["cleanup"]["attempted"] = True
            delete_ok = False
            verify_ok = False
            cleanup_tag: str | None = None
            try:
                _bridge_call({"operation": "delete_session", "session_id": session_id}, runner)
                delete_ok = True
            except DiagnosticError as exc:
                cleanup_tag = exc.tag
            try:
                verified = _bridge_call({"operation": "verify_absent", "session_id": session_id}, runner)
                verify_ok = verified.get("absent") is True
                if not verify_ok and cleanup_tag is None:
                    cleanup_tag = "SessionStillPresent"
            except DiagnosticError as exc:
                if cleanup_tag is None:
                    cleanup_tag = exc.tag
            summary["cleanup"]["session_delete_ok"] = delete_ok
            summary["cleanup"]["session_absent"] = verify_ok
            summary["cleanup"]["error_tag"] = cleanup_tag
            if not (delete_ok and verify_ok):
                summary["ok"] = False
                if summary["stage"] == "complete":
                    summary["stage"] = "cleanup"
                    summary["error_tag"] = "CleanupFailed"
    return summary


def main(
    argv: list[str] | None = None,
    *,
    bridge_runner: BridgeRunner | None = None,
    directory_checker: DirectoryChecker | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--location",
        default=DEFAULT_LOCATION,
        help=f"existing empty dedicated absolute directory (default: {DEFAULT_LOCATION})",
    )
    args = parser.parse_args(argv)
    summary = diagnose(
        args.location,
        bridge_runner=bridge_runner,
        directory_checker=directory_checker,
    )
    print(json.dumps(summary, ensure_ascii=False, separators=(",", ":")))
    return 0 if summary.get("ok") is True else 1


if __name__ == "__main__":
    raise SystemExit(main())
