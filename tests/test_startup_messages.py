"""Packaged builds lack a console, so startup errors also need a native dialog when a display is
available. The tests record messages without showing windows or starting services.
"""
from __future__ import annotations

import ctypes
import sys
from types import SimpleNamespace

import pytest

from src import app
from src.app import _ask_box as real_ask_box
from src.app import _message_box as real_message_box
from src.core import install, log_files
from src.core.diagnostics import LogLineFormatter
from src.security import access_gate

LOG = "C:/data/logs/cyber-controller.log"


@pytest.fixture
def startup(monkeypatch):
    events = []
    manager = SimpleNamespace(shutdown=lambda: events.append("shutdown"))

    def bootstrap():
        events.append("bootstrap")
        return (manager, *([None] * 6))

    log_file = SimpleNamespace(baseFilename=LOG, close=lambda: None)
    monkeypatch.setattr(app, "_setup_logging", lambda *a: log_file)
    monkeypatch.setattr(install, "reconcile", lambda: None)
    monkeypatch.setattr(app, "_acquire_instance_lock", lambda: events.append("lock") or True)
    monkeypatch.setattr(app, "_bootstrap", bootstrap)
    monkeypatch.setattr(access_gate, "enforce", lambda ui: events.append("gate") or True)
    for mode in ("desktop", "web"):
        monkeypatch.setitem(app._LAUNCHERS, mode,
                            lambda *a, mode=mode, **kw: events.append("launch") or 0)
    return events


@pytest.fixture
def boxes(monkeypatch):
    shown = []
    monkeypatch.setattr(app, "can_show_windows", lambda: True)
    monkeypatch.setattr(app, "_message_box", shown.append)
    return shown


def test_second_launch_shows_a_message_box_and_exits_1(startup, boxes, monkeypatch):
    monkeypatch.setattr(app, "_acquire_instance_lock", lambda: False)
    assert app.main(["--ui", "desktop"]) == 1
    assert boxes == ["Cyber Controller is already running."]
    assert "bootstrap" not in startup and "launch" not in startup


def test_instance_lock_is_taken_after_the_gate_has_passed(startup, boxes):
    assert app.main(["--ui", "web"]) == 0
    assert startup == ["gate", "lock", "bootstrap", "launch", "shutdown"]
    assert boxes == []


def test_denied_gate_never_takes_the_instance_lock(startup, boxes, monkeypatch):
    monkeypatch.setattr(access_gate, "enforce", lambda ui: startup.append("gate") and False)
    assert app.main(["--ui", "web"]) == 1
    assert startup == ["gate"]


def test_gate_refusal_is_shown_with_the_log_path(startup, boxes, monkeypatch):
    monkeypatch.setattr(access_gate, "enforce", lambda ui: False)
    assert app.main(["--ui", "desktop"]) == 1
    (text,) = boxes
    assert text.startswith("Access denied.") and LOG in text


def test_a_gate_that_says_why_it_refused_is_shown_saying_it(startup, boxes, monkeypatch):
    why = "Locked: the access gate's settings cannot be read. Run --recover-gate."
    monkeypatch.setattr(access_gate, "enforce", lambda ui: False)
    monkeypatch.setattr(access_gate, "why_refused", lambda: why)
    assert app.main(["--ui", "desktop"]) == 1
    (text,) = boxes
    assert text.startswith(why) and LOG in text and "Access denied" not in text


def test_startup_exception_is_shown_with_the_log_path(startup, boxes, monkeypatch, caplog):
    def broken():
        raise RuntimeError("the audit trail could not be read")

    monkeypatch.setattr(app, "_bootstrap", broken)
    assert app.main(["--ui", "desktop"]) == 1
    (text,) = boxes
    assert "could not start" in text and "the audit trail could not be read" in text
    assert LOG in text
    assert "launch" not in startup
    assert any(record.exc_info for record in caplog.records), "the traceback is in the log"


def test_ui_failure_is_shown_with_the_log_path(startup, boxes, monkeypatch):
    def broken(*a, **kw):
        raise OSError("The web server could not listen on 127.0.0.1 port 5000.")

    monkeypatch.setitem(app._LAUNCHERS, "web", broken)
    assert app.main(["--ui", "web"]) == 1
    (text,) = boxes
    assert "The web server could not listen on 127.0.0.1 port 5000." in text and LOG in text
    assert startup[-1] == "shutdown", "devices are still released after the failure"


