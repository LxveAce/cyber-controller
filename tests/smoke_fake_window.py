"""A stand-in for the built app, for the tests of scripts/smoke_window.py.

It is started the way that script starts the app: with ``--ui desktop`` for the window, or with
no interface named for the chooser. It opens a real window with the title the app would give it,
and writes the log lines the app writes when its workspace loads. ``SMOKE_FAKE`` picks one way to
be wrong: ``nowindow``, ``nosignin``, ``noscript``, ``nowebview2``, ``dies``, ``error`` or
``othertitle``.

It only ever opens a window on the desktop the smoke made for it, never on one a person is
looking at.
"""
from __future__ import annotations

import argparse
import ctypes
import os
import sys
import time
from ctypes import wintypes
from pathlib import Path

from smoke_fake_app import desktop

WS_OVERLAPPEDWINDOW, WS_VISIBLE = 0x00CF0000, 0x10000000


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

    def log(text: str) -> None:
        with open(args.log_file, "a", encoding="utf-8") as out:
            out.write(text + "\n")

    if wrong == "nowebview2":
        log("2026-11-12 12:00:00,000 WARNING src.ui.web.desktop The WebView2 runtime is not "
            "installed, so the system webview cannot show the workspace.")
        log("2026-11-12 12:00:00,001 ERROR cyber-controller The selected pywebview shell could "
            "not start; see the preceding diagnostic.")
        return 1
    title = "Cyber Controller — Select Interface" if chooser else "Cyber Controller"
    if wrong == "othertitle":
        title = "Cyber Controller" if chooser else "Cyber Controller — Select Interface"
    if wrong != "nowindow":
        show_window(title)
    if not chooser:
        log("2026-11-12 12:00:00,000 INFO src.ui.web.desktop Opening Cyber Controller desktop "
            "window (loopback :50000)")
        if wrong != "noscript":
            log('2026-11-12 12:00:00,100 INFO werkzeug 127.0.0.1 - - [12/Nov/2026 12:00:00] '
                '"GET /static/reform.js HTTP/1.1" 200 -')
        if wrong == "error":
            log("2026-11-12 12:00:00,150 ERROR src.core.something a thing went wrong")
        if wrong != "nosignin":
            log("2026-11-12 12:00:00,200 INFO src.ui.web.app WebSocket client authenticated "
                "(cc-desktop)")
    time.sleep(60)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
