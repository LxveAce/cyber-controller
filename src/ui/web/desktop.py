"""Desktop shell for the web UI (GUI-stack pivot).

Runs the hardened Flask + SocketIO app in-process on loopback and renders it in a native
pywebview window — so the reform UI (Ace's approved mockup HTML/CSS) IS the desktop app, with
pixel-for-pixel fidelity the Qt stylesheet path can't reach, while the whole Python core carries
over unchanged.

Security posture (deliberately tighter than ``--ui web``):
  * binds 127.0.0.1 on an ephemeral port — there is NO LAN listener. The window talks to the
    server in-process; nothing off-box can reach it.
  * the existing web auth gate is UNTOUCHED. The shell generates a random one-time credential for
    its own server (unless the operator already set CC_WEB_PASS or saved a password in the app) and
    signs the window in with a one-time token, so the loopback port is not open even to another
    local user.

pywebview is an optional dependency (``pip install pywebview``). If it is missing, or its window
cannot open, this shell says so and returns: the launcher tries the QtWebEngine shell next and
the browser last.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any
from urllib.parse import quote

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.security.desktop_bootstrap import DesktopBootstrap

log = logging.getLogger(__name__)


#: What ``launch_desktop`` returns when the system has no browser engine that can run the
#: workspace. On Windows that is a missing WebView2 runtime.
NO_ENGINE = 3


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
        import webview  # pywebview — optional dependency
    except ImportError:
        log.error(
            "pywebview is not installed — the desktop shell needs it.\n"
            "    pip install pywebview\n"
            "Meanwhile the same UI is available in a browser via:  cyber-controller --ui web"
        )
        return 1

    # Still keep a strong web credential set (so the loopback port is not open even to another local
    # user), but the window does NOT authenticate via credentials-in-URL: a browser refuses relative
    # fetch() from a user:pass@host document, which would break every live update + action. Instead
    # a single-use bootstrap token establishes the session and lands the window on a CLEAN URL.
    bootstrap = DesktopBootstrap.for_shell()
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
        app = getattr(server, "app", None)
        os_work = app.extensions.get("cc_os_work") if app is not None else None
        if os_work is not None:
            return _run_desktop_window(webview, server.port, token, os_work=os_work)
        return _run_desktop_window(webview, server.port, token)
    finally:
        from src.ui.web.server_lifecycle import close_preserving_primary
        close_preserving_primary(server, sys.exc_info()[1])


# The frozen Linux bundle ships pywebview's Qt backend (QtPy + QtWebEngine, checked by
# scripts/verify_linux_bundle.py) and no PyGObject/WebKit2GTK. pywebview itself tries GTK before Qt
# on Linux unless told otherwise, so every frozen desktop launch would first log a failed GTK probe.
_FROZEN_LINUX_BACKEND = "qt"


def _preferred_backend(*, platform: str | None = None, frozen: bool | None = None,
                       environ=None) -> str | None:
    """Backend to pass to ``webview.start(gui=...)``, or None to leave the choice to pywebview.

    Only a frozen Linux build with no explicit ``PYWEBVIEW_GUI`` names the bundled backend
    outright. An explicit ``PYWEBVIEW_GUI`` (pywebview's own override) is left for pywebview to
    read; source installs, Windows and macOS keep pywebview's selection. Nothing is written to the
    environment.
    """
    platform = sys.platform if platform is None else platform
    frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    environ = os.environ if environ is None else environ
    if not frozen or not platform.startswith("linux"):
        return None
    if environ.get("PYWEBVIEW_GUI", "").strip():
        return None
    return _FROZEN_LINUX_BACKEND


def _run_desktop_window(webview, port: int, token: str, *, os_work=None) -> int:
    """Open the window and block until it is closed.

    A backend that cannot start raises, and a renderer that cannot run the workspace returns
    ``NO_ENGINE``. Either way the caller moves on to the next shell: this one opens no browser of
    its own.
    """
    backend = _preferred_backend()
    if backend:
        log.info("Frozen Linux build: using the bundled %s webview backend "
                 "(set PYWEBVIEW_GUI to choose another)", backend)
    # The same initialisation webview.start() performs. Doing it first tells us which renderer
    # pywebview picked and how large the screen is, before any window exists.
    gui = webview.initialize(backend)
    if gui.renderer == "mshtml":
        if os.environ.get("PYWEBVIEW_GUI", "").strip().lower() == "mshtml":
            log.warning("PYWEBVIEW_GUI=mshtml selected the Internet Explorer engine, which cannot "
                        "show the workspace.")
        else:
            log.warning("The WebView2 runtime is not installed, so the system webview cannot show "
                        "the workspace.")
        return NO_ENGINE

    from src.ui.qt.screen import adaptive_launch_size, adaptive_minimum_size
    screen = gui.get_screens()[0]
    min_width, min_height = adaptive_minimum_size(screen.width, screen.height)
    width, height = adaptive_launch_size(screen.width, screen.height, want_h=820)
    # pywebview cancels every download unless told otherwise, so exports saved nothing.
    webview.settings["ALLOW_DOWNLOADS"] = True

    # /desktop-auth consumes the one-time token, sets the session cookie, and 302s to /reform (clean
    # URL). No credentials ever ride in the address, so fetch()/WebSocket work in the window.
    url = f"http://127.0.0.1:{port}/desktop-auth?token={quote(token, safe='')}"

    log.info("Opening Cyber Controller desktop window (loopback :%d)", port)
    window = webview.create_window(
        "Cyber Controller",
        url,
        width=max(width, min_width),
        height=max(height, min_height),
        min_size=(min_width, min_height),
    )
    if os_work is not None and window is not None:
        def while_writing():
            active = os_work.active_writes()
            if not active:
                os_work.begin_close()
                return True
            named = ", ".join(active)
            log.warning("Desktop close held while OS image is writing to %s", named)
            window.create_confirmation_dialog(
                "OS image write in progress",
                f"Writing an OS image to {named}. Keep this window open until the write and "
                "read-back end. Ending the app now would leave the drive incomplete; "
                "it must be written again.")
            return False

        window.events.closing += while_writing
    if backend:
        webview.start(gui=backend)  # blocks until the window is closed
    else:
        webview.start()  # blocks until the window is closed; pywebview picks the backend
    return 0
