"""Show the Flask and SocketIO workspace in a native pywebview window.

The server runs in this process on an ephemeral port at 127.0.0.1 only. Other local users can
reach it, so web authentication still applies. The shell uses a random one-time credential
unless CC_WEB_PASS or a saved password is set. A single-use token signs the window in.

Security posture (deliberately tighter than ``--ui web``):
  * binds 127.0.0.1 on an ephemeral port — there is NO LAN listener. The window talks to the
    server in-process; nothing off-box can reach it.
  * the existing web auth gate is UNTOUCHED. The shell generates a random one-time credential for
    THIS process (unless the operator already set CC_WEB_USER/CC_WEB_PASS) and authenticates the
    window with it, so the loopback port is not open even to another local user.

pywebview is an optional dependency (``pip install pywebview``); if it is missing we say so and
fall back to the ``--ui web`` browser path rather than crashing.
"""

from __future__ import annotations

import logging
import os
import secrets
import sys
import time
from typing import Any
from urllib.parse import quote

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.security.desktop_bootstrap import DesktopBootstrap

log = logging.getLogger(__name__)


def launch_desktop(
    device_manager: DeviceManager,
    flash_engine: FlashEngine,
    event_bus: EventBus,
    target_pool: TargetPool,
    *,
    audit: Any = None,
) -> int:
    """Run the web UI inside a native desktop window. Returns a process exit code."""
    try:
        import webview
    except ImportError:
        log.error(
            "pywebview is not installed — the desktop shell needs it.\n"
            "    pip install pywebview\n"
            "Meanwhile the same UI is available in a browser via:  cyber-controller --ui web"
        )
        return 1

    # Other local users can reach the loopback port, so it still needs authentication.
    # Browsers reject relative fetches from URLs containing a username and password.
    # The window trades a single-use token for a session cookie at /desktop-auth.
    if not os.environ.get("CC_WEB_PASS"):
        os.environ["CC_WEB_USER"] = os.environ.get("CC_WEB_USER", "cc-desktop")
        os.environ["CC_WEB_PASS"] = secrets.token_urlsafe(24)

    bootstrap = DesktopBootstrap()
    token = bootstrap.rotate()
    from src.ui.web.app import create_desktop_server

    server = create_desktop_server(
        device_manager, flash_engine, event_bus, target_pool,
        audit=audit, desktop_token=bootstrap,
    )
    try:
        server.start()
        if not server.wait_ready():
            log.error("Web server did not come up on 127.0.0.1:%d in time", server.port)
            return 1
        return _run_desktop_window(webview, server.port, bootstrap, token)
    finally:
        from src.ui.web.server_lifecycle import close_preserving_primary
        close_preserving_primary(server, sys.exc_info()[1])


# pywebview tries GTK first on Linux, but the frozen build only ships Qt.
# scripts/verify_linux_bundle.py checks for QtPy and QtWebEngine.
_FROZEN_LINUX_BACKEND = "qt"


def _preferred_backend(*, platform: str | None = None, frozen: bool | None = None,
                       environ=None) -> str | None:
    """Only frozen Linux builds without PYWEBVIEW_GUI pass the bundled backend to webview.start.
    Return None elsewhere so pywebview reads its own override or chooses the default. Leave the
    environment alone.
    """
    platform = sys.platform if platform is None else platform
    frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    environ = os.environ if environ is None else environ
    if not frozen or not platform.startswith("linux"):
        return None
    if environ.get("PYWEBVIEW_GUI", "").strip():
        return None
    return _FROZEN_LINUX_BACKEND


def _run_desktop_window(webview, port: int, bootstrap: DesktopBootstrap, token: str) -> int:

    url = f"http://127.0.0.1:{port}/desktop-auth?token={quote(token, safe='')}"

    log.info("Opening Cyber Controller desktop window (loopback :%d)", port)
    try:
        webview.create_window(
            "Cyber Controller",
            url,
            width=1280,
            height=820,
            min_size=(900, 600),
        )
        backend = _preferred_backend()
        if backend:
            log.info("Frozen Linux build: using the bundled %s webview backend "
                     "(set PYWEBVIEW_GUI to choose another)", backend)
            webview.start(gui=backend)  # blocks until the window is closed
        else:
            webview.start()  # blocks until the window is closed; pywebview picks the backend
        return 0
    except Exception as exc:  # noqa: BLE001 — the system webview backend failed at RUNTIME
        # The most common Windows cause: the WebView2 runtime isn't installed, so pywebview can import
        # but can't open a window. A --windowed build would otherwise crash here with NO window and NO
        # message ("installs but won't launch"). The loopback server is already up, so instead of dying
        # we open the same UI in the user's default browser. The desktop-auth token in the URL logs the
        # window in, so no password is needed, and we keep the process alive so the server keeps serving.
        log.warning(
            "The native desktop window failed (%s); trying the browser fallback.", exc,
        )
        import webbrowser

        # The failed renderer may already have consumed its token. Issue a new one for the browser's
        # separate cookie store; rotation also invalidates the old URL if it was never consumed.
        token = bootstrap.rotate()
        url = f"http://127.0.0.1:{port}/desktop-auth?token={quote(token, safe='')}"
        if not webbrowser.open(url):
            log.error("The browser fallback could not open; desktop startup did not complete.")
            return 1
        try:
            while True:
                time.sleep(1.0)
        except KeyboardInterrupt:
            pass
        return 0