def test_reworded_launch_errors_still_reach_home(startup, boxes, monkeypatch, caplog, tmp_path):
    monkeypatch.setattr(log_files, "folder", lambda: str(tmp_path))
    for key, fault in log_files.LAUNCH_ERRORS.items():
        changed = fault._replace(prefix="Changed " + fault.prefix)
        monkeypatch.setitem(log_files.LAUNCH_ERRORS, key, changed)

    def broken(*args, **kwargs):
        raise RuntimeError("private detail")

    with monkeypatch.context() as patch:
        patch.setattr(app, "_bootstrap", broken)
        assert app.main(["--ui", "web"]) == 1
    with monkeypatch.context() as patch:
        patch.delitem(app._LAUNCHERS, "web")
        assert app.main(["--ui", "web"]) == 1
    monkeypatch.setitem(app._LAUNCHERS, "web", broken)
    assert app.main(["--ui", "web"]) == 1

    monkeypatch.setitem(sys.modules, "src.ui.web.app", None)
    monkeypatch.setitem(sys.modules, "src.ui.web.desktop_qt", None)
    assert app._launch_web(None, None, None, None, open_browser=False) == 1
    assert app._launch_desktop_qt(None, None, None, None) == 1
    monkeypatch.setenv("CC_DESKTOP_SHELL", "pywebview")
    monkeypatch.setattr(app.importlib.util, "find_spec", lambda name: None)
    assert app._launch_desktop(None, None, None, None) == 1

    formatter = LogLineFormatter(app._LOG_FORMAT)
    lines = "".join(formatter.format(r) + "\n" for r in caplog.records if r.name == app.log.name)
    (tmp_path / log_files.NAME).write_text(lines, encoding="utf-8")
    assert sorted((row["stage"], row["error"]) for row in log_files.launcher_events()) == [
        ("browser", "Changed Browser UI startup import failed"),
        ("desktop", "Changed Qt desktop UI startup import failed"),
        ("desktop", "Changed The selected pywebview shell could not start"),
        ("startup", "Changed Cyber Controller could not start"),
        ("startup", "Changed Fatal error in UI"),
        ("startup", "Changed Unknown UI backend"),
    ]


def test_message_names_no_log_file_when_there_is_none(startup, boxes, monkeypatch):
    monkeypatch.setattr(app, "_setup_logging", lambda *a: None)
    monkeypatch.setattr(access_gate, "enforce", lambda ui: False)
    assert app.main(["--ui", "desktop"]) == 1
    assert boxes == ["Access denied. Cyber Controller did not start."]


def test_without_a_display_the_message_goes_to_stderr_only(startup, monkeypatch, capsys):
    shown = []
    monkeypatch.setattr(app, "can_show_windows", lambda: False)
    monkeypatch.setattr(app, "_message_box", shown.append)
    monkeypatch.setattr(access_gate, "enforce", lambda ui: False)
    assert app.main(["--ui", "web"]) == 1
    assert shown == []
    assert "Access denied." in capsys.readouterr().err


def test_message_also_goes_to_stderr_when_a_box_is_shown(startup, boxes, monkeypatch, capsys):
    monkeypatch.setattr(app, "_acquire_instance_lock", lambda: False)
    assert app.main(["--ui", "desktop"]) == 1
    assert "Cyber Controller is already running." in capsys.readouterr().err


def test_a_failing_message_box_does_not_change_the_outcome(startup, monkeypatch):
    def broken(text):
        raise RuntimeError("no toolkit (double)")

    monkeypatch.setattr(app, "can_show_windows", lambda: True)
    monkeypatch.setattr(app, "_message_box", broken)
    monkeypatch.setattr(app, "_acquire_instance_lock", lambda: False)
    assert app.main(["--ui", "desktop"]) == 1


