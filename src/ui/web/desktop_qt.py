"""PyQt + QtWebEngine desktop shell for the web UI (owner's choice).

This is "the PyQt app, skinned as the HTML": a native PyQt ``QMainWindow`` whose entire body is a
``QWebEngineView`` rendering the reform mockup's own HTML/CSS/JS. It reuses the whole web stack
unchanged — ``reform.html``/``reform.css``/``reform.js`` + the hardened Flask + SocketIO bridge + the
Python core. Only the window changes: a Qt/Chromium web view instead of pywebview's OS webview.

Native-shell features (so it behaves like a real desktop app, not a bare browser frame):
  * leanness — trims Chromium's background services + caps render processes (owner: responsive, not
    heavy on hardware). No fidelity or security loss.
  * adaptive sizing — the minimum/launch size clamps to the actual screen, so a small cyberdeck panel
    (800x480 / 1024x600) is usable instead of stuck behind a 900-wide floor.
  * window identity — organisation/app name + the CC icon (also the base for QSettings later).
  * external-link + download handling — off-box web links open in the system browser (never
    white-screen the app), a link of any other scheme is refused, and downloads route to a native
    Save dialog.

Security posture is identical to ``desktop.py``: binds 127.0.0.1 on an ephemeral port (no LAN
listener), the web auth gate is untouched, and a single-use bootstrap token establishes the session
on a clean URL (credentials never ride in the address, so relative ``fetch()`` / WebSocket work).

Why this over ``desktop.py`` (pywebview): the owner wants a genuine PyQt application. The trade-off is
weight — QtWebEngine bundles Chromium — most noticeable on the Raspberry-Pi (ARM) target, where
PyQtWebEngine wheels are unreliable; the Pi path stays pywebview / ``--ui web`` until that's validated.

PyQtWebEngine is an optional dependency; if it is missing we say so and point at the other UIs.
"""

from __future__ import annotations

import contextlib
import logging
import os
import signal
import sys
import threading
from typing import Any, Callable
from urllib.parse import quote

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.security.desktop_bootstrap import DesktopBootstrap

log = logging.getLogger(__name__)

_LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
#: The schemes of a link the system is asked to open: a web page, in the browser.
_WEB_SCHEMES = ("http", "https")
#: The schemes besides the app's own pages that the page needs inside the window: a blob: link
#: is how it saves a file it made (the incident report's download).
_PAGE_SCHEMES = ("blob",)

# Chromium flags that trim background/telemetry services and cap the render-process count without
# touching rendering fidelity or the security model. Set BEFORE QtWebEngine initializes; an operator
# override (an existing QTWEBENGINE_CHROMIUM_FLAGS) always wins.
_LEAN_CHROMIUM_FLAGS = (
    "--disable-features=Translate,MediaRouter,DialMediaRouteProvider,OptimizationHints,AcceptCHFrame "
    "--disable-background-networking --disable-component-update --disable-domain-reliability "
    "--disable-sync --disable-breakpad --renderer-process-limit=1"
)


#: How often the Qt loop hands the interpreter a turn so a pending signal handler can run.
_SIGNAL_PUMP_MS = 200


def quit_for_signal(app) -> None:
    """Leave the Qt loop so the server's ordinary bounded teardown can run."""
    app.quit()


