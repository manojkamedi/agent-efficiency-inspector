"""Local OTLP/HTTP (JSON) receiver for live monitoring.

Point an OpenTelemetry exporter at it with the JSON protocol::

    OTEL_EXPORTER_OTLP_PROTOCOL=http/json
    OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318

Only OTLP/JSON is accepted. OTLP/protobuf requests get HTTP 415 with an explanation.
The receiver binds to loopback by default; nothing leaves the machine.
"""

from __future__ import annotations

import json
import logging
import threading
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

from ..adapters import CanonicalAdapter, OtlpJsonAdapter
from ..logging_utils import event as log_event
from .live import LiveMonitor

log = logging.getLogger(__name__)
MAX_BODY_BYTES = 64 * 1024 * 1024  # OTLP spec recommends a 64 MiB default limit
MAX_GZIP_MEMBERS = 1000  # exporters send one; the format allows any number
_GZIP_CHUNK = 64 * 1024
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
_OTLP = OtlpJsonAdapter()
_CANONICAL = CanonicalAdapter()


def parse_endpoint(endpoint: str) -> tuple[str, int]:
    text = endpoint.replace("http://", "").replace("https://", "").rstrip("/")
    host, _, port = text.rpartition(":") if ":" in text else (text, "", "")
    return (host or text or "127.0.0.1", int(port) if port else 4318)


class BodyTooLarge(Exception):
    """A compressed body expands past ``MAX_BODY_BYTES``."""


def _gunzip(body: bytes, limit: int) -> bytes:
    """Decompress gzip without ever producing more than ``limit`` bytes (plus one, to detect excess).

    Input is fed in chunks, so reaching the end of a member copies at most one chunk, not the rest
    of the body. Together with the member limit, this keeps a body of many tiny members cheap.
    """
    out = bytearray()
    position = members = 0
    while position < len(body):
        members += 1
        if members > MAX_GZIP_MEMBERS:
            raise ValueError("too many gzip members")
        member = zlib.decompressobj(wbits=31)  # 31: expect a gzip header and trailer
        while not member.eof:
            chunk = body[position : position + _GZIP_CHUNK]
            if not chunk:
                raise ValueError("truncated gzip body")
            out += member.decompress(chunk, limit + 1 - len(out))
            if len(out) > limit:
                raise BodyTooLarge
            position += len(chunk) - len(member.unused_data)
        while chunk := body[position : position + _GZIP_CHUNK]:  # gzip allows zero padding here
            padding = len(chunk) - len(chunk.lstrip(b"\x00"))
            position += padding
            if padding < len(chunk):
                break
    return bytes(out)


def _is_loopback_host_header(value: str) -> bool:
    try:
        return urlsplit(f"//{value}").hostname in LOOPBACK
    except ValueError:
        return False