def test_gate_command_denial_stays_on_the_console(startup, boxes, monkeypatch, capsys):
    from src.security import physical_key

    monkeypatch.setattr(physical_key, "config_is_corrupt", lambda: False)
    monkeypatch.setattr(physical_key, "is_configured", lambda: True)
    monkeypatch.setattr(access_gate, "enforce", lambda ui: False)
    assert app.main(["--clear-gate"]) == 1
    assert boxes == []
    assert "authenticate to modify the access gate" in capsys.readouterr().err


def test_windows_box_is_the_native_one(monkeypatch):
    calls = []
    user32 = SimpleNamespace(MessageBoxW=lambda *args: calls.append(args) or 1)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user32), raising=False)
    real_message_box("Cyber Controller is already running.")
    ((owner, text, title, _style),) = calls
    assert owner is None
    assert (text, title) == ("Cyber Controller is already running.", "Cyber Controller")


@pytest.mark.parametrize("pressed, answer", [(6, True), (7, False)])
def test_windows_question_is_the_native_one_with_no_as_the_default(monkeypatch, pressed, answer):
    calls = []
    user32 = SimpleNamespace(MessageBoxW=lambda *args: calls.append(args) or pressed)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user32), raising=False)

    assert real_ask_box("Start this copy fresh?") is answer
    ((owner, text, title, style),) = calls
    assert (owner, text, title) == (None, "Start this copy fresh?", "Cyber Controller")
    assert style & app._MB_YESNO and style & app._MB_DEFBUTTON2


#: A name that holds markup, as a failed start can carry in its exception's text.
MARKUP = 'Could not open <a href="file://no-such-host.invalid/s/a">COM3</a>'


@pytest.fixture(params=[True, False], ids=["running", "first"])
def qt_doubles(request, monkeypatch):
    """Record Qt dialog calls without opening windows."""
    asked = []

    class FakeApplication:
        created = []

        def __init__(self, argv):
            FakeApplication.created.append(self)

        @staticmethod
        def instance():
            return existing

        def activeWindow(self):  # noqa: N802 (Qt name)
            return "the window in front"

        # The suite's Qt teardown asks whatever application exists for these.
        def topLevelWidgets(self):  # noqa: N802 (Qt name)
            return []

        def processEvents(self):  # noqa: N802 (Qt name)
            pass

        def removePostedEvents(self, receiver):  # noqa: N802 (Qt name)
            pass

    existing = FakeApplication([]) if request.param else None
    FakeApplication.created.clear()
    yes, no = 0x4000, 0x10000
    widgets = SimpleNamespace(QApplication=FakeApplication,
                              QMessageBox=SimpleNamespace(Yes=yes, No=no))
    plain_text = SimpleNamespace(
        warn=lambda *args: asked.append(("warn", *args)),
        ask=lambda *args: asked.append(("ask", *args)) or doubles.pressed)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setitem(sys.modules, "PyQt5.QtWidgets", widgets)
    monkeypatch.setitem(sys.modules, "src.ui.qtshell.plain_text", plain_text)
    # A box of the other branch would wait for a click on this machine: it fails instead.
    native = SimpleNamespace(MessageBoxW=lambda *args: pytest.fail("the native box was shown"))
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=native), raising=False)
    doubles = SimpleNamespace(asked=asked, created=FakeApplication.created, made=not request.param,
                              yes=yes, no=no, pressed=yes)
    return doubles


def test_other_platforms_show_the_message_as_written_in_a_qt_box(qt_doubles):
    real_message_box(MARKUP)

    assert qt_doubles.asked == [("warn", "the window in front", "Cyber Controller", MARKUP)]
    assert len(qt_doubles.created) == (1 if qt_doubles.made else 0)


@pytest.mark.parametrize("pressed, answer", [("yes", True), ("no", False)])
def test_other_platforms_ask_as_written_in_a_qt_box_with_no_as_the_default(
        qt_doubles, pressed, answer):
    qt_doubles.pressed = getattr(qt_doubles, pressed)

    assert real_ask_box(MARKUP) is answer
    yes, no = qt_doubles.yes, qt_doubles.no
    assert qt_doubles.asked == [("ask", "the window in front", "Cyber Controller", MARKUP,
                                 yes | no, no)]
    assert len(qt_doubles.created) == (1 if qt_doubles.made else 0)
