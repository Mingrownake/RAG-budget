#!/usr/bin/env python3
"""Local-only web UI for KSP: search, Jev-selected excerpts and pluggable generation.

Stdlib-only. Serves fixed static files and POST JSON endpoints on
127.0.0.1:8765, reusing search_ksp() and answer_engine helpers.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import sys
import time
from collections.abc import Callable, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
for extra_path in (ROOT / "mcp", ROOT / "scripts"):
    if str(extra_path) not in sys.path:
        sys.path.insert(0, str(extra_path))

from answer_engine import (  # noqa: E402
    GenerationError,
    GenerationFormatError,
    GenerationProviderError,
    GenerationUnavailableError,
    JevApiError,
    chat_answer,
    get_capabilities,
    select_excerpts,
)
from ragflow_common import ApiError, BlockerError, redact_text  # noqa: E402
from ragflow_search_server import ValidationError, search_ksp  # noqa: E402

HOST = "127.0.0.1"
PORT = 8765
STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_BODY_BYTES = 8 * 1024
POST_ENDPOINTS = {"/api/search", "/api/excerpts", "/api/chat"}
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
}
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
}


def _host_header(host: str, port: int) -> str:
    host_part = f"[{host}]" if ":" in host else host
    return host_part if port == 80 else f"{host_part}:{port}"


class KspUiServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        request_handler: type[BaseHTTPRequestHandler],
        *,
        static_dir: Path = STATIC_DIR,
        search_func: Callable[[Any], Mapping[str, Any]] = search_ksp,
        excerpts_func: Callable[[Any], Mapping[str, Any]] = select_excerpts,
        chat_func: Callable[[Any], Mapping[str, Any]] = chat_answer,
        capabilities_func: Callable[[], Mapping[str, Any]] = get_capabilities,
    ):
        super().__init__(server_address, request_handler)
        self.static_dir = Path(static_dir)
        self.search_func = search_func
        self.excerpts_func = excerpts_func
        self.chat_func = chat_func
        self.capabilities_func = capabilities_func
        host, port = self.server_address[:2]
        names = {host}
        if host in {"127.0.0.1", "::1"}:
            names.add("localhost")
        hosts = {_host_header(name, port) for name in names}
        self.allowed_hosts = frozenset(item.lower() for item in hosts)
        self.allowed_origins = frozenset(f"http://{item.lower()}" for item in hosts)


class KspUiHandler(BaseHTTPRequestHandler):
    server_version = "KSP-Search-UI"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        return

    def log_error(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_json(
        self,
        status: int,
        payload: Mapping[str, Any],
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8", extra_headers)

    def _error_json(
        self,
        status: int,
        kind: str,
        message: str,
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        self.close_connection = True
        self._send_json(
            status,
            {"ok": False, "kind": kind, "error": redact_text(message, ())},
            extra_headers,
        )

    def _check_host(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in self.server.allowed_hosts:
            self._error_json(403, "forbidden", "invalid Host header")
            return False
        return True

    def do_GET(self) -> None:
        if not self._check_host():
            return
        path = urlsplit(self.path).path
        if path in POST_ENDPOINTS:
            self._error_json(405, "method", "method not allowed", {"Allow": "POST"})
            return
        if path == "/api/capabilities":
            try:
                payload = self.server.capabilities_func()
                if not isinstance(payload, Mapping):
                    raise RuntimeError("capabilities did not return an object")
            except Exception:  # noqa: BLE001 - never leak internals
                self._error_json(500, "internal", "internal server error")
                return
            self._send_json(200, payload)
            return
        spec = STATIC_FILES.get(path)
        if spec is None:
            self._error_json(404, "not_found", "not found")
            return
        filename, content_type = spec
        try:
            body = (self.server.static_dir / filename).read_bytes()
        except OSError:
            self._error_json(500, "internal", "static file unavailable")
            return
        self._send_bytes(200, body, content_type)

    def do_POST(self) -> None:
        if not self._check_host():
            return
        path = urlsplit(self.path).path
        if path not in POST_ENDPOINTS:
            self._error_json(404, "not_found", "not found")
            return
        origin = (self.headers.get("Origin") or "").strip().lower()
        if origin not in self.server.allowed_origins:
            self._error_json(403, "forbidden", "invalid or missing Origin header")
            return
        if self.headers.get("Transfer-Encoding"):
            self._error_json(400, "bad_request", "chunked request bodies are not supported")
            return
        content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            self._error_json(415, "unsupported_media_type", "Content-Type must be application/json")
            return
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            self._error_json(411, "length_required", "Content-Length is required")
            return
        try:
            length = int(raw_length)
        except ValueError:
            self._error_json(400, "bad_request", "invalid Content-Length")
            return
        if length < 0:
            self._error_json(400, "bad_request", "invalid Content-Length")
            return
        if length > MAX_BODY_BYTES:
            self._error_json(413, "payload_too_large", f"request body exceeds {MAX_BODY_BYTES} bytes")
            return
        raw = self.rfile.read(length)
        if len(raw) != length:
            self._error_json(400, "bad_request", "incomplete request body")
            return
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._error_json(400, "validation", "invalid JSON body")
            return
        if not isinstance(payload, dict):
            self._error_json(400, "validation", "request body must be a JSON object")
            return
        if path == "/api/search":
            handler = self.server.search_func
        elif path == "/api/excerpts":
            handler = self.server.excerpts_func
        else:
            handler = self.server.chat_func
        started = time.perf_counter()
        try:
            result = handler(payload)
            if not isinstance(result, Mapping):
                raise RuntimeError("handler returned a non-object")
        except ValidationError as exc:
            self._error_json(400, "validation", str(exc))
            return
        except JevApiError as exc:
            self._error_json(502, "jev_api", str(exc))
            return
        except GenerationUnavailableError as exc:
            self._error_json(503, "generation_unavailable", str(exc))
            return
        except GenerationFormatError as exc:
            self._error_json(502, "generation_format", str(exc))
            return
        except GenerationProviderError as exc:
            self._error_json(502, "generation_provider", str(exc))
            return
        except GenerationError as exc:
            self._error_json(502, "generation_error", str(exc))
            return
        except ApiError as exc:
            self._error_json(502, "api", str(exc))
            return
        except BlockerError as exc:
            self._error_json(503, "blocked", str(exc))
            return
        except Exception:  # noqa: BLE001 - never leak internal details or secrets
            self._error_json(500, "internal", "internal server error")
            return
        response = dict(result)
        response["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
        self._send_json(200, response)

    def _method_not_allowed(self) -> None:
        if not self._check_host():
            return
        self._error_json(405, "method", "method not allowed", {"Allow": "GET, POST"})

    do_OPTIONS = _method_not_allowed
    do_PUT = _method_not_allowed
    do_PATCH = _method_not_allowed
    do_DELETE = _method_not_allowed


def make_server(
    host: str = HOST,
    port: int = PORT,
    *,
    static_dir: Path = STATIC_DIR,
    search_func: Callable[[Any], Mapping[str, Any]] = search_ksp,
    excerpts_func: Callable[[Any], Mapping[str, Any]] = select_excerpts,
    chat_func: Callable[[Any], Mapping[str, Any]] = chat_answer,
    capabilities_func: Callable[[], Mapping[str, Any]] = get_capabilities,
) -> KspUiServer:
    try:
        address = ipaddress.ip_address(host)
    except ValueError as exc:
        raise ValueError("host must be a loopback IP address") from exc
    if not address.is_loopback:
        raise ValueError("host must be a loopback IP address")
    if not 0 <= port <= 65535:
        raise ValueError("port must be in 0..65535")
    return KspUiServer(
        (host, port), KspUiHandler, static_dir=static_dir,
        search_func=search_func, excerpts_func=excerpts_func, chat_func=chat_func,
        capabilities_func=capabilities_func,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=HOST, help="loopback IP to bind (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=PORT, help="port to bind (default: 8765)")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("--port must be in 1..65535")
    try:
        server = make_server(args.host, args.port)
    except (ValueError, OSError) as exc:
        print(f"KSP search UI error: {exc}", file=sys.stderr)
        return 1
    host_part = f"[{args.host}]" if ":" in args.host else args.host
    print(f"KSP search UI: http://{host_part}:{server.server_address[1]}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
