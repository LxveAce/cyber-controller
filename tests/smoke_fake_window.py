"""A stand-in for the built app, for the tests of scripts/smoke_window.py.

It is started the way that script starts the app: with ``--ui desktop`` for the window, or with
no interface named for the chooser. It opens a real window with the title the app would give it,
and writes the log lines the app writes when its workspace loads, through the app's own format of
its log file. ``SMOKE_FAKE`` picks one way to be wrong: ``nowindow``, ``nosignin``,
``nowebview2``, ``dies``, ``error``, ``othertitle`` or ``werkzeug``, which writes Werkzeug's line
for the page's script, as the app wrote it once, and no sign-in.

When it has done what its case is, it writes ``ready`` into its folder: ``stays`` when it then
waits to be stopped, as an app whose window works does, and ``ends`` when it then waits for a file
``go`` in the same folder and ends, as an app whose window closed does. So a test can let it end
once the smoke has seen its window, and nothing waits on how fast this computer is.

It only ever opens a window on the desktop the smoke made for it, never on one a person is
looking at.
"""
from __future__ import annotations

import argparse
import ctypes
import logging
import os
import sys
import time
from ctypes import wintypes
from pathlib import Path

from smoke_fake_app import desktop

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src.app import _LOG_FORMAT  # noqa: E402
from src.core.diagnostics import LogLineFormatter  # noqa: E402

WS_OVERLAPPEDWINDOW, WS_VISIBLE = 0x00CF0000, 0x10000000
#: How long it waits to be stopped or let go before it gives up and ends with exit code 8.
WAITS_AT_MOST = 300.0
#: The ways to be wrong that end the app once its window has been seen.
ENDS = {"nosignin", "othertitle"}


def done(home: Path, ends: bool) -> int:
    """Say that the case is done. Then wait to be stopped, or for ``go`` and end."""
    (home / "ready.part").write_text("ends" if ends else "stays", encoding="utf-8")
    os.replace(home / "ready.part", home / "ready")
    deadline = time.monotonic() + WAITS_AT_MOST
    while time.monotonic() < deadline:
        if ends and (home / "go").exists():
            return 0
        time.sleep(0.05)
    return 8


def show_window(title: str) -> None:
    user32 = ctypes.WinDLL("user32")
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = (
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HANDLE,
        wintypes.HANDLE, ctypes.c_void_p)
    made = user32.CreateWindowExW(0, "STATIC", title, WS_OVERLAPPEDWINDOW | WS_VISIBLE,
                                  0, 0, 1280, 820, None, None, None, None)
    assert made, "the stand-in could not make its window"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ui")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--log-file")
    args = parser.parse_args()
    wrong = os.environ.get("SMOKE_FAKE", "")
    home = Path(os.getcwd())
    assert os.environ["USERPROFILE"] == str(home), "the home is not the smoke's own folder"
    assert Path(os.environ["TEMP"]).parent == home, "the temp folder is not in that home"
    chooser = args.ui is None
    if chooser:
        assert args.no_browser, "a chooser that cannot open would go on to open a browser"
        assert "CC_DESKTOP_SHELL" not in os.environ
    else:
        assert args.ui == "desktop" and not args.no_browser, sys.argv
        assert os.environ.get("CC_DESKTOP_SHELL") == "pywebview", \
            "a window that cannot open would be followed by the browser"
    if not desktop().startswith("cc-smoke-"):
        return 7
    if wrong == "dies":
        return 3

    file = logging.FileHandler(args.log_file, encoding="utf-8", delay=True)
    file.setFormatter(LogLineFormatter(_LOG_FORMAT))
    logging.getLogger().addHandler(file)
    logging.getLogger().setLevel(logging.INFO)

    if wrong == "nowebview2":
        logging.getLogger("src.ui.web.desktop").warning(
            "The WebView2 runtime is not installed, so the system webview cannot show the "
            "workspace.")
        logging.getLogger("cyber-controller").warning(
            "The system-webview shell did not start (rc=%s)", 3)
        logging.getLogger("cyber-controller").error(
            "The selected pywebview shell could not start; see the preceding diagnostic. "
            "Run --ui web to try the browser interface.")
        return 1
    title = "Cyber Controller — Select Interface" if chooser else "Cyber Controller"
    if wrong == "othertitle":
        title = "Cyber Controller" if chooser else "Cyber Controller — Select Interface"
    if wrong != "nowindow":
        show_window(title)
    if not chooser:
        logging.getLogger("src.ui.web.desktop").info(
            "Opening Cyber Controller desktop window (loopback :%d)", 50000)
        if wrong == "error":
            logging.getLogger("src.core.something").error("a thing went wrong")
        if wrong == "werkzeug":
            logging.getLogger("werkzeug").info(
                '127.0.0.1 - - [12/Nov/2026 12:00:00] "GET /static/reform.js HTTP/1.1" 200 -')
        elif wrong != "nosignin":
            logging.getLogger("src.ui.web.app").info("WebSocket client authenticated %s", "here")
    return done(home, ends=wrong in ENDS)


if __name__ == "__main__":
    raise SystemExit(main())
