"""Qualify Qt on a private document before creating a desktop runtime."""
from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

MIN_CHROMIUM = 88
UNSUPPORTED_QT = 4
_FLAGS = "QTWEBENGINE_CHROMIUM_FLAGS"
_REQUIRED = ("CSSPseudoIs", "CSSPseudoWhere", "InertAttribute", "CSSAspectRatioProperty",
             "ForcedColors")
_BLINK = "--enable-blink-features=" + ",".join(_REQUIRED)
_LEAN = (
    "--disable-features=Translate,MediaRouter,DialMediaRouteProvider,OptimizationHints,AcceptCHFrame "
    "--disable-background-networking --disable-component-update --disable-domain-reliability "
    "--disable-sync --disable-breakpad --renderer-process-limit=1"
)


@dataclass(frozen=True)
class EngineFacts:
    major: int | None
    selectors: bool
    inert: bool
    aspect: bool
    forced: bool


@dataclass(frozen=True)
class ProbeResult:
    facts: EngineFacts | None
    reason: str | None


@contextmanager
def qt_flags(*, lean=False):
    """Capture even an empty override before importing a backend that can append flags."""
    prior = os.environ.get(_FLAGS)
    if prior is None:
        os.environ[_FLAGS] = f"{_LEAN} {_BLINK}" if lean else _BLINK
    try:
        yield prior
    finally:
        if prior is None:
            os.environ.pop(_FLAGS, None)
        else:
            os.environ[_FLAGS] = prior


def restore_override(prior):
    if prior is not None and os.environ.get(_FLAGS) != prior:
        os.environ[_FLAGS] = prior


def application(qapp):
    app = qapp.instance()
    if app is None:
        from src.ui.qtshell.screen import enable_high_dpi
        enable_high_dpi()
        # With empty argv Qt consumes the first Chromium switch as the program name.
        app = qapp([sys.argv[0] if sys.argv and sys.argv[0] else "cyber-controller"])
    return app


def _switch_error():
    flags = os.environ.get(_FLAGS)
    if flags is None:
        return None
    switches = {}
    for word in flags.split():
        name, _, values = word.partition("=")
        switches[name] = values.split(",")
    enabled = switches.get("--enable-blink-features", ())
    disabled = switches.get("--disable-blink-features", ())
    for feature in _REQUIRED:
        if feature not in enabled or feature in disabled:
            return (f"{_FLAGS} does not enable {feature}. Remove {_FLAGS} and restart "
                    "or run Cyber Controller with --ui web.")
    return None


_SCRIPT = """
(function () {
    function matches(selector) {
        try { return document.body.matches(selector); } catch (e) { return false; }
    }
    const button = document.querySelector('button');
    button.focus();
    const focused = document.activeElement === button;
    button.blur();
    button.inert = true;
    button.focus();
    return {
        ua: navigator.userAgent,
        is: matches(':is(body)'), where: matches(':where(body)'),
        inert: button.hasAttribute('inert') && button.inert === true,
        focus: focused && document.activeElement !== button,
        aspect: CSS.supports('aspect-ratio', '1 / 1'),
        forced: matchMedia('(forced-colors: active), (forced-colors: none)').matches,
        own: typeof Object.hasOwn === 'function',
        modal: CSS.supports('selector(:modal)'),
        clone: typeof structuredClone === 'function',
        at: typeof Array.prototype.at === 'function'
    };
})()
"""
_CHECKS = {"is": ":is", "where": ":where", "inert": "inert", "focus": "inert focus blocking",
           "aspect": "aspect-ratio", "forced": "forced-colors", "own": "Object.hasOwn",
           "modal": ":modal", "clone": "structuredClone", "at": "Array.at"}


