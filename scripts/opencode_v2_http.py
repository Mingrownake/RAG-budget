#!/usr/bin/env python3
"""Stdlib-only loopback HTTP transport for the OpenCode V2 adapter.

Programmatic injection only: this module is not imported by answer_engine or
by the adapter defaults, reads no environment variables or keys, has no CLI
switch and never activates generation. Tests inject it against a temporary
local HTTP server; no real OpenCode or OpenCode Go endpoint is contacted.

Safety contract:
  * fixed origin http://127.0.0.1:<port> or http://[::1]:<port>, explicit port;
  * no redirects followed, no proxy/env proxy use, one fresh connection;
  * method/route/query/body allowlist matching exactly the adapter's calls;
  * header validation, no logging, header values never included in errors;
  * per-request deadline and capped response size; 204 returned as empty body;
  * safe fixed error messages; timeouts stay TimeoutError for the adapter.
"""
from __future__ import annotations

import http.client
import math
import re
import time
import urllib.parse
from collections.abc import Callable, Mapping
from typing import Any

MAX_REQUEST_BYTES = 256 * 1024
MAX_RESPONSE_BYTES = 1024 * 1024
READ_CHUNK_BYTES = 64 * 1024
MAX_HEADERS = 32
MAX_HEADER_NAME = 128
MAX_HEADER_VALUE = 4096

HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
BAD_PERCENT_RE = re.compile(r"%(?:2f|5c)", re.IGNORECASE)
FORBIDDEN_HEADERS = frozenset({
    "host", "content-length", "connection", "transfer-encoding", "upgrade",
    "proxy-connection", "proxy-authorization", "proxy-authenticate",
    "te", "trailer", "keep-alive", "expect",
})

_SID = r"[A-Za-z0-9_.~%:@!$&'()*+,;=-]{4,256}"
_ROUTES: tuple[tuple[str, re.Pattern[str], str, bool], ...] = (
    ("POST", re.compile(r"^/api/experimental/location/scratch$"), "", False),
    ("POST", re.compile(r"^/api/session$"), "", True),
    ("POST", re.compile(rf"^/api/session/(?P<sid>{_SID})/prompt$"), "", True),
    ("POST", re.compile(rf"^/api/experimental/session/(?P<sid>{_SID})/wait$"), "", False),
    ("GET", re.compile(rf"^/api/session/(?P<sid>{_SID})/message$"), "order=asc", False),
    ("POST", re.compile(rf"^/api/session/(?P<sid>{_SID})/interrupt$"), "", False),
    ("DELETE", re.compile(rf"^/api/session/(?P<sid>{_SID})$"), "", False),
)


class LoopbackTransportError(RuntimeError):
    """Safe transport failure; messages never contain headers or bodies."""


def _parse_origin(base_url: Any) -> tuple[str, int, str, str]:
    message = "origin must be http://127.0.0.1:<port> or http://[::1]:<port>"
    if not isinstance(base_url, str) or not base_url:
        raise ValueError(message)
    parts = urllib.parse.urlsplit(base_url)
    try:
        port = parts.port
    except ValueError:
        raise ValueError(message) from None
    if parts.scheme != "http" or port is None or not 1 <= port <= 65535:
        raise ValueError(message)
    host = parts.hostname
    if host not in {"127.0.0.1", "::1"}:
        raise ValueError(message)
    literal = "[::1]" if host == "::1" else "127.0.0.1"
    netloc = f"{literal}:{port}"
    if (
        parts.username is not None
        or parts.password is not None
        or parts.path
        or parts.query
        or parts.fragment
        or parts.netloc != netloc
        or base_url != f"http://{netloc}"
    ):
        raise ValueError(message)
    return host, port, netloc, f"http://{netloc}"


def _valid_header_value(value: str) -> bool:
    return len(value) <= MAX_HEADER_VALUE and all(
        ord(ch) == 9 or 32 <= ord(ch) <= 126 for ch in value
    )


