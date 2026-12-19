"""Loopback HTTP entry point for the shared Factory delivery contract."""

import hmac
import json
from http.server import BaseHTTPRequestHandler, HTTPServer

from .pipeline import IdempotentPipeline, Pipeline
from .store import Store


_HEALTH = {"pass": True, "action": "decline", "mutating": []}
_MAX_BODY = 1024 * 1024


class CounterServer(HTTPServer):
    allow_reuse_address = True

    def __init__(self, address, config, store=None, pipeline=None):
        self.config = config
        self.store = store or Store(config.state_path)
        base_pipeline = pipeline or Pipeline(config, self.store)
        self.pipeline = (base_pipeline if isinstance(base_pipeline, IdempotentPipeline)
                         else IdempotentPipeline(base_pipeline, self.store))
        super(CounterServer, self).__init__(address, self._handler())

    def _handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "counter"

            def do_GET(self):
                if self.path.split("?", 1)[0] == "/health":
                    self._json(200, _HEALTH)
                else:
                    self._json(404, {"error": "not_found"})

            def do_POST(self):
                path = self.path.split("?", 1)[0]
                if path == "/health":
                    # The health probe is deliberately non-mutating and ignores
                    # its body; it must not consume or alter future ticket work.
                    self._json(200, _HEALTH)
                    return
                if path != "/deliver":
                    self._json(404, {"error": "not_found"})
                    return
                expected = "Bearer " + str(server.config.app_token)
                supplied = self.headers.get("Authorization", "")
                if not hmac.compare_digest(str(supplied), expected):
                    self._json(401, {"error": "unauthorized"})
                    return
                length_text = self.headers.get("Content-Length", "0")
                try:
                    length = int(length_text)
                except (TypeError, ValueError):
                    self._json(400, {"error": "bad_content_length"})
                    return
                if length < 0 or length > _MAX_BODY:
                    self._json(413, {"error": "request_too_large"})
                    return
                try:
                    body = self.rfile.read(length)
                    request = json.loads(body.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    self._json(400, {"error": "invalid_json"})
                    return
                if not isinstance(request, dict):
                    self._json(400, {"error": "invalid_request"})
                    return
                try:
                    answer = server.pipeline.deliver(request)
                except Exception:
                    # Do not expose customer data, tokens, or internal exceptions
                    # through the response. An unexpected failure is retryable.
                    answer = {
                        "request_id": request.get("request_id"),
                        "status": "deferred",
                        "summary": "processing_unavailable",
                    }
                self._json(200, answer)

            def _json(self, status, value):
                data = json.dumps(value, separators=(",", ":")).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, _format, *_args):
                # Never emit request bodies or customer-provided text in logs.
                return

        return Handler

    def server_close(self):
        try:
            super(CounterServer, self).server_close()
        finally:
            if self.store:
                self.store.close()


def serve(config):
    """Bind only to configured loopback and serve until interrupted."""
    server = CounterServer((config.bind, config.port), config)
    bind, port = server.server_address[:2]
    print("BIND=%s" % bind, flush=True)
    print("PORT=%s" % port, flush=True)
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        server.server_close()
