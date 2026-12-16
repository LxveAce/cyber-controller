#!/usr/bin/env python3
"""Start a built Cyber Controller the way a person does and check that its window opens.

    python scripts/smoke_window.py dist/CyberController/CyberController.exe
    python scripts/smoke_window.py dist/CyberController/CyberController.exe --chooser

Without ``--chooser`` the app is started with ``--ui desktop``, its default interface: a window
of the system's own browser engine (WebView2) over the workspace. The check passes when a window
titled "Cyber Controller" is showing and the app's log says that the workspace signed in over its
socket. Only the workspace's own script can sign in. The server lets a socket in only from the
signed-in session and with the token it wrote into the page for that script, and the page opens
its socket from ``reform.js`` as it starts, through the Socket.IO client the page loads. A page
whose scripts did not run makes plain requests only, and none of them writes that line. The log
names no file the app served, so the sign-in is the sign that the script ran.

The window signs in through the existing pages. An alpha, beta or release candidate opens the
new workspace in their place, and the workspace opens no socket as it starts, so the app is
started with ``CC_WORKSPACE=0`` (EXISTING_PAGES) in every build.

With ``--chooser`` the app is started with no interface named, as a double click starts it. The
check passes when the dialog that asks which interface to use is showing.

``smoke_web.py`` proves the build serves. This proves the two things it cannot: that the build
draws its chooser, which is a dialog of Windows itself, and that it holds a working bridge to
WebView2 (the window). The app has a home of its own and runs on a desktop of its own, so
nothing appears on screen, and it cannot fall back to opening a browser: the window either
opens or the app ends.

Windows only. Exit 0 when the window opened, 1 when it did not, and 2 when this computer cannot
tell: it has no WebView2 runtime, so the window could not open for any build.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import smoke_web  # noqa: E402

WINDOW = "Cyber Controller"
CHOOSER = "Select Interface"
SIGNED_IN = "WebSocket client authenticated"
NO_WEBVIEW2 = "The WebView2 runtime is not installed"
#: Keeps the existing pages after sign-in, whose script opens the socket as it starts.
EXISTING_PAGES = {"CC_WORKSPACE": "0"}


def _log(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""


def _showing(process, chooser: bool) -> list[dict]:
    return [window for window in process.windows()
            if window["title"].startswith(WINDOW) and (CHOOSER in window["title"]) is chooser]


def smoke(command: list[str], *, chooser: bool = False, wait: float = 60.0,
          visible: bool = False) -> dict:
    """Run *command* as the app and return the report. ``report["ok"]`` is the verdict, and
    ``report["cannot_tell"]`` says why this computer could not give one."""
    report: dict = {"command": command, "window": "chooser" if chooser else "desktop",
                    "ok": False, "cannot_tell": None, "problems": [], "windows": []}
    if sys.platform != "win32":
        report["cannot_tell"] = "this check knows only Windows desktops"
        return report
    if smoke_web.app_is_running():
        report["problems"].append(smoke_web.RUNNING)
        return report
    with tempfile.TemporaryDirectory(prefix="cc-window-", ignore_cleanup_errors=True) as home:
        log_file = Path(home) / "window.log"
        env = smoke_web.own_home(home)
        if chooser:
            # Leave the interface unset to exercise the chooser. --no-browser prevents a browser
            # launch if the chooser fails.
            full = [*command, "--no-browser", "--log-file", str(log_file)]
        else:
            # Only the system webview is tried. Without this a window that cannot open is
            # followed by the browser.
            env["CC_DESKTOP_SHELL"] = "pywebview"
            # own_home removed every CC_ variable, so this one is set after it.
            env.update(EXISTING_PAGES)
            full = [*command, "--ui", "desktop", "--log-file", str(log_file)]
        try:
            process = smoke_web.start(full, env, home, visible=visible)
        except OSError as error:
            report["problems"].append(f"the app could not be started: {error}")
            return report
        started = time.monotonic()
        try:
            opened = seen = False
            while time.monotonic() - started < wait and process.poll() is None and not opened:
                time.sleep(0.25)
                showing = bool(_showing(process, chooser))
                # The window disappears on exit, so use the observations made while the app was
                # running.
                seen = seen or showing
                opened = showing and (chooser or SIGNED_IN in _log(log_file))
            report["seconds"] = round(time.monotonic() - started, 1)
            report["windows"] = process.windows()
            ended = process.poll()
            text = _log(log_file)
            if not opened:
                if NO_WEBVIEW2 in text:
                    report["cannot_tell"] = "this computer has no WebView2 runtime"
                elif seen:
                    report["problems"].append(
                        "the window opened and the workspace in it did not sign in "
                        + (f"within {wait:g} seconds" if ended is None
                           else f"before the app ended with exit code {ended}"))
                elif ended is not None:
                    report["problems"].append(f"the app ended with exit code {ended} and no "
                                              "window had opened")
                else:
                    report["problems"].append(f"no window opened within {wait:g} seconds")
        finally:
            report["exit_code"] = process.stop()
            process.close()
        text = _log(log_file)
        bad = [entry for entry in smoke_web.log_entries(text) if smoke_web.BAD_LOG.search(entry)]
        report["log_lines"] = len(text.splitlines())
        report["log_errors"] = bad[:20]
        if bad and not report["cannot_tell"]:
            report["problems"].append(f"the app's log has {len(bad)} error(s)")
        report["log_tail"] = text.splitlines()[-15:]
    report["ok"] = not report["problems"] and not report["cannot_tell"]
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("executable", help="the built app")
    parser.add_argument("--app-arg", action="append", default=[], metavar="ARG",
                        help="an argument to put in front of the ones this script adds")
    parser.add_argument("--chooser", action="store_true",
                        help="start it with no interface named and look for the chooser")
    parser.add_argument("--wait", type=float, default=60.0,
                        help="seconds to wait for the window (default 60)")
    parser.add_argument("--visible-desktop", action="store_true",
                        help="start the app on the ordinary desktop")
    parser.add_argument("--out", help="write the report here as JSON")
    args = parser.parse_args(argv)
    report = smoke([args.executable, *args.app_arg], chooser=args.chooser, wait=args.wait,
                   visible=args.visible_desktop)
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    for window in report["windows"]:
        print(f"  window  {window['size'][0]}x{window['size'][1]}  {window['title']}")
    for problem in report["problems"]:
        print("WINDOW SMOKE FAIL: " + problem)
    for entry in report.get("log_errors", []):
        print("    " + entry.replace("\n", "\n    "))
    if report["cannot_tell"]:
        print("window smoke cannot tell: " + report["cannot_tell"])
        return 2
    print(f"window smoke OK: the {report['window']} window opened" if report["ok"]
          else "window smoke FAILED")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
