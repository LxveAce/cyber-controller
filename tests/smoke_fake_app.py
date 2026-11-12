"""A stand-in for the built app, for the tests of scripts/smoke_web.py.

It takes the arguments the smoke script adds, writes the line the real app writes when it serves,
and answers the same paths behind the same kind of sign-in. ``SMOKE_FAKE`` picks one way to be
wrong: ``version``, ``missing``, ``open``, ``error``, ``silent`` or ``dies``.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGES = ("/reform", "/static/reform.js", "/static/reform.css", "/static/vendor/socket.io.min.js")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ui")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--port", type=int)
    parser.add_argument("--log-file")
    args = parser.parse_args()
    wrong = os.environ.get("SMOKE_FAKE", "")
    wanted = "Basic " + base64.b64encode(
        f"{os.environ['CC_WEB_USER']}:{os.environ['CC_WEB_PASS']}".encode()).decode()
    assert args.ui == "web" and args.no_browser and args.port == 0, sys.argv
    assert os.environ["USERPROFILE"] == os.getcwd(), "the home is not the smoke's own folder"

    if wrong == "dies":
        return 3
    if wrong == "silent":
        time.sleep(60)
        return 0

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a) -> None:
            pass

        def do_GET(self) -> None:
            signed_in = self.headers.get("Authorization") == wanted or wrong == "open"
            if not signed_in:
                status, body = 401, b"sign in"
            elif self.path == "/api/version":
                version = "0.0.0" if wrong == "version" else "2.1.0-beta.1"
                status, body = 200, json.dumps({"version": version}).encode()
            elif self.path in PAGES and not (wrong == "missing" and self.path.endswith(".css")):
                status, body = 200, b"content of " + self.path.encode()
            else:
                status, body = 404, b""
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    with open(args.log_file, "a", encoding="utf-8") as log:
        log.write("2026-11-12 12:00:00,000 INFO cyber-controller Launching Flask web remote UI\n")
        if wrong == "error":
            log.write("2026-11-12 12:00:00,100 ERROR src.core.something a thing went wrong\n")
        log.write(f"2026-11-12 12:00:00,200 INFO src.ui.web.app Starting web UI on "
                  f"http://127.0.0.1:{server.server_port} (bind 127.0.0.1, origins=[])\n")
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