class LoopbackHttpTransport:
    """Injected Transport for OpenCodeV2GenerationProvider with a fixed origin."""

    def __init__(
        self,
        base_url: str,
        *,
        clock: Callable[[], float] = time.monotonic,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
    ):
        if not callable(clock):
            raise TypeError("clock must be callable")
        if (
            isinstance(max_response_bytes, bool)
            or not isinstance(max_response_bytes, int)
            or max_response_bytes <= 0
        ):
            raise ValueError("max_response_bytes must be a positive integer")
        self._host, self._port, self._netloc, self._origin = _parse_origin(base_url)
        self._clock = clock
        self._max_response_bytes = max_response_bytes

    def __call__(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout: float,
    ) -> tuple[int, bytes]:
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise LoopbackTransportError("timeout must be a positive number")
        target, body_bytes = self._validate_request(method, url, body)
        cleaned_headers = self._validate_headers(headers)
        deadline = self._clock() + float(timeout)
        connection = http.client.HTTPConnection(self._host, self._port, timeout=float(timeout))
        try:
            connection.putrequest(method, target, skip_accept_encoding=True)
            for name, value in cleaned_headers.items():
                connection.putheader(name, value)
            connection.putheader("Connection", "close")
            if body_bytes is not None or method == "POST":
                connection.putheader("Content-Length", str(len(body_bytes or b"")))
            connection.endheaders(body_bytes)
            remaining = deadline - self._clock()
            if remaining <= 0:
                raise TimeoutError()
            if connection.sock is not None:
                connection.sock.settimeout(remaining)
            response = connection.getresponse()
            status = response.status
            raw = self._read_limited(response, connection, deadline)
            if self._clock() > deadline:
                raise TimeoutError()
            return status, raw
        except TimeoutError:
            raise TimeoutError("OpenCode V2 loopback HTTP timeout") from None
        except LoopbackTransportError:
            raise
        except (OSError, http.client.HTTPException, ValueError):
            raise LoopbackTransportError("OpenCode V2 loopback HTTP request failed") from None
        except Exception:  # noqa: BLE001 - never leak unexpected details
            raise LoopbackTransportError("OpenCode V2 loopback HTTP request failed") from None
        finally:
            connection.close()

    def _validate_request(
        self,
        method: Any,
        url: Any,
        body: Any,
    ) -> tuple[str, bytes | None]:
        if not isinstance(method, str) or not isinstance(url, str) or len(url) > 4096:
            raise LoopbackTransportError("request is not allowed")
        parts = urllib.parse.urlsplit(url)
        try:
            port = parts.port
        except ValueError:
            raise LoopbackTransportError("request origin is not allowed") from None
        if (
            f"{parts.scheme}://{parts.netloc}" != self._origin
            or parts.hostname != self._host
            or port != self._port
            or parts.username is not None
            or parts.password is not None
            or parts.fragment
        ):
            raise LoopbackTransportError("request origin is not allowed")
        for allowed_method, pattern, expected_query, requires_body in _ROUTES:
            if method != allowed_method or parts.query != expected_query:
                continue
            match = pattern.fullmatch(parts.path)
            if not match:
                continue
            sid = match.groupdict().get("sid")
            if sid is not None and BAD_PERCENT_RE.search(sid):
                raise LoopbackTransportError("request route is not allowed")
            if requires_body:
                if (
                    not isinstance(body, (bytes, bytearray))
                    or not body
                    or len(body) > MAX_REQUEST_BYTES
                ):
                    raise LoopbackTransportError("request body is not allowed or too large")
                body_bytes: bytes | None = bytes(body)
            else:
                if body not in (None, b""):
                    raise LoopbackTransportError("request body is not allowed")
                body_bytes = None
            target = parts.path + (f"?{parts.query}" if parts.query else "")
            return target, body_bytes
        raise LoopbackTransportError("request method or route is not allowed")

    @staticmethod
    def _validate_headers(headers: Any) -> dict[str, str]:
        if not isinstance(headers, Mapping) or len(headers) > MAX_HEADERS:
            raise LoopbackTransportError("request headers are not allowed")
        cleaned: dict[str, str] = {}
        seen: set[str] = set()
        for name, value in headers.items():
            if not isinstance(name, str) or not isinstance(value, str):
                raise LoopbackTransportError("request headers are not allowed")
            if (
                len(name) > MAX_HEADER_NAME
                or not HEADER_NAME_RE.fullmatch(name)
                or not _valid_header_value(value)
            ):
                raise LoopbackTransportError("request headers are not allowed")
            lower = name.lower()
            if lower in FORBIDDEN_HEADERS or lower in seen:
                raise LoopbackTransportError("request headers are not allowed")
            seen.add(lower)
            cleaned[name] = value
        return cleaned

    def _read_limited(
        self,
        response: http.client.HTTPResponse,
        connection: http.client.HTTPConnection,
        deadline: float,
    ) -> bytes:
        declared = response.getheader("Content-Length")
        if declared is not None:
            try:
                length = int(declared.strip())
            except ValueError:
                raise LoopbackTransportError("OpenCode V2 loopback HTTP returned an invalid response") from None
            if length < 0 or length > self._max_response_bytes:
                raise LoopbackTransportError("OpenCode V2 loopback HTTP response is too large")
        chunks: list[bytes] = []
        total = 0
        while True:
            remaining = deadline - self._clock()
            if remaining <= 0:
                raise TimeoutError()
            sock = connection.sock
            if sock is not None:
                try:
                    sock.settimeout(remaining)
                except OSError:
                    raise LoopbackTransportError("OpenCode V2 loopback HTTP request failed") from None
            try:
                chunk = response.read(READ_CHUNK_BYTES)
            except TimeoutError:
                raise
            except (OSError, http.client.HTTPException, ValueError):
                raise LoopbackTransportError("OpenCode V2 loopback HTTP returned an invalid response") from None
            if not chunk:
                break
            total += len(chunk)
            if total > self._max_response_bytes:
                raise LoopbackTransportError("OpenCode V2 loopback HTTP response is too large")
            chunks.append(chunk)
        if self._clock() > deadline:
            raise TimeoutError()
        return b"".join(chunks)