@contextlib.contextmanager
def quit_on_termination(quit_app: Callable[[], None], start_pump: Callable[[], Callable[[], None]]):
    """Close the window on Ctrl+C, SIGTERM and Ctrl+Break while the body runs the Qt loop.

    The default action for SIGTERM and Ctrl+Break ends the process on the spot: the local server
    is not closed and nothing is drained. A Python handler alone would not help, because Qt's
    loop runs outside the interpreter and the handler would wait until the window closed.
    *start_pump* starts a timer that calls into Python a few times a second and returns the
    function that stops it. Each tick is the turn a pending handler needs.

    The handlers found on entry are put back on exit. Signal handlers can only be set on the main
    thread: anywhere else the body runs with no handlers and no timer.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = {}
    stop_pump = None
    try:
        for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            signum = getattr(signal, name, None)
            if signum is not None:
                previous[signum] = signal.signal(signum, lambda *_: quit_app())
        stop_pump = start_pump()
        yield
    finally:
        try:
            if stop_pump is not None:
                stop_pump()
        finally:
            for signum, handler in previous.items():
                if handler is not None:  # None: set from outside Python, cannot be put back
                    signal.signal(signum, handler)


def start_signal_pump(timer_class) -> Callable[[], None]:
    """Start the timer :func:`quit_on_termination` needs, from Qt's ``QTimer`` class."""
    timer = timer_class()
    timer.timeout.connect(lambda: None)  # doing nothing in Python is the whole point
    timer.start(_SIGNAL_PUMP_MS)
    return timer.stop


def opens_outside(scheme: str, host: str) -> bool:
    """Whether a link the window does not keep is handed to the system to open.

    Only a web address is. The system opens a ``file:`` or ``smb:`` link to another host by
    reaching the share, and a link with another program's scheme by starting that program.
    """
    return scheme.lower() in _WEB_SCHEMES and bool(host)


def stays_in_window(scheme: str, host: str) -> bool:
    """Whether the window follows a link itself: one of the app's own pages, or a scheme the page
    needs. Any other link is decided by :func:`opens_outside`, whether or not it names a host."""
    scheme = scheme.lower()
    return scheme in _WEB_SCHEMES and host in _LOCAL_HOSTS or scheme in _PAGE_SCHEMES


def shell_page_class(page_class, open_url: Callable[[Any], Any]):
    """The window's page, from Qt's ``QWebEnginePage`` class and the call that opens a link.

    A link that :func:`stays_in_window` stays with the window. Any other link, and the first
    address of a new window, are handed out when :func:`opens_outside` says so and refused
    otherwise.
    """

    def hand_out(qurl) -> None:
        if opens_outside(qurl.scheme(), qurl.host()):
            open_url(qurl)
        else:
            log.warning("A link to %s was not opened.", qurl.scheme())

    class NewWindowPage(page_class):
        """The page a link that asks for a new window is given: its first address is handed out
        or refused before any load of it begins, and the page is dropped."""

        taken = False

        def acceptNavigationRequest(self, qurl, nav_type, is_main_frame):  # noqa: N802 (Qt override)
            self.take(qurl)
            return False

        def take(self, qurl) -> None:
            if not self.taken:
                self.taken = True
                hand_out(qurl)
                self.deleteLater()

    class ShellPage(page_class):
        def acceptNavigationRequest(self, qurl, nav_type, is_main_frame):  # noqa: N802 (Qt override)
            if is_main_frame and not stays_in_window(qurl.scheme(), qurl.host()):
                hand_out(qurl)
                return False
            return super().acceptNavigationRequest(qurl, nav_type, is_main_frame)

        def createWindow(self, _wtype):  # noqa: N802 (Qt override)
            page = NewWindowPage(self)
            # Qt asks the new page before it loads; urlChanged is kept for a build that tells of
            # the address only as it changes. Whichever comes first hands it out, once.
            page.urlChanged.connect(page.take)
            return page

    return ShellPage


def close_window_class(window_class, settings, close_hold):
    class CloseWindow(window_class):
        hold = close_hold

        def closeEvent(self, event):  # noqa: N802 (Qt override)
            if self.hold is not None and not self.hold.request().may_close:
                event.ignore()
                return
            settings.setValue("window/geometry", self.saveGeometry())
            super().closeEvent(event)

    return CloseWindow


