"""Desktop launch must qualify the renderer before creating a local server."""
import os
import sys
from types import SimpleNamespace

import pytest
from webview_double import fake_webview

from src.ui.web import app as webapp
from src.ui.web import desktop

FLAGS = "QTWEBENGINE_CHROMIUM_FLAGS"
ARGS = (None,) * 4


def test_qt_override_missing_features_cannot_bind(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    view = fake_webview(renderer="qtwebengine")
    monkeypatch.setitem(sys.modules, "webview", view)
    monkeypatch.setenv(FLAGS, "")
    monkeypatch.setattr(webapp, "create_desktop_server",
                        lambda *a, **kw: pytest.fail("bound before checking Qt"))
    assert desktop.launch_desktop(*ARGS) == 4
    assert os.environ[FLAGS] == ""
    assert not view.windows


def answer(major=88, **changes):
    return dict({"ua": f"QtWebEngine/5.15 Chrome/{major}.0.0.0", "is": True, "where": True,
                 "inert": True, "focus": True, "aspect": True, "forced": True,
                 "own": True, "modal": True, "clone": True, "at": True}, **changes)


@pytest.fixture
def renderer(monkeypatch):
    from src.ui.web import desktop_engine as engine

    events = []
    state = SimpleNamespace(now=0, answer=answer(), mode="", events=events)
    monkeypatch.setattr(engine, "monotonic", lambda: state.now)
    monkeypatch.delenv(FLAGS, raising=False)

    class Signal:
        def connect(self, callback):
            self.call = callback

        def disconnect(self, callback):
            assert self.call == callback
            self.call = None

    class Loop:
        def exec_(self):
            state.now = 4
            state.timer.timeout.call()

        def quit(self):
            events.append("quit")

    class Timer:
        def __init__(self):
            self.timeout = Signal()
            state.timer = self

        def setSingleShot(self, single):
            assert single

        def start(self, ms):
            events.append(("timer", ms))

        def stop(self):
            events.append("cancel")

    class Profile:
        def deleteLater(self):
            events.append("profile")

    class Page:
        Stop = 2

        def __init__(self, profile):
            assert isinstance(profile, Profile)
            self.loadFinished = Signal()
            self.renderProcessTerminated = Signal()
            state.page = self

        def setHtml(self, html):
            events.append("load")
            assert "http" not in html
            if state.mode == "crash":
                self.renderProcessTerminated.call(1, 2)
            elif state.mode != "hang":
                self.loadFinished.call(state.mode != "load failure")

        def runJavaScript(self, code, callback):
            events.append("script")
            state.script = code
            state.late = callback
            if state.mode == "late":
                state.now = 4.1
            if state.mode != "no script":
                callback(state.answer)

        def triggerAction(self, action):
            assert action == self.Stop
            events.append("stop")
            if state.mode == "cleanup error":
                raise RuntimeError("private-cleanup-sentinel")

        def deleteLater(self):
            events.append("page")
            if state.mode == "slow cleanup":
                state.now += 1.1

    def flush(obj, event):
        assert event == 52

    state.app = SimpleNamespace(sendPostedEvents=flush)
    core = SimpleNamespace(QEventLoop=Loop, QTimer=Timer, QEvent=SimpleNamespace(DeferredDelete=52))
    widgets = SimpleNamespace(QWebEngineProfile=Profile, QWebEnginePage=Page)
    monkeypatch.setattr(engine, "_qt_types", lambda app: (core, widgets))
    monkeypatch.setattr(engine, "probe_qt", lambda api: engine._probe_page(state.app))
    return state


@pytest.mark.parametrize("version, reason", [(83, "83"), (87, "87"), (None, "version"),
                                            (88, None), (150, None)])
def test_version_before_features(renderer, version, reason):
    from src.ui.web import desktop_engine as engine

    renderer.answer = answer(version, own=not reason)
    result = engine._probe_page(renderer.app)
    if reason:
        assert reason in result.reason
    else:
        assert result.reason is None
        assert result.facts == engine.EngineFacts(version, True, True, True, True)
    assert renderer.events[:2] == [("timer", 4000), "load"]
    assert renderer.events[-2:] == ["page", "profile"]
    assert "stop" in renderer.events and "cancel" in renderer.events
    assert renderer.page.loadFinished.call is renderer.page.renderProcessTerminated.call is None
    assert renderer.timer.timeout.call is None
    before = renderer.events.copy()
    renderer.late(answer(87))
    assert renderer.events == before


@pytest.mark.parametrize("key, expected", [
    ("is", ":is"), ("where", ":where"), ("inert", "inert"), ("focus", "focus"),
    ("aspect", "aspect"), ("forced", "forced"), ("own", "Object.hasOwn"), ("modal", ":modal"),
    ("clone", "structuredClone"), ("at", "Array.at"),
])
def test_each_capability_is_required(renderer, key, expected):
    from src.ui.web import desktop_engine as engine

    renderer.answer[key] = False
    assert expected in engine._probe_page(renderer.app).reason


@pytest.mark.parametrize("mode, reason", [
    ("hang", "timed out"), ("late", "timed out"), ("no script", "timed out"),
    ("crash", "stopped"), ("load failure", "load"), ("malformed", "invalid"),
])
def test_unreliable_renderer_declines(renderer, mode, reason):
    from src.ui.web import desktop_engine as engine

    renderer.mode = mode
    renderer.answer["focus"] = 1
    assert reason in engine._probe_page(renderer.app).reason
    assert renderer.events[-2:] == ["page", "profile"]


@pytest.mark.parametrize("mode", ["cleanup error", "slow cleanup"])
def test_failed_cleanup_is_terminal(renderer, mode):
    from src.ui.web import desktop_engine as engine
    from src.ui.web.server_lifecycle import DesktopCleanupError

    renderer.mode = mode
    with pytest.raises(DesktopCleanupError) as caught:
        engine._probe_page(renderer.app)
    assert "sentinel" not in str(caught.value)
    assert renderer.events[-2:] == ["page", "profile"]


@pytest.mark.parametrize("disabled", [False, True])
def test_missing_or_disabled_switch_names_feature(monkeypatch, disabled):
    from src.ui.web import desktop_engine as engine

    features = "CSSPseudoIs,CSSPseudoWhere,InertAttribute,CSSAspectRatioProperty"
    value = "--enable-blink-features=" + features
    if disabled:
        value += ",ForcedColors --disable-blink-features=ForcedColors"
    monkeypatch.setenv(FLAGS, value)
    monkeypatch.setattr(sys, "platform", "linux")
    reason = engine.probe_qt("pyqt5").reason
    assert FLAGS in reason and "ForcedColors" in reason and "--ui web" in reason


@pytest.mark.parametrize("preferred", ["qt", None])
def test_actual_pywebview_qt_precedes_bootstrap(renderer, monkeypatch, preferred):
    view = fake_webview(renderer="qtwebengine")
    gui = view.initialize()
    gui._app = renderer.app
    renderer.answer = answer(87)
    view.initialize = lambda backend: gui
    monkeypatch.setitem(sys.modules, "webview", view)
    monkeypatch.setattr(desktop, "_preferred_backend", lambda: preferred)
    monkeypatch.setattr(desktop.DesktopBootstrap, "for_shell",
                        lambda: pytest.fail("bootstrap before qualification"))
    reasons = []
    assert desktop.launch_desktop(*ARGS, on_decline=reasons.append) == 4
    assert len(reasons) == 1 and "87" in reasons[0]
    assert not view.windows and FLAGS not in os.environ


def test_direct_qt_precedes_bootstrap(renderer, monkeypatch):
    pytest.importorskip("PyQt5.QtWebEngineWidgets")
    from src.ui.web import desktop_engine, desktop_qt

    def probe(binding):
        assert binding == "pyqt5"
        flags = os.environ[FLAGS].split()
        assert flags[0].startswith("--disable-features=")
        assert len([word for word in flags if word.startswith("--enable-blink-features=")]) == 1
        return desktop_engine._probe_page(renderer.app)

    monkeypatch.setattr(desktop_engine, "probe_qt", probe)
    monkeypatch.setattr(desktop_engine, "application", lambda cls: pytest.fail("premature Qt app"))
    monkeypatch.setattr(desktop.DesktopBootstrap, "for_shell",
                        lambda: pytest.fail("bootstrap before qualification"))
    renderer.answer = answer(83)
    reasons = []
    assert desktop_qt.launch_desktop_qt(*ARGS, on_decline=reasons.append) == 4
    assert "83" in reasons[0] and FLAGS not in os.environ


@pytest.mark.parametrize("platform, renderer_name", [
    ("win32", "edgechromium"), ("darwin", "cocoa"), ("linux", "gtk"),
])
def test_other_renderers_have_one_selection_and_no_probe(monkeypatch, platform, renderer_name):
    from src.ui.web import desktop_engine

    view = fake_webview(renderer=renderer_name)
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(desktop_engine, "probe_qt", lambda *a: pytest.fail("unexpected probe"))
    monkeypatch.setitem(sys.modules, "webview", view)
    original = view.initialize
    gui = original()
    view.initialized.clear()

    def initialize(backend):
        view.initialized.append(backend)
        return gui

    def start():
        assert view.initialize(None) is gui

    view.start = start
    view.initialize = initialize
    server = SimpleNamespace(start=lambda: None, wait_ready=lambda: True, port=1234,
                             close=lambda: None)
    monkeypatch.setattr(webapp, "create_desktop_server", lambda *a, **kw: server)
    assert desktop.launch_desktop(*ARGS) == 0
    assert view.initialized == [None] and view.initialize is initialize


@pytest.mark.parametrize("argv, name", [
    (["C:/app/cyber-controller.exe", "--web"], "C:/app/cyber-controller.exe"),
    ([""], "cyber-controller"), ([], "cyber-controller"),
])
def test_chooser_application_keeps_the_first_switch(monkeypatch, argv, name):
    pytest.importorskip("PyQt5")
    from src.ui import launcher
    from src.ui.web import desktop_engine

    calls = []

    class Application:
        @staticmethod
        def instance():
            return calls[0] if calls else None

        def __init__(self, argv):
            assert argv == [name]
            assert os.environ[FLAGS].split()[0].startswith("--enable-blink-features=")
            calls.append(self)

    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.delenv(FLAGS, raising=False)
    monkeypatch.setattr(launcher, "QApplication", Application)
    monkeypatch.setattr("src.ui.qtshell.screen.enable_high_dpi", lambda: True)
    monkeypatch.setattr("src.core.splash.close_splash", lambda: None)
    monkeypatch.setattr(launcher, "LauncherDialog",
                        lambda: SimpleNamespace(exec_=lambda: 0, selected_ui="desktop"))
    assert launcher.select_ui() == "desktop"
    assert desktop_engine.application(Application) is calls[0] and len(calls) == 1
    assert FLAGS not in os.environ


def test_user_flags_are_verified_unchanged_after_library_setup(renderer, monkeypatch):
    from src.ui.web import desktop_engine as engine

    override = "--enable-features=Other " + engine._BLINK
    monkeypatch.setenv(FLAGS, override)
    view = fake_webview(renderer="qtwebengine")
    gui = view.initialize()
    gui._app = renderer.app

    def initialize(backend):
        os.environ[FLAGS] += " --enable-features=Library"
        return gui

    view.initialize = initialize
    renderer.answer["inert"] = False
    reasons = []
    assert desktop._with_backend(view, lambda *a: pytest.fail("unverified"), reasons.append) == 4
    assert "inert" in reasons[0] and "script" in renderer.events
    assert os.environ[FLAGS] == override


def test_accepted_probe_is_disposed_before_one_bind(renderer, monkeypatch):
    view = fake_webview(renderer="qtwebengine")
    gui = view.initialize()
    gui._app = renderer.app
    view.initialize = lambda backend: gui
    monkeypatch.setitem(sys.modules, "webview", view)
    server = SimpleNamespace(port=1234, start=lambda: renderer.events.append("start"),
                             wait_ready=lambda: True, close=lambda: renderer.events.append("close"))

    def create(*a, **kw):
        renderer.events.append("bind")
        return server

    monkeypatch.setattr(webapp, "create_desktop_server", create)
    assert desktop.launch_desktop(*ARGS) == 0
    assert renderer.events[-5:] == ["page", "profile", "bind", "start", "close"]
    assert len(view.windows) == 1
