"""A stand-in for the built app, for the tests of scripts/smoke_window.py.

It is started the way that script starts the app: with ``--ui desktop`` for the window, or with
no interface named for the chooser.

For the window it runs the app's own desktop code, ``_launch_desktop`` in ``src/app.py``, without
its server, and with a stand-in for pywebview whose window is a real one with the title the app
gives it. So the lines the app writes on the way are the app's own, those of a computer without
WebView2 among them. The chooser is a window with the app's title for it. The one line written here
in the app's words is the sign-in of the workspace over its socket, and
tests/test_smoke_window_reads_the_app.py holds it to the app's. The log file has the app's format.

``SMOKE_FAKE`` picks one way to be wrong: ``nowindow``, ``nosignin``, ``nowebview2``, ``dies``,
``error``, ``othertitle``, ``stranger``, whose window has the app's title after other words,
``webviewfails``, whose pywebview fails with WebView2 in its words, ``windowafterline``, which
opens its window after the app has said that WebView2 is missing, or ``werkzeug``, which writes
Werkzeug's line for the page's script, as the app wrote it once, and no sign-in.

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
import importlib.machinery
import logging
import os
import sys
import time
from ctypes import wintypes
from pathlib import Path

from smoke_fake_app import desktop
from webview_double import fake_webview, run_selected

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src import app as entry  # noqa: E402
from src.core.diagnostics import LogLineFormatter  # noqa: E402
from src.ui.native.chooser_dialog import TITLE as CHOOSER  # noqa: E402
from src.ui.web import desktop as shell  # noqa: E402

WS_OVERLAPPEDWINDOW, WS_VISIBLE = 0x00CF0000, 0x10000000
#: How long it waits to be stopped or let go before it gives up and ends with exit code 8.
WAITS_AT_MOST = 300.0
#: The ways to be wrong that end the app once its window has been seen.
ENDS = {"nosignin", "othertitle", "stranger"}


def done(home: Path, ends: bool) -> None:
    """Say that the case is done. Then wait to be stopped, or for ``go`` and return."""
    (home / "ready.part").write_text("ends" if ends else "stays", encoding="utf-8")
    os.replace(home / "ready.part", home / "ready")
    deadline = time.monotonic() + WAITS_AT_MOST
    while time.monotonic() < deadline:
        if ends and (home / "go").exists():
            return
        time.sleep(0.05)
    raise SystemExit(8)


def show_window(title: str) -> None:
    user32 = ctypes.WinDLL("user32")
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = (
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HANDLE,
        wintypes.HANDLE, ctypes.c_void_p)
    size = os.environ.get("SMOKE_FAKE_SIZE", "1280x820")
    width, height = (int(value) for value in size.split("x"))
    made = user32.CreateWindowExW(0, "STATIC", title, WS_OVERLAPPEDWINDOW | WS_VISIBLE,
                                  0, 0, width, height, None, None, None, None)
    assert made, "the stand-in could not make its window"


def sign_in() -> None:
    """The line the app writes when the workspace in its window signs in over its socket."""
    logging.getLogger("src.ui.web.app").info("WebSocket client authenticated %s", "here")


def case(title: str, wrong: str, home: Path, workspace: bool) -> None:
    """Show a window titled *title* and write what the workspace in it would, as *wrong* says.
    A chooser has no *workspace*."""
    if wrong == "stranger":
        title = "Error in " + title
    if wrong != "nowindow":
        show_window(title)
    if wrong == "error":
        for number in range(1, 22):
            logging.getLogger("src.core.something").error("a thing went wrong, %d", number)
    if wrong == "werkzeug":
        logging.getLogger("werkzeug").info(
            '127.0.0.1 - - [12/Nov/2026 12:00:00] "GET /static/reform.js HTTP/1.1" 200 -')
    if workspace and wrong not in ("nosignin", "werkzeug"):
        sign_in()
    done(home, ends=wrong in ENDS)


def the_app_s_window(wrong: str, home: Path) -> int:
    """The app's own desktop code, with its window shown by *case*."""
    def start() -> None:
        if wrong == "webviewfails":
            raise RuntimeError("WebView2 could not create the window")
        case(webview.windows[-1][0], wrong, home, True)

    webview = fake_webview(start=start,
                           renderer="mshtml" if wrong == "nowebview2" else "edgechromium")
    webview.__spec__ = importlib.machinery.ModuleSpec("webview", None)
    sys.modules["webview"] = webview
    entry._tell_user = lambda *args: None
    shell.launch_desktop = lambda *_args, **_kwargs: run_selected(
        webview, 50000, "a one-time token")
    if wrong == "windowafterline":
        # The app says that WebView2 is missing, and then a window opens all the same.
        run_selected(fake_webview(renderer="mshtml"), 50000, "a one-time token")
    return entry._launch_desktop(None, None, None, None)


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
    file.setFormatter(LogLineFormatter(entry._LOG_FORMAT))
    logging.getLogger().addHandler(file)
    logging.getLogger().setLevel(logging.INFO)

    # The chooser's dialog is not the window, and the window is not the chooser.
    if chooser == (wrong == "othertitle"):
        return the_app_s_window(wrong, home)
    case(CHOOSER, wrong, home, workspace=not chooser)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
