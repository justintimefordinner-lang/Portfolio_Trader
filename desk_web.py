"""
desk_web.py — the Spread Desk's own page: both paper accounts, every decision with the
agent's reason, the nightly review, and a Pause button. Served from the desk's container;
the portfolio dashboard is not involved. Pause and Resume are the only things it can do.
"""
from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "desk.html")


def address(own: str | None, app: str) -> str:
    """Where a phone message should lead: DESK_URL, or the dashboard's address on the desk's port."""
    if own and own.strip():
        return own.strip().rstrip("/")
    host, _, port = app.rpartition(":")
    return f"{host}:{os.environ.get('DESK_PORT') or 3005}" if app.startswith("http://") and port.isdigit() else ""


def serve(port: int, status, press, host: str = "0.0.0.0") -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def reply(self, code: int, body: bytes, kind: str = "application/json") -> None:
            self.send_response(code)
            for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"), ("X-Frame-Options", "DENY"),
                         ("X-Content-Type-Options", "nosniff")):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path = self.path.split("?")[0]
            if path in ("/", "/trader"):  # phone messages link to /trader
                with open(PAGE, "rb") as f:
                    self.reply(200, f.read(), "text/html; charset=utf-8")
            elif path == "/status":
                self.reply(200, json.dumps(status()).encode())
            else:
                self.reply(404, b"{}")

        def do_POST(self) -> None:
            if self.path != "/command" or self.headers.get("X-Desk") != "1":  # a header other websites can't send here
                return self.reply(403, b"{}")
            try:
                word = self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 20)).decode()
            except ValueError:
                word = ""
            ok = press(word)
            self.reply(200 if ok else 400, b"{}")

        def log_message(self, *args) -> None:
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