def _evaluate(value, minimum):
    if not isinstance(value, dict) or not isinstance(value.get("ua"), str):
        return ProbeResult(None, "The Qt renderer returned an invalid answer.")
    match = re.search(r"\b(?:Chrome|Chromium)/([0-9]{1,4})\.", value["ua"])
    if not match:
        return ProbeResult(None, "Qt did not report a known Chromium version.")
    major = int(match[1])
    if major < minimum:
        return ProbeResult(None, f"Qt uses Chromium {major}. The workspace needs Chromium "
                           f"{minimum} or later.")
    if any(type(value.get(key)) is not bool for key in _CHECKS):
        return ProbeResult(None, "The Qt renderer returned an invalid answer.")
    facts = EngineFacts(major, value["is"] and value["where"], value["inert"] and value["focus"],
                        value["aspect"], value["forced"])
    missing = next((label for key, label in _CHECKS.items() if not value[key]), None)
    return ProbeResult(facts, f"Qt lacks support for {missing}." if missing else None)


def _qt_types(app):
    if type(app).__module__.startswith("PyQt5."):
        from PyQt5 import QtCore, QtWebEngineWidgets
    else:
        from qtpy import QtCore, QtWebEngineWidgets
    return QtCore, QtWebEngineWidgets


_TIMEOUT = ProbeResult(None, "The Qt renderer check timed out after four seconds.")


_CHECK_FAILED = ProbeResult(None, "The Qt renderer check did not finish correctly.")
_CHILD_TIMEOUT = ProbeResult(None, "The Qt renderer check timed out. The limit is ten seconds.")


def run_probe(binding: str) -> int:
    """Run only in the disposable copy of the app. Never start a server or show a window."""
    try:
        # WebEngine must be imported before a new application is constructed.
        if binding == "pyqt5":
            from PyQt5 import QtWebEngineWidgets, QtWidgets
        else:
            from qtpy import QtWebEngineWidgets, QtWidgets
        if not hasattr(QtWebEngineWidgets, "QWebEnginePage"):
            return 1
        result = _probe_page(application(QtWidgets.QApplication))
        reply = result.reason or f"qt:{result.facts.major}"
        os.write(1, reply.encode("ascii"))
        return 0
    except Exception:
        return 1


def _answer(data: bytes) -> ProbeResult:
    # Only the measured version and fixed diagnostics may cross into launcher notices.
    match = re.fullmatch(rb"qt:([0-9]{1,4})", data)
    if match and int(match[1]) >= MIN_CHROMIUM:
        return ProbeResult(EngineFacts(int(match[1]), True, True, True, True), None)
    old = re.fullmatch(rb"Qt uses Chromium ([0-9]{1,4})\. The workspace needs Chromium "
                       + str(MIN_CHROMIUM).encode() + rb" or later\.", data)
    if old and int(old[1]) < MIN_CHROMIUM:
        return _evaluate({"ua": f"Chrome/{int(old[1])}.0"}, MIN_CHROMIUM)
    reasons = (
        _TIMEOUT.reason, "Qt did not report a known Chromium version.",
        "The Qt renderer returned an invalid answer.", "Qt could not load its local test page.",
        "Qt could not run its renderer check.", "Qt could not start its renderer check.",
        "The Qt renderer stopped during startup.",
        *(f"Qt lacks support for {label}." for label in _CHECKS.values()),
    )
    for reason in reasons:
        if data == reason.encode("ascii"):
            return ProbeResult(None, reason)
    return _CHECK_FAILED


