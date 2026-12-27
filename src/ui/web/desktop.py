"""Show the Flask and SocketIO workspace in a native pywebview window.

The server runs in this process on a free port by default at 127.0.0.1 only. Other local users can
reach it, so web authentication still applies. The shell uses a random one-time credential
unless CC_WEB_PASS or a saved password is set. A single-use token signs the window in.

If the optional pywebview package is missing or the window fails to open, report it and return.
The launcher tries QtWebEngine next, then a browser.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any, Callable
from urllib.parse import quote

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.security.desktop_bootstrap import DesktopBootstrap
from src.ui.web import desktop_engine

log = logging.getLogger(__name__)


#: A missing WebView2 runtime on Windows leaves the workspace without a usable renderer.
NO_ENGINE = 3


def launch_desktop(
    device_manager: DeviceManager,
    flash_engine: FlashEngine,
    event_bus: EventBus,
    target_pool: TargetPool,
    *,
    audit: Any = None,
    port: int = 0,
    on_decline: Callable[[str], None] | None = None,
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

    def serve(gui, backend):
        # Other local users can reach the loopback port, so it still needs authentication.
        # Browsers reject relative fetches from URLs containing a username and password.
        # The window trades a single-use token for a session cookie at /desktop-auth.
        bootstrap = DesktopBootstrap.for_shell()
        token = bootstrap.rotate()
        from src.ui.web.app import create_desktop_server

        server = create_desktop_server(
            device_manager, flash_engine, event_bus, target_pool,
            audit=audit, port=port, desktop_token=bootstrap, workspace_host="webview",
        )
        try:
            server.start()
            if not server.wait_ready():
                log.error("Web server did not come up on 127.0.0.1:%d in time", server.port)
                return 1
            app = getattr(server, "app", None)
            close_hold = app.extensions.get("cc_close_hold") if app is not None else None
            if close_hold is not None:
                return _run_desktop_window(webview, gui, backend, server.port, token,
                                           close_hold=close_hold)
            return _run_desktop_window(webview, gui, backend, server.port, token)
        finally:
            from src.ui.web.server_lifecycle import close_preserving_primary
            close_preserving_primary(server, sys.exc_info()[1])

    return _with_backend(webview, serve, on_decline)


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


def _with_backend(webview, run, on_decline=None):
    backend = _preferred_backend()
    if backend:
        log.info("Frozen Linux build: using the bundled %s webview backend "
                 "(set PYWEBVIEW_GUI to choose another)", backend)
    with desktop_engine.qt_flags() as prior:
        gui = webview.initialize(backend)
        if gui.renderer in ("qtwebengine", "qtwebkit", "qt"):
            desktop_engine.restore_override(prior)
            if gui.renderer == "qtwebkit":
                reason = "Qt WebKit cannot display the workspace."
            else:
                reason = desktop_engine.probe_qt(getattr(gui, "_app", None)).reason
            if reason:
                if on_decline:
                    on_decline(reason)
                return desktop_engine.UNSUPPORTED_QT
            try:
                code = run(gui, backend)
            except Exception:
                if on_decline:
                    on_decline("Qt could not open the desktop window.")
                raise
            if code and on_decline:
                on_decline("Qt could not open the desktop window.")
            return code
    if gui.renderer == "mshtml":
        if os.environ.get("PYWEBVIEW_GUI", "").strip().lower() == "mshtml":
            log.warning("PYWEBVIEW_GUI=mshtml selected the Internet Explorer engine, which cannot "
                        "show the workspace.")
        else:
            log.warning("The WebView2 runtime is not installed, so the system webview cannot show "
                        "the workspace.")
        return NO_ENGINE

    return run(gui, backend)


def _run_desktop_window(webview, gui, backend, port: int, token: str, *, close_hold=None) -> int:
    from src.ui.qtshell.screen import adaptive_launch_size, adaptive_minimum_size
    screen = gui.get_screens()[0]
    min_width, min_height = adaptive_minimum_size(screen.width, screen.height)
    width, height = adaptive_launch_size(screen.width, screen.height, want_h=820)
    # pywebview cancels downloads by default, including exports.
    webview.settings["ALLOW_DOWNLOADS"] = True

    url = f"http://127.0.0.1:{port}/desktop-auth?token={quote(token, safe='')}"

    log.info("Opening Cyber Controller desktop window (loopback :%d)", port)
    window = webview.create_window(
        "Cyber Controller",
        url,
        width=max(width, min_width),
        height=max(height, min_height),
        min_size=(min_width, min_height),
    )
    if close_hold is not None and window is not None:
        window.events.closing += lambda: close_hold.request().may_close
        close_hold.on_safe(window.destroy)
    # start() looks the backend up again. Give it the exact module we qualified.
    initialize = webview.initialize

    def selected(*args, **kwargs):
        webview.initialize = initialize
        return gui

    webview.initialize = selected
    try:
        if backend:
            webview.start(gui=backend)
        else:
            webview.start()
    finally:
        webview.initialize = initialize
    return 0
