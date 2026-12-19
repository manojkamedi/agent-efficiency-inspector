"""Local OTLP/HTTP (JSON) receiver for live monitoring.

Point an OpenTelemetry exporter at it with the JSON protocol::

    OTEL_EXPORTER_OTLP_PROTOCOL=http/json
    OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318

Only OTLP/JSON is accepted. OTLP/protobuf requests get HTTP 415 with an explanation.
The receiver binds to loopback by default; nothing leaves the machine.
"""

from __future__ import annotations

import gzip
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from ..adapters import CanonicalAdapter, OtlpJsonAdapter
from ..logging_utils import event as log_event
from .live import LiveMonitor

log = logging.getLogger(__name__)
MAX_BODY_BYTES = 64 * 1024 * 1024  # OTLP spec recommends a 64 MiB default limit
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
_OTLP = OtlpJsonAdapter()
_CANONICAL = CanonicalAdapter()


def parse_endpoint(endpoint: str) -> tuple[str, int]:
    text = endpoint.replace("http://", "").replace("https://", "").rstrip("/")
    host, _, port = text.rpartition(":") if ":" in text else (text, "", "")
    return (host or text or "127.0.0.1", int(port) if port else 4318)


def _make_handler(monitor: LiveMonitor) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "agent-efficiency-inspector"
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # silence default access log
            return

        def _send(self, code: int, body: bytes, content_type: str = "application/json") -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, payload: Any) -> None:
            self._send(code, json.dumps(payload).encode("utf-8"))

        def do_GET(self) -> None:  # noqa: N802 - stdlib naming
            if self.path == "/healthz":
                self._json(200, {"status": "ok"})
            elif self.path == "/api/traces":
                self._json(200, {"traces": monitor.snapshot()})
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802 - stdlib naming
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY_BYTES:
                self._json(413, {"error": "request body too large"})
                return
            body = self.rfile.read(length)
            if self.headers.get("Content-Encoding", "").lower() == "gzip":
                try:
                    body = gzip.decompress(body)
                except OSError:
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
            except ValueError:
                self._json(400, {"error": "body is not valid JSON"})
                return
            if self.path == "/v1/traces":
                raw = list(_OTLP.to_raw_events(payload))
            elif self.path == "/v1/events":
                raw = list(_CANONICAL.to_raw_events(payload))
            else:
                self._json(404, {"error": "use /v1/traces (OTLP/JSON) or /v1/events (canonical)"})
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
        self._server = ThreadingHTTPServer((host, port), _make_handler(monitor))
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
