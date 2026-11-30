"""Minimal ``validate`` endpoint (stdlib HTTP server, spike only).

``POST /v1/validate`` with the YAML definition as body (``application/yaml``)
returns the JSON of ``validator.validate_text`` with status 200; the body is
identical to the CLI output. Debouncing is the editor's job (contract in
README.md). Usage: ``python -m celspike.server [PORT]`` (binds 127.0.0.1).
"""

from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from celspike.validator import validate_text

MAX_BODY = 2 * 1024 * 1024


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802 - stdlib naming
        if self.path != "/v1/validate":
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", "0"))
        if length > MAX_BODY:
            self.send_error(413)
            return
        text = self.rfile.read(length).decode("utf-8")
        body = (json.dumps(validate_text(text), sort_keys=True) + "\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


def serve(port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    serve(int(sys.argv[1]) if len(sys.argv) > 1 else 56301).serve_forever()