def _make_handler(monitor: LiveMonitor, *, allow_remote: bool = False) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "agent-efficiency-inspector"
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # silence default access log
            return

        def _send(self, code: int, body: bytes, content_type: str = "application/json") -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, payload: Any) -> None:
            self._send(code, json.dumps(payload).encode("utf-8"))

        def _refuse_browser(self) -> bool:
            """Block web pages from reaching the receiver. Telemetry exporters are not affected.

            Browsers attach ``Origin`` to cross-site POSTs, and a DNS-rebinding page arrives with
            its own domain in ``Host``. With ``allow_remote`` any host name can be legitimate, so
            only ``Origin`` is checked.
            """
            host = self.headers.get("Host")
            if self.headers.get("Origin") is not None:
                reason = "requests from web pages are not accepted"
            elif not allow_remote and host is not None and not _is_loopback_host_header(host):
                reason = "Host must be localhost or a loopback address; use --allow-remote to accept other names"
            else:
                return False
            log_event(log, logging.WARNING, "request refused (403)", path=self.path, reason=reason)
            self._json(403, {"error": reason})
            return True

        def _read_body(self) -> bytes | None:
            """The raw body, or None after an error response. The connection closes when a body is left unread."""
            if self.headers.get("Transfer-Encoding"):
                self.close_connection = True
                self._json(411, {"error": "chunked bodies are not supported; send Content-Length"})
                return None
            declared = (self.headers.get("Content-Length") or "0").strip()
            if not (declared.isascii() and declared.isdigit()):
                self.close_connection = True
                self._json(400, {"error": "invalid Content-Length"})
                return None
            # Compare digits first: int() refuses absurdly long numbers.
            if len(declared) > 18 or int(declared) > MAX_BODY_BYTES:
                self.close_connection = True
                self._json(413, {"error": "request body too large"})
                return None
            return self.rfile.read(int(declared))

        def do_GET(self) -> None:  # noqa: N802 - stdlib naming
            if self._refuse_browser():
                return
            if self.path == "/healthz":
                self._json(200, {"status": "ok"})
            elif self.path == "/api/traces":
                self._json(200, {"traces": monitor.snapshot()})
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802 - stdlib naming
            body = self._read_body()
            if body is None or self._refuse_browser():
                return
            if self.headers.get("Content-Encoding", "").lower() == "gzip":
                try:
                    body = _gunzip(body, MAX_BODY_BYTES)
                except BodyTooLarge:
                    self._json(413, {"error": "decompressed body too large"})
                    return
                except (ValueError, zlib.error):
                    self._json(400, {"error": "invalid gzip body"})
                    return
            content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if content_type == "application/x-protobuf":
                log_event(log, logging.WARNING, "OTLP/protobuf request refused (415); configure the exporter for http/json", path=self.path)
                self._json(
                    415,
                    {"error": "OTLP/protobuf is not supported; set OTEL_EXPORTER_OTLP_PROTOCOL=http/json"},
                )
                return
            try:
                payload = json.loads(body.decode("utf-8-sig"))
            except (ValueError, RecursionError):  # RecursionError: nested too deeply
                self._json(400, {"error": "body is not valid JSON"})
                return
            adapter = {"/v1/traces": _OTLP, "/v1/events": _CANONICAL}.get(self.path)
            if adapter is None:
                self._json(404, {"error": "use /v1/traces (OTLP/JSON) or /v1/events (canonical)"})
                return
            try:
                raw = list(adapter.to_raw_events(payload))
            except Exception as exc:  # valid JSON of the wrong shape can fail anywhere in the mapping
                log_event(log, logging.WARNING, "malformed trace payload refused (400)", path=self.path, error=type(exc).__name__)
                self._json(400, {"error": "body does not have the expected trace structure"})
                return
            before = monitor.global_quality.invalid_events
            monitor.ingest(raw, source=f"http:{self.path}")
            rejected = monitor.global_quality.invalid_events - before
            log_event(log, logging.DEBUG, "request ingested", path=self.path, events=len(raw), rejected=rejected)
            if rejected:
                log_event(log, logging.WARNING, "spans rejected by validation", path=self.path, rejected=rejected)
                self._json(200, {"partialSuccess": {"rejectedSpans": rejected, "errorMessage": "some spans failed validation"}})
            else:
                self._json(200, {})

    return Handler


class OtlpReceiver:
    def __init__(self, monitor: LiveMonitor, host: str = "127.0.0.1", port: int = 4318, *, allow_remote: bool = False) -> None:
        if host not in LOOPBACK and not allow_remote:
            raise ValueError(
                f"refusing to bind to non-loopback host '{host}'. Traces can describe sensitive work; pass allow_remote=True to override."
            )
        self.monitor = monitor
        self._server = ThreadingHTTPServer((host, port), _make_handler(monitor, allow_remote=allow_remote))
        self._thread: threading.Thread | None = None

    @property
    def address(self) -> tuple[str, int]:
        host, port = self._server.server_address[:2]
        return str(host), int(port)

    def start(self) -> None:
        host, port = self.address
        log_event(log, logging.INFO, "receiver started", host=host, port=port)
        self._thread = threading.Thread(target=self._server.serve_forever, name="otlp-receiver", daemon=True)
        self._thread.start()

    def serve_forever(self) -> None:
        self._server.serve_forever()

    def stop(self) -> None:
        log_event(log, logging.INFO, "receiver stopping")
        self._server.shutdown()
        self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
