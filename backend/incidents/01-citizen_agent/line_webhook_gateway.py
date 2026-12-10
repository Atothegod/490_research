#!/usr/bin/env python3
"""Expose the LINE webhook and public shelter page to a tunnel."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import urllib.error
import urllib.request
from urllib.parse import urlsplit


UPSTREAM = os.getenv("LINE_WEBHOOK_UPSTREAM", "http://127.0.0.1:8000/webhooks/line/")
SHELTERS_UPSTREAM = os.getenv("LINE_SHELTERS_UPSTREAM", "http://127.0.0.1:8000/shelters/")
LOGO_UPSTREAM = os.getenv("LINE_LOGO_UPSTREAM", "http://127.0.0.1:8000/shelter-logo.png")
GATEWAY_HOST = os.getenv("LINE_GATEWAY_HOST", "127.0.0.1")
GATEWAY_PORT = int(os.getenv("LINE_GATEWAY_PORT", "8001"))


class Handler(BaseHTTPRequestHandler):
    server_version = "LineWebhookGateway/1.0"

    def do_GET(self):
        if self.path == "/healthz":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
        elif urlsplit(self.path).path in ("/shelters", "/shelters/"):
            self.forward(urllib.request.Request(SHELTERS_UPSTREAM))
        elif urlsplit(self.path).path in ("/shelter-logo.png", "/shelter-logo.svg"):
            self.forward(urllib.request.Request(LOGO_UPSTREAM))
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path.rstrip("/") == "/webhooks/line":
            upstream = UPSTREAM
        else:
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        request = urllib.request.Request(
            upstream,
            data=body,
            method="POST",
            headers={
                "Content-Type": self.headers.get("Content-Type", "application/json"),
                "X-Line-Signature": self.headers.get("X-Line-Signature", ""),
            },
        )
        self.forward(request)

    def forward(self, request):
        try:
            with urllib.request.urlopen(request, timeout=55) as response:
                payload, status = response.read(), response.status
                content_type = response.headers.get("Content-Type", "application/json")
        except urllib.error.HTTPError as error:
            payload, status = error.read(), error.code
            content_type = error.headers.get("Content-Type", "application/json")
        except Exception:
            payload, status, content_type = b'{"error":"upstream unavailable"}', 502, "application/json"
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt, *args):
        print(f"[line-gateway] {self.address_string()} {fmt % args}", flush=True)


if __name__ == "__main__":
    print(f"LINE-only gateway listening on http://{GATEWAY_HOST}:{GATEWAY_PORT}", flush=True)
    print(f"Forwarding accepted requests to {UPSTREAM}", flush=True)
    ThreadingHTTPServer((GATEWAY_HOST, GATEWAY_PORT), Handler).serve_forever()
