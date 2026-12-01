"""The tray message of the Qt desktop shell shows a network's name as text.

The page asks the shell for a tray message when a key is recovered, with the network's name in
it. On Linux the tray hands the message to the desktop's notification service, which may read
its body as markup. Every name of Qt the shell uses is a stand-in here: nothing is shown, no
tray, no window and no server.
"""
from __future__ import annotations

import os
import sys
from types import ModuleType

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import src.ui.qt.plain_text  # noqa: E402,F401  (the real one, before Qt is stood in for)
import src.ui.qt.screen  # noqa: E402
import src.ui.qt.widgets.cc_icon  # noqa: E402
from src.ui.web import app as webapp  # noqa: E402
from src.ui.web import desktop_qt  # noqa: E402


class _Any:
    """Takes any arguments; any attribute of it, or any call of it, is another."""

    def __init__(self, *args, **kwargs):
        pass

    def __getattr__(self, name):
        return _Any()

    def __call__(self, *args, **kwargs):
        return _Any()


class _Stop(Exception):
    """Raised once the shell has registered its bridge: the test needs nothing after that."""


def _shell_bridge(monkeypatch, shown: list):
    """Run the shell up to the registration of its bridge, and give the bridge back."""
    registered = []

    class Tray(_Any):
        Information = "Information"
        Trigger = "Trigger"

        @staticmethod
        def isSystemTrayAvailable():  # noqa: N802 (Qt's name)
            return True

        def showMessage(self, *args):  # noqa: N802 (Qt's name)
            shown.append(args)

    class Application(_Any):
        @staticmethod
        def instance():
            return _Any()

    class Channel(_Any):
        def registerObject(self, name, bridge):  # noqa: N802 (Qt's name)
            registered.append(bridge)
            raise _Stop

    names = {
        "QtCore": dict(QFile=_Any, QIODevice=_Any, QObject=_Any, QSettings=_Any, Qt=_Any(),
                       QTimer=_Any, QUrl=_Any,
                       pyqtSlot=lambda *a, **k: (lambda function: function)),
        "QtGui": dict(QDesktopServices=_Any(), QKeySequence=_Any),
        "QtWebChannel": dict(QWebChannel=Channel),
        "QtWebEngineWidgets": dict(QWebEnginePage=_Any, QWebEngineScript=_Any,
                                   QWebEngineSettings=_Any, QWebEngineView=_Any),
        "QtWidgets": dict(QAction=_Any, QApplication=Application, QFileDialog=_Any,
                          QMainWindow=_Any, QMenu=_Any, QSystemTrayIcon=Tray),
    }
    server = _Any()
    server.wait_ready = lambda: True
    server.port = 1
    server.close = lambda: None
    with monkeypatch.context() as stand_in:
        for suffix, members in names.items():
            module = ModuleType("PyQt5." + suffix)
            module.__dict__.update(members)
            stand_in.setitem(sys.modules, "PyQt5." + suffix, module)
        stand_in.setenv("QTWEBENGINE_CHROMIUM_FLAGS", "--test-double")
        stand_in.setattr(webapp, "create_desktop_server", lambda *a, **k: server)
        stand_in.setattr(src.ui.qt.screen, "enable_high_dpi", lambda: False)
        stand_in.setattr(src.ui.qt.widgets.cc_icon, "create_cc_icon", lambda: None)
        with pytest.raises(_Stop):
            desktop_qt.launch_desktop_qt(object(), object(), object(), object())
    return registered[0]


def test_on_linux_a_name_in_a_tray_message_is_shown_as_written(monkeypatch):
    shown = []
    bridge = _shell_bridge(monkeypatch, shown)
    monkeypatch.setattr(sys, "platform", "linux")

    bridge.notify("Key recovered", "<b>x</b> & <a href='//h.invalid/s'>y</a>\ncracked")

    assert shown == [("Key recovered",
                      "&lt;b&gt;x&lt;/b&gt; &amp; &lt;a href=&#x27;//h.invalid/s&#x27;&gt;y"
                      "&lt;/a&gt; cracked", "Information", 5000)]


@pytest.mark.parametrize("system", ["win32", "darwin"])
def test_where_the_tray_shows_text_as_it_is_the_message_is_handed_over_as_it_is(monkeypatch,
                                                                                  system):
    shown = []
    bridge = _shell_bridge(monkeypatch, shown)
    monkeypatch.setattr(sys, "platform", system)

    bridge.notify("Key recovered", "<b>x</b> cracked")

    assert shown == [("Key recovered", "<b>x</b> cracked", "Information", 5000)]


def test_a_tray_message_with_no_title_or_body_has_the_apps_name_and_no_text(monkeypatch):
    shown = []
    bridge = _shell_bridge(monkeypatch, shown)
    monkeypatch.setattr(sys, "platform", "linux")

    bridge.notify("", "")

    assert shown == [("Cyber Controller", "", "Information", 5000)]
