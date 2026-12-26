"""Qualify Qt on a private document before creating a desktop runtime."""
from __future__ import annotations

import os
import re
import sys
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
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


def probe_qt(app, *, minimum=MIN_CHROMIUM) -> ProbeResult:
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
