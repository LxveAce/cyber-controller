"""Run the web workspace in a PyQt QMainWindow with a QWebEngineView.

Like desktop.py, bind only to 127.0.0.1 on an ephemeral port and keep web authentication. A
single-use token opens a session without credentials in the URL so relative fetch() and
WebSocket work. Open external web links in the system browser to keep the app in view, refuse
other external schemes and use a native Save dialog for downloads.

Limit Chromium services and renderers without changing security settings. Fit both launch and
minimum sizes to small screens. PyQtWebEngine bundles Chromium and its ARM wheels are unreliable
on Raspberry Pi, where pywebview or --ui web remain the alternatives. Report a missing optional
dependency and point to the other UIs.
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
_WEB_SCHEMES = ("http", "https")
#: The incident report downloads through a blob URL inside the window.
_PAGE_SCHEMES = ("blob",)

# Limit background services and renderer processes without changing Chromium's security settings.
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
    """Close the window on Ctrl+C, SIGTERM or Ctrl+Break so the server can drain. By default
    SIGTERM and Ctrl+Break end the process immediately.

    Qt runs outside the interpreter, so pending Python handlers could wait until the window
    closes. *start_pump* calls into Python a few times a second and returns the timer's stop
    function. Restore the previous handlers on exit. Only the main thread can set handlers, so
    other threads run without handlers or a timer.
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
                if handler is not None:  # Python cannot restore a handler installed outside it.
                    signal.signal(signum, handler)


def start_signal_pump(timer_class) -> Callable[[], None]:
    """Start the timer :func:`quit_on_termination` needs, from Qt's ``QTimer`` class."""
    timer = timer_class()
    timer.timeout.connect(lambda: None)  # Give Python a chance to run signal handlers.
    timer.start(_SIGNAL_PUMP_MS)
    return timer.stop


def opens_outside(scheme: str, host: str) -> bool:
    """Hand only web URLs with a host to the system. Opening file: or smb: could contact a remote
    share, and other schemes could launch programs.
    """
    return scheme.lower() in _WEB_SCHEMES and bool(host)


def stays_in_window(scheme: str, host: str) -> bool:
    """Whether the window follows a link itself: one of the app's own pages, or a scheme the page
    needs. Any other link is decided by :func:`opens_outside`, whether or not it names a host."""
    scheme = scheme.lower()
    return scheme in _WEB_SCHEMES and host in _LOCAL_HOSTS or scheme in _PAGE_SCHEMES


