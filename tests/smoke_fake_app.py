"""A stand-in for the built app, for the tests of scripts/smoke_web.py.

It takes the arguments the smoke script adds, writes the line the real app writes when it serves,
and answers the same paths behind the same kind of sign-in. ``SMOKE_FAKE`` picks one way to be
wrong: ``version``, ``missing``, ``open``, ``error``, ``traceback``, ``silent``, ``dies`` or
``box``. ``child`` is not wrong: it starts a second process first, the way a one-file build does.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PAGES = ("/reform", "/static/reform.js", "/static/reform.css", "/static/vendor/socket.io.min.js")


def desktop() -> str:
    """The name of the Windows desktop this process draws on. Empty elsewhere."""
    if sys.platform != "win32":
        return ""
    import ctypes
    from ctypes import wintypes
    user32, kernel32 = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    user32.GetThreadDesktop.restype = wintypes.HANDLE
    user32.GetThreadDesktop.argtypes = (wintypes.DWORD,)
    user32.GetUserObjectInformationW.argtypes = (
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD))
    name, needed = ctypes.create_unicode_buffer(256), wintypes.DWORD()
    user32.GetUserObjectInformationW(user32.GetThreadDesktop(kernel32.GetCurrentThreadId()), 2,
                                     name, ctypes.sizeof(name), ctypes.byref(needed))
    return name.value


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
    home = Path(os.getcwd())
    assert args.ui == "web" and args.no_browser and args.port == 0, sys.argv
    assert os.environ["USERPROFILE"] == str(home), "the home is not the smoke's own folder"
    assert Path(os.environ["TEMP"]).parent == home, "the temp folder is not in that home"
    assert sorted(name for name in os.environ if name.upper().startswith("CC_")) == [
        "CC_WEB_PASS", "CC_WEB_USER"], "a setting of the session running the smoke got through"

    if wrong == "dies":
        return 3
    if wrong == "silent":
        time.sleep(60)
        return 0
    if wrong == "box":
        # Startup failures wait for a click. Keep the dialog on the smoke test's private
        # desktop.
        if not desktop().startswith("cc-smoke-"):
            return 7
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, "It could not start.", "Stand-in", 0)
        return 0

    pending = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a) -> None:
            pass

        def live(self):
            if (self.headers.get("Cookie") != "session=test-cookie"
                    or self.headers.get("Origin") != "http://" + self.headers["Host"]):
                self.send_error(403)
                return
            if self.path == "/socket.io/?EIO=4&transport=polling":
                sid = str(len(pending))
                pending[sid] = ""
                self.reply(200, b"0" + json.dumps({"sid": sid, "upgrades": []}).encode())
                return
            sid = self.path.partition("&sid=")[2]
            if sid not in pending:
                self.send_error(400)
                return
            if self.command == "GET":
                self.reply(200, pending[sid].encode())
                pending[sid] = ""
                return
            packet = self.rfile.read(int(self.headers["Content-Length"])).decode()
            if packet.startswith("40"):
                accepted = json.loads(packet[2:]) == {"csrf": "test-csrf"} and wrong != "refused"
                pending[sid] = '40{"sid":"page"}' if accepted else '44{"message":"refused"}'
            elif packet == '421["watch_workspace_status"]':
                pending[sid] = {
                    "dropped": "41",
                    "wrong-answer": '42["other",{}]\x1e431[]',
                }.get(wrong, '42["workspace_status",{"revision":1}]\x1e431[]')
            elif packet not in ("41", "1"):
                self.send_error(400)
                return
            self.reply(200, b"OK")

        do_POST = live

        def do_GET(self) -> None:
            if self.path.startswith("/socket.io/"):
                self.live()
                return
            signed_in = self.headers.get("Authorization") == wanted or wrong == "open"
            if not signed_in:
                status, body = 401, b"sign in"
            elif self.path == "/reform" and wrong != "no-token":
                status, body = 200, (b'<script id="workspace-config" type="application/json">'
                                     b'[{"csrf":"test-csrf"},{}]</script>')
            elif self.path == "/api/version":
                version = "0.0.0" if wrong == "version" else "2.1.0-beta.1"
                status, body = 200, json.dumps({"version": version}).encode()
            elif self.path in PAGES and not (wrong == "missing" and self.path.endswith(".css")):
                status, body = 200, b"content of " + self.path.encode()
            else:
                status, body = 404, b""
            self.reply(status, body)

        def reply(self, status, body):
            self.send_response(status)
            if self.path == "/reform" and status == 200 and wrong != "no-cookie":
                self.send_header("Set-Cookie", "session=test-cookie; Path=/; HttpOnly")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    with open(args.log_file, "a", encoding="utf-8") as log:
        log.write("2026-11-12 12:00:00,000 INFO cyber-controller Launching Flask web remote UI\n")
        if wrong == "error":
            log.write("2026-11-12 12:00:00,100 ERROR src.core.something a thing went wrong\n")
        if wrong == "traceback":
            log.write("2026-11-12 12:00:00,100 WARNING stand-in something could not be loaded\n"
                      "Traceback (most recent call last):\n"
                      '  File "somewhere.py", line 1, in <module>\n'
                      "KeyError: 'A_SETTING'\n")
        if wrong == "child":
            no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                                     creationflags=no_window)
            log.write(f"2026-11-12 12:00:00,150 INFO stand-in child pid={child.pid}\n")
        log.write(f"2026-11-12 12:00:00,160 INFO stand-in desktop={desktop()}\n")
        log.write(f"2026-11-12 12:00:00,200 INFO src.ui.web.app Starting web UI on "
                  f"http://127.0.0.1:{server.server_port} (bind 127.0.0.1, origins=[])\n")
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
