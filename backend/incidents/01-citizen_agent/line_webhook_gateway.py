#!/usr/bin/env python3
"""Expose selected citizen and LINE routes to the tunnel."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import re
import urllib.error
import urllib.request
from urllib.parse import urlsplit


UPSTREAM = os.getenv("LINE_WEBHOOK_UPSTREAM", "http://127.0.0.1:8000/webhooks/line/")
SHELTERS_UPSTREAM = os.getenv("LINE_SHELTERS_UPSTREAM", "http://127.0.0.1:8000/shelters/")
LOGO_UPSTREAM = os.getenv("LINE_LOGO_UPSTREAM", "http://127.0.0.1:8000/shelter-logo.png")
CITIZEN_UPSTREAM = os.getenv("LINE_CITIZEN_UPSTREAM", "http://127.0.0.1:8000").rstrip("/")
GATEWAY_HOST = os.getenv("LINE_GATEWAY_HOST", "127.0.0.1")
GATEWAY_PORT = int(os.getenv("LINE_GATEWAY_PORT", "8001"))
CALL_GET = {"/call/natee/", "/chat/"}
CALL_POST = {
    "/call/natee/", "/logout/", "/api/chat/", "/api/chat/voice-token/",
    "/api/chat/voice-transcript/", "/api/chat/recommendation-tool/",
}
UPDATES = re.compile(r"/api/chat/[a-f0-9-]{36}/staff-updates/")
ASSET = re.compile(r"/static/incidents/(?:natee/[a-z0-9.-]+\.(?:svg|css|js)|voice-(?:call|mic)\.js)")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


opener = urllib.request.build_opener(NoRedirect())


class Handler(BaseHTTPRequestHandler):
    server_version = "LineWebhookGateway/2.0"

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/healthz":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
        elif path in ("/shelters", "/shelters/"):
            self.forward(urllib.request.Request(SHELTERS_UPSTREAM))
        elif path in ("/shelter-logo.png", "/shelter-logo.svg"):
            self.forward(urllib.request.Request(LOGO_UPSTREAM))
        elif path in CALL_GET or UPDATES.fullmatch(path) or ASSET.fullmatch(path):
            self.forward_citizen()
        else:
            self.send_error(404)

    def do_POST(self):
        path = urlsplit(self.path).path
        if path.rstrip("/") == "/webhooks/line":
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.forward(urllib.request.Request(
                UPSTREAM, data=body, method="POST",
                headers={
                    "Content-Type": self.headers.get("Content-Type", "application/json"),
                    "X-Line-Signature": self.headers.get("X-Line-Signature", ""),
                },
            ))
        elif path in CALL_POST:
            self.forward_citizen()
        else:
            self.send_error(404)

    def forward_citizen(self):
        headers = {name: self.headers[name] for name in (
            "Accept", "Content-Type", "Cookie", "Origin", "Referer", "X-CSRFToken",
        ) if name in self.headers}
        headers["X-Citizen-Line-Gateway"] = "1"
        body = self.rfile.read(int(self.headers.get("Content-Length", "0"))) if self.command == "POST" else None
        self.forward(urllib.request.Request(
            CITIZEN_UPSTREAM + self.path, data=body, method=self.command, headers=headers,
        ), citizen=True)

    def forward(self, request, *, citizen=False):
        try:
            try:
                response = opener.open(request, timeout=55)
            except urllib.error.HTTPError as error:
                response = error
            with response:
                self.send_response(response.status)
                for key in ("Content-Type", "Location", "Cache-Control", "Vary"):
                    if value := response.headers.get(key):
                        self.send_header(key, value)
                if citizen:
                    # Keep the origin on the same-site call form's POST without leaking its ticket to other sites.
                    self.send_header("Referrer-Policy", "same-origin")
                    for cookie in response.headers.get_all("Set-Cookie", []):
                        if "secure" not in cookie.lower().split("; "):
                            cookie += "; Secure"
                        self.send_header("Set-Cookie", cookie)
                self.end_headers()
                while chunk := response.read1(8192):
                    self.wfile.write(chunk)
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            return
        except (OSError, urllib.error.URLError):
            if not getattr(self, "_response_started", False):
                self.send_error(502, "Upstream unavailable")

    def end_headers(self):
        self._response_started = True
        super().end_headers()

    def log_request(self, code="-", size="-"):
        self.log_message("%s %s %s %s", self.command, urlsplit(self.path).path, code, size)

    def log_message(self, fmt, *args):
        print(f"[line-gateway] {self.address_string()} {fmt % args}", flush=True)


if __name__ == "__main__":
    print(f"LINE gateway listening on http://{GATEWAY_HOST}:{GATEWAY_PORT}", flush=True)
    ThreadingHTTPServer((GATEWAY_HOST, GATEWAY_PORT), Handler).serve_forever()