def launch_desktop_qt(
    device_manager: DeviceManager,
    flash_engine: FlashEngine,
    event_bus: EventBus,
    target_pool: TargetPool,
    *,
    audit: Any = None,
) -> int:
    """Run the web UI inside a native PyQt/QtWebEngine window. Returns a process exit code."""
    # Leanness: trim Chromium before QtWebEngine loads. setdefault so an operator override wins.
    os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", _LEAN_CHROMIUM_FLAGS)
    try:
        from PyQt5.QtCore import (
            QFile,
            QIODevice,
            QObject,
            QSettings,
            Qt,
            QTimer,
            QUrl,
            pyqtSlot,
        )
        from PyQt5.QtGui import QDesktopServices, QKeySequence
        from PyQt5.QtWebChannel import QWebChannel
        from PyQt5.QtWebEngineWidgets import (
            QWebEnginePage,
            QWebEngineScript,
            QWebEngineSettings,
            QWebEngineView,
        )
        from PyQt5.QtWidgets import (
            QAction,
            QApplication,
            QFileDialog,
            QMainWindow,
            QMenu,
            QSystemTrayIcon,
        )
    except ImportError:
        log.error(
            "PyQtWebEngine is not installed — the Qt desktop shell needs it.\n"
            "    pip install PyQtWebEngine\n"
            "Meanwhile the same UI is available via:  cyber-controller --ui webview  (pywebview)\n"
            "                                     or:  cyber-controller --ui web      (browser)"
        )
        return 1

    # Strong web credential set so the loopback port is not open even to another local user; the
    # window authenticates via a single-use bootstrap token, NOT credentials-in-URL (Chromium refuses
    # relative fetch() from a user:pass@host document, which would break every live update + action).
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
        port = server.port

        # /desktop-auth consumes the one-time token, sets the session cookie, and 302s to /reform (clean
        # URL). No credentials ever ride in the address, so fetch()/WebSocket work in the window.
        url = f"http://127.0.0.1:{port}/desktop-auth?token={quote(token, safe='')}"

        # Keep the app itself on the loopback origin: an off-box web link (GitHub, Sponsors, docs)
        # opens in the system browser instead of navigating, or white-screening, the app.
        _ShellPage = shell_page_class(QWebEnginePage, QDesktopServices.openUrl)

        # Set the high-DPI + AA_ShareOpenGLContexts attributes BEFORE the QApplication exists (Qt reads them
        # at construction). Needed for QtWebEngine on Linux/Mesa + ARM GPUs; no-ops if the launcher already
        # created the app. When this shell is reached directly via --ui desktop (no launcher), this is the
        # only place they get set.
        from src.ui.qt.screen import enable_high_dpi
        enable_high_dpi()
        app = QApplication.instance() or QApplication([])
        # Window identity — org/app name (also the base any future QSettings key hangs off) + CC icon.
        app.setOrganizationName("LxveAce")
        app.setApplicationName("CyberController")

        # Window geometry persistence: remember size + position across launches via QSettings
        # (keyed off the org/app name set above). Saved on close, restored on next open.
        _qsettings = QSettings()
        window = close_window_class(QMainWindow, _qsettings, None)()
        window.setWindowTitle("Cyber Controller")
        try:
            from src.ui.qt.widgets.cc_icon import create_cc_icon
            window.setWindowIcon(create_cc_icon())
        except Exception:  # noqa: BLE001 — an icon is cosmetic; never block launch on it
            pass

        view = QWebEngineView(window)
        view.setPage(_ShellPage(view))

        # System tray (#19): a guarded tray icon so the app lives in the tray + raises native notices.
        # Guarded on isSystemTrayAvailable() — headless/no-tray environments simply get no tray (and
        # notify() below silently no-ops), never an error.
        _tray = None
        if QSystemTrayIcon.isSystemTrayAvailable():
            _tray = QSystemTrayIcon(window)
            try:
                _tray.setIcon(window.windowIcon())
            except Exception:  # noqa: BLE001 — the tray works without a custom icon
                pass
            _tray.setToolTip("Cyber Controller")
            _tray_menu = QMenu()
            _tray_menu.addAction("Show", window.showNormal)
            _tray_menu.addAction("Quit", window.close)
            _tray.setContextMenu(_tray_menu)
            _tray.activated.connect(
                lambda reason: window.showNormal() if reason == QSystemTrayIcon.Trigger else None
            )
            _tray.show()

        # QWebChannel native file bridge (#14, the linchpin): expose real OS file dialogs to the reform
        # UI so flash-by-path / wordlist / OS-image / capture selection use a QFileDialog (true absolute
        # path) instead of the browser <input type=file> (fakepath + multi-GB upload). Loopback-desktop
        # only; on the web build window.ccbridge is undefined and reform.js falls back to manual input.
        from src.ui.qt.plain_text import escaped
        from src.ui.web.native_bridge import open_picker_spec

        class _NativeBridge(QObject):
            """Registered on the web channel as ``ccbridge_native``; its slots open native dialogs."""

            @pyqtSlot(str, result=str)
            def pick(self, kind: str) -> str:
                """Open an OS open-file dialog for *kind* and return the chosen absolute path ('' if
                cancelled). Modal on the Qt main thread (the channel delivers slot calls here)."""
                title, file_filter = open_picker_spec(kind)
                path, _ = QFileDialog.getOpenFileName(window, title, "", file_filter)
                return path or ""

            @pyqtSlot(str, str, result=str)
            def pickSave(self, title: str, suggested: str) -> str:  # noqa: N802 (JS-facing camelCase)
                """Open an OS save-file dialog and return the chosen path ('' if cancelled)."""
                path, _ = QFileDialog.getSaveFileName(window, title or "Save file", suggested or "")
                return path or ""

            @pyqtSlot(str, str)
            def notify(self, title: str, body: str) -> None:
                """Raise a native tray notification (#19) for a finished op — flash done, key recovered,
                macro finished. Called from reform.js on the relevant socket events. No-ops without a
                tray. reform.js never sends the recovered PASSWORD here, only the network name.

                Off Windows and macOS the tray hands the body to the desktop's notification
                service, which may read it as markup, so a network's name is escaped there."""
                if _tray is not None:
                    if sys.platform not in ("win32", "darwin"):
                        body = escaped(body)
                    _tray.showMessage(title or "Cyber Controller", body or "",
                                      QSystemTrayIcon.Information, 5000)

        _bridge = _NativeBridge(window)
        _channel = QWebChannel(view.page())
        _channel.registerObject("ccbridge_native", _bridge)
        view.page().setWebChannel(_channel)

        # Inject qwebchannel.js (shipped as a Qt resource) + a tiny bootstrap that publishes
        # window.ccbridge, so the page can call the native pickers. DocumentReady = window exists; the
        # bridge is ready well before any user click. Fires 'ccbridge-ready' so the UI reveals Browse.
        def _read_qrc(qrc_path: str) -> str:
            f = QFile(qrc_path)
            if f.open(QIODevice.ReadOnly):
                try:
                    return bytes(f.readAll()).decode("utf-8")
                finally:
                    f.close()
            return ""

        _qwc_js = _read_qrc(":/qtwebchannel/qwebchannel.js")
        if _qwc_js:
            _boot = _qwc_js + (
                "\nnew QWebChannel(qt.webChannelTransport, function(channel){"
                "window.ccbridge = channel.objects.ccbridge_native;"
                "window.dispatchEvent(new Event('ccbridge-ready'));});\n"
            )
            _script = QWebEngineScript()
            _script.setName("cc-webchannel-bootstrap")
            _script.setSourceCode(_boot)
            _script.setInjectionPoint(QWebEngineScript.DocumentReady)
            _script.setWorldId(QWebEngineScript.MainWorld)
            _script.setRunsOnSubFrames(False)
            view.page().profile().scripts().insert(_script)
        else:
            log.warning("qwebchannel.js resource missing — native file bridge off (web fallback used)")

        # Downloads: route any download the page triggers to a native Save dialog.
        def _on_download(item) -> None:
            suggested = item.path() or getattr(item, "downloadFileName", lambda: "")() or ""
            path, _ = QFileDialog.getSaveFileName(window, "Save file", suggested)
            if path:
                item.setPath(path)
                item.accept()
            else:
                item.cancel()

        view.page().profile().downloadRequested.connect(_on_download)

        # Settings hardening (leanness + attack-surface): disable engine features the reform UI never uses.
        _settings = view.settings()
        for _name, _on in (
            ("PluginsEnabled", False),
            ("WebGLEnabled", False),
            ("ScreenCaptureEnabled", False),
            ("FullScreenSupportEnabled", False),
            ("HyperlinkAuditingEnabled", False),
            ("DnsPrefetchEnabled", False),
            ("PdfViewerEnabled", False),
        ):
            _attr = getattr(QWebEngineSettings, _name, None)
            if _attr is not None:
                _settings.setAttribute(_attr, _on)

        view.load(QUrl(url))
        window.setCentralWidget(view)

        # Adaptive sizing: clamp the minimum + launch size to the real screen so a small cyberdeck
        # panel is usable (the old hardcoded 900-wide minimum made an 800x480 / 1024x600 deck unusable).
        from src.ui.qt.screen import adaptive_launch_size, adaptive_minimum_size
        _geo = app.primaryScreen().availableGeometry()
        _min_w, _min_h = adaptive_minimum_size(_geo.width(), _geo.height())
        _lw, _lh = adaptive_launch_size(_geo.width(), _geo.height())
        window.setMinimumSize(_min_w, _min_h)
        _saved_geo = _qsettings.value("window/geometry")
        if _saved_geo is None or not window.restoreGeometry(_saved_geo):
            window.resize(_lw, _lh)   # first run, or a stale/invalid saved geometry -> adaptive default

        # Native keyboard shortcuts — app-level QActions, NO visible menu bar (keep the exact
        # chromeless HTML look). Zoom / reload / fullscreen / quit: the desktop reflexes the mockup lacks.
        def _shortcut(seq, fn):
            act = QAction(window)
            act.setShortcut(QKeySequence(seq))
            act.setShortcutContext(Qt.ApplicationShortcut)
            act.triggered.connect(fn)
            window.addAction(act)

        def _zoom(delta):
            view.setZoomFactor(max(0.5, min(3.0, round(view.zoomFactor() + delta, 2))))

        _shortcut("Ctrl+Q", window.close)
        _shortcut("Ctrl++", lambda: _zoom(0.1))
        _shortcut("Ctrl+=", lambda: _zoom(0.1))
        _shortcut("Ctrl+-", lambda: _zoom(-0.1))
        _shortcut("Ctrl+0", lambda: view.setZoomFactor(1.0))
        _shortcut("F5", view.reload)
        _shortcut("F11", lambda: window.showNormal() if window.isFullScreen() else window.showFullScreen())

        close_hold = server.app.extensions.get("cc_close_hold")
        window.hold = close_hold
        if close_hold is not None:
            from PyQt5.QtCore import pyqtSignal

            class _CloseSignal(QObject):
                ready = pyqtSignal()

            _close_signal = _CloseSignal(window)
            _close_signal.ready.connect(window.close)
            close_hold.on_safe(_close_signal.ready.emit)

        window.show()
        log.info("Opening Cyber Controller PyQt/QtWebEngine window (loopback :%d)", port)
        # A signal ends the loop directly; a held person's close must not swallow service stop.
        with quit_on_termination(lambda: quit_for_signal(app),
                                 lambda: start_signal_pump(QTimer)):
            return app.exec_()

    finally:
        from src.ui.web.server_lifecycle import close_preserving_primary
        close_preserving_primary(server, sys.exc_info()[1])