def shell_page_class(page_class, open_url: Callable[[Any], Any]):
    """Build a QWebEnginePage that keeps links accepted by stays_in_window. For other links and the
    first URL of a new window, call open_url only if opens_outside allows it.
    """

    def hand_out(qurl) -> None:
        if opens_outside(qurl.scheme(), qurl.host()):
            open_url(qurl)
        else:
            log.warning("A link to %s was not opened.", qurl.scheme())

    class NewWindowPage(page_class):
        """Hand off or refuse the first URL before loading anything, then discard the page."""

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
            # Some Qt builds only report the URL via urlChanged.
            # Hand it to the browser once, whichever callback runs first.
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
    # QtWebEngine reads these flags at startup. Keep any flags the user supplied.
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

    # Other local users can reach the loopback port, so it still needs authentication.
    # Chromium rejects relative fetches from URLs containing a username and password.
    bootstrap = DesktopBootstrap.for_shell()
    token = bootstrap.rotate()
    from src.ui.web.app import create_desktop_server

    server = create_desktop_server(
        device_manager, flash_engine, event_bus, target_pool,
        audit=audit, desktop_token=bootstrap, workspace_host="qtwebengine",
    )
    try:
        server.start()
        if not server.wait_ready():
            log.error("Web server did not come up on 127.0.0.1:%d in time", server.port)
            return 1
        port = server.port

        # /desktop-auth trades the single-use token for a cookie and redirects to /reform.
        url = f"http://127.0.0.1:{port}/desktop-auth?token={quote(token, safe='')}"

        # Open external links in the browser so the app stays on its loopback origin.
        _ShellPage = shell_page_class(QWebEnginePage, QDesktopServices.openUrl)

        # Qt reads the DPI and shared OpenGL settings when QApplication starts.
        # Direct desktop launches skip the launcher that sets them for Linux and ARM.
        from src.ui.qtshell.screen import enable_high_dpi
        enable_high_dpi()
        app = QApplication.instance() or QApplication([])
        # QSettings uses these names to find the saved window geometry.
        app.setOrganizationName("LxveAce")
        app.setApplicationName("CyberController")

        _qsettings = QSettings()
        window = close_window_class(QMainWindow, _qsettings, None)()
        window.setWindowTitle("Cyber Controller")
        try:
            from src.ui.qtshell.cc_icon import create_cc_icon
            window.setWindowIcon(create_cc_icon())
        except Exception:  # noqa: BLE001 — an icon is cosmetic; never block launch on it
            pass

        view = QWebEngineView(window)
        view.setPage(_ShellPage(view))

        # Without a system tray, notify() has nowhere to show a message.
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

        # A browser file input hides the path and would have to upload the whole file.
        # Only the loopback desktop gets native pickers. Browser users enter paths by hand.
        from src.ui.qtshell.plain_text import escaped
        from src.ui.web.native_bridge import (
            folder_picker_start,
            folder_picker_title,
            open_picker_spec,
            picked_folder,
        )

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
            def pickFolder(self, kind: str, current: str) -> str:  # noqa: N802 (JS-facing camelCase)
                """Open an OS folder dialog for *kind* and return the chosen folder ('' if
                cancelled). It starts in *current*, the folder the page's field holds, when that
                is a folder of this computer."""
                path = QFileDialog.getExistingDirectory(
                    window, folder_picker_title(kind), folder_picker_start(current))
                return picked_folder(path)

            @pyqtSlot(str, str, result=str)
            def pickSave(self, title: str, suggested: str) -> str:  # noqa: N802 (JS-facing camelCase)
                """Open an OS save-file dialog and return the chosen path ('' if cancelled)."""
                path, _ = QFileDialog.getSaveFileName(window, title or "Save file", suggested or "")
                return path or ""

            @pyqtSlot(str, str)
            def notify(self, title: str, body: str) -> None:
                """Show completion events from reform.js if a tray is available. reform.js never
                sends the recovered PASSWORD here, only the network name. Escape the name
                outside Windows and macOS because the desktop service may treat it as markup.
                """
                if _tray is not None:
                    if sys.platform not in ("win32", "darwin"):
                        body = escaped(body)
                    _tray.showMessage(title or "Cyber Controller", body or "",
                                      QSystemTrayIcon.Information, 5000)

        _bridge = _NativeBridge(window)
        _channel = QWebChannel(view.page())
        _channel.registerObject("ccbridge_native", _bridge)
        view.page().setWebChannel(_channel)

        # Inject Qt's bridge at DocumentReady, when window exists. The page waits
        # for ccbridge-ready before showing Browse.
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

        def _on_download(item) -> None:
            suggested = item.path() or getattr(item, "downloadFileName", lambda: "")() or ""
            path, _ = QFileDialog.getSaveFileName(window, "Save file", suggested)
            if path:
                item.setPath(path)
                item.accept()
            else:
                item.cancel()

        view.page().profile().downloadRequested.connect(_on_download)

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

        # A fixed minimum can put controls off screen on an 800x480 panel.
        from src.ui.qtshell.screen import adaptive_launch_size, adaptive_minimum_size
        _geo = app.primaryScreen().availableGeometry()
        _min_w, _min_h = adaptive_minimum_size(_geo.width(), _geo.height())
        _lw, _lh = adaptive_launch_size(_geo.width(), _geo.height())
        window.setMinimumSize(_min_w, _min_h)
        _saved_geo = _qsettings.value("window/geometry")
        if _saved_geo is None or not window.restoreGeometry(_saved_geo):
            window.resize(_lw, _lh)

        # Use app shortcuts so the window needs no menu bar.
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
        # A pending window close mustn't swallow a service stop.
        with quit_on_termination(lambda: quit_for_signal(app),
                                 lambda: start_signal_pump(QTimer)):
            return app.exec_()

    finally:
        from src.ui.web.server_lifecycle import close_preserving_primary
        close_preserving_primary(server, sys.exc_info()[1])