def probe_qt(binding: str) -> ProbeResult:
    """Bound native construction, rendering and teardown together, even if Qt stops pumping events."""
    if not sys.platform.startswith("linux"):
        return ProbeResult(None, None)
    reason = _switch_error()
    if reason:
        return ProbeResult(None, reason)
    deadline = monotonic() + 10
    command = [sys.executable]
    cwd = None
    if not getattr(sys, "frozen", False):
        command.extend(["-m", "src.app"])
        cwd = Path(__file__).resolve().parents[3]
    command.extend(["--_probe-qt", binding])
    # A second copy of the packaged app must not display its own splash.
    env = dict(os.environ, PYINSTALLER_SUPPRESS_SPLASH_SCREEN="1")
    try:
        child = subprocess.Popen(command, cwd=cwd, env=env, start_new_session=True,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL)
        with child.stdout:
            try:
                # Leave time to reap the process without extending the deadline.
                code = child.wait(timeout=max(0, deadline - monotonic() - 0.25))
            finally:
                # A crashed parent can leave Chromium helpers holding the pipe open.
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                if child.returncode is None:
                    child.wait(timeout=max(0, deadline - monotonic()))
            if monotonic() >= deadline:
                return _CHILD_TIMEOUT
            if code:
                return _CHECK_FAILED
            os.set_blocking(child.stdout.fileno(), False)
            return _answer(child.stdout.read(256) or b"")
    except subprocess.TimeoutExpired:
        return _CHILD_TIMEOUT
    except (OSError, ValueError, subprocess.SubprocessError):
        return _CHECK_FAILED


def _probe_page(app, *, minimum=MIN_CHROMIUM) -> ProbeResult:
    deadline = monotonic() + 4
    reason = _switch_error()
    if reason:
        return ProbeResult(None, reason)
    if app is None:
        return ProbeResult(None, "Qt did not create an application for the renderer check.")
    cleanup = ExitStack()
    callbacks = ExitStack()
    result = None

    def dispose(obj):
        obj.deleteLater()
        app.sendPostedEvents(obj, core.QEvent.DeferredDelete)

    def connect(signal, callback):
        signal.connect(callback)
        callbacks.callback(signal.disconnect, callback)

    def finish(answer):
        nonlocal result
        if result is None:
            result = _TIMEOUT if monotonic() >= deadline else answer
            loop.quit()

    def checked(value):
        if result is None:
            finish(_evaluate(value, minimum))

    def loaded(ok):
        if result is not None:
            return
        if not ok or monotonic() >= deadline:
            finish(ProbeResult(None, "Qt could not load its local test page."))
            return
        try:
            page.runJavaScript(_SCRIPT, checked)
        except Exception:
            finish(ProbeResult(None, "Qt could not run its renderer check."))

    def crashed(*_):
        finish(ProbeResult(None, "The Qt renderer stopped during startup."))

    try:
        core, widgets = _qt_types(app)
        loop = core.QEventLoop()
        timer = core.QTimer()
        timer.setSingleShot(True)
        connect(timer.timeout, lambda: finish(_TIMEOUT))
        callbacks.callback(timer.stop)
        remaining = int((deadline - monotonic()) * 1000)
        if remaining <= 0:
            return _TIMEOUT
        timer.start(remaining)
        # An unnamed profile is off the record. A page needs neither a view nor a listener.
        profile = widgets.QWebEngineProfile()
        cleanup.callback(dispose, profile)
        page = widgets.QWebEnginePage(profile)
        cleanup.callback(dispose, page)
        cleanup.callback(page.triggerAction, page.Stop)
        connect(page.loadFinished, loaded)
        connect(page.renderProcessTerminated, crashed)
        if monotonic() < deadline:
            page.setHtml("<!doctype html><button>Test</button>")
        if result is None and monotonic() < deadline:
            loop.exec_()
        if result is None or monotonic() >= deadline:
            result = _TIMEOUT
    except Exception:
        result = ProbeResult(None, "Qt could not start its renderer check.")
    finally:
        if result is None:
            result = _TIMEOUT
        end = min(deadline + 1, monotonic() + 1)
        try:
            with cleanup:
                callbacks.close()
            if monotonic() > end:
                raise TimeoutError
        except Exception:
            from src.ui.web.server_lifecycle import DesktopCleanupError
            raise DesktopCleanupError(
                "The Qt check could not close safely. Restart Cyber Controller with --ui web."
            ) from None
    return result
