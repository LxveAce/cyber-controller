"""File picker settings and fallback behavior can be checked without loading QtWebEngine."""
from __future__ import annotations

import os
import sys
from types import ModuleType

import pytest

from src.ui.web import native_bridge as nb

#: A full path of a folder on a drive of the computer the tests run on.
LOCAL_FOLDER = "C:\\fw\\vault" if os.name == "nt" else "/srv/fw/vault"


def test_known_kinds_have_specific_filters():
    for kind in ("firmware", "wordlist", "os_image", "capture"):
        title, filt = nb.open_picker_spec(kind)
        assert title and filt
        assert nb.is_known_kind(kind)
        # every filter ends with an All-files escape hatch so an odd extension stays selectable
        assert "All files (*)" in filt


def test_filters_target_the_right_extensions():
    assert ".bin" in nb.open_picker_spec("firmware")[1]
    assert ".txt" in nb.open_picker_spec("wordlist")[1]
    os_filter = nb.open_picker_spec("os_image")[1]
    assert ".img" in os_filter and ".iso" in os_filter
    assert ".pcapng" in nb.open_picker_spec("capture")[1]


def test_unknown_kind_degrades_to_generic_not_raises():
    # Unknown kinds from JavaScript should open a generic dialog.
    title, filt = nb.open_picker_spec("bogus-kind")
    assert title == "Select file" and filt == "All files (*)"
    assert nb.open_picker_spec("")[1] == "All files (*)"
    assert not nb.is_known_kind("bogus-kind")


def test_desktop_qt_module_imports_without_qtwebengine():
    # QtWebEngine is optional until the desktop shell launches.
    import importlib

    mod = importlib.import_module("src.ui.web.desktop_qt")
    assert hasattr(mod, "launch_desktop_qt")


def test_a_folder_picker_has_its_own_title_and_an_unknown_kind_a_generic_one():
    assert nb.folder_picker_title("firmware_vault") == "Select firmware vault folder"
    assert nb.folder_picker_title("bogus-kind") == "Select folder"
    assert nb.folder_picker_title("") == "Select folder"


def test_a_folder_picker_starts_in_the_fields_folder_when_it_is_on_this_computer(monkeypatch):
    assert nb.folder_picker_start("  " + LOCAL_FOLDER + "  ") == LOCAL_FOLDER
    monkeypatch.setenv("USERPROFILE" if os.name == "nt" else "HOME", LOCAL_FOLDER)
    assert nb.folder_picker_start("~") == LOCAL_FOLDER
    assert nb.folder_picker_start("~/kept") == LOCAL_FOLDER + "/kept"


@pytest.mark.parametrize("text", [
    "", "   ", "vault", "..\\vault", "\\\\host\\share\\fw", "//host/share/fw", "\\\\.\\COM3",
    "\\\\?\\C:\\fw", LOCAL_FOLDER + "\0", LOCAL_FOLDER + "\\NUL\0x",
])
def test_a_folder_picker_starts_nowhere_for_text_that_is_no_folder_of_this_computer(text):
    assert nb.folder_picker_start(text) == ""


@pytest.mark.skipif(os.name != "nt", reason="A device name opens a device on Windows only.")
def test_a_folder_picker_does_not_start_in_a_device_name():
    assert nb.folder_picker_start("C:\\fw\\COM3") == ""
    assert nb.folder_picker_start("C:\\fw\\nul.d\\kept") == ""


def test_the_start_of_a_folder_picker_is_decided_from_the_text_alone(monkeypatch):
    def asked(*args, **kwargs):
        raise AssertionError("the file system was asked about a path the page gave")

    for name in ("stat", "lstat", "listdir", "scandir", "open"):
        monkeypatch.setattr(os, name, asked)
    assert nb.folder_picker_start("\\\\host\\share\\fw") == ""
    assert nb.folder_picker_start(LOCAL_FOLDER) == LOCAL_FOLDER


def test_a_picked_folder_has_this_systems_separators_and_a_cancelled_dialog_gives_nothing():
    assert nb.picked_folder("") == ""
    assert nb.picked_folder("C:/fw/vault") == os.path.normpath("C:/fw/vault")
    if os.name == "nt":
        assert nb.picked_folder("C:/fw/vault") == "C:\\fw\\vault"


class _Any:
    """A stand-in for chained Qt calls."""

    def __init__(self, *args, **kwargs):
        pass

    def __getattr__(self, name):
        return _Any()

    def __call__(self, *args, **kwargs):
        return _Any()


class _Registered(Exception):
    """Stop the shell as soon as it registers the bridge."""


def _shell_bridge(monkeypatch, dialog):
    """Stand in for Qt so bridge registration needs no windows or server."""
    import src.ui.qtshell.cc_icon
    import src.ui.qtshell.plain_text  # noqa: F401  (the real one, before Qt is stood in for)
    import src.ui.qtshell.screen
    from src.ui.web import app as webapp
    from src.ui.web import desktop_qt

    registered = []

    class Tray(_Any):
        @staticmethod
        def isSystemTrayAvailable():  # noqa: N802 (Qt's name)
            return False

    class Application(_Any):
        @staticmethod
        def instance():
            return _Any()

    class Channel(_Any):
        def registerObject(self, name, bridge):  # noqa: N802 (Qt's name)
            registered.append(bridge)
            raise _Registered

    names = {
        "QtCore": dict(QFile=_Any, QIODevice=_Any, QObject=_Any, QSettings=_Any, Qt=_Any(),
                       QTimer=_Any, QUrl=_Any,
                       pyqtSlot=lambda *a, **k: (lambda function: function)),
        "QtGui": dict(QDesktopServices=_Any(), QKeySequence=_Any),
        "QtWebChannel": dict(QWebChannel=Channel),
        "QtWebEngineWidgets": dict(QWebEnginePage=_Any, QWebEngineScript=_Any,
                                   QWebEngineSettings=_Any, QWebEngineView=_Any),
        "QtWidgets": dict(QAction=_Any, QApplication=Application, QFileDialog=dialog,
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
        stand_in.setattr("src.ui.web.desktop_engine.probe_qt",
                         lambda app: type("Result", (), {"reason": None})())
        stand_in.setattr(webapp, "create_desktop_server", lambda *a, **k: server)
        stand_in.setattr(src.ui.qtshell.screen, "enable_high_dpi", lambda: False)
        stand_in.setattr(src.ui.qtshell.cc_icon, "create_cc_icon", lambda: None)
        with pytest.raises(_Registered):
            desktop_qt.launch_desktop_qt(object(), object(), object(), object())
    return registered[0]


def test_the_shells_folder_slot_opens_a_folder_dialog_and_gives_the_page_the_choice(monkeypatch):
    opened, answers = [], ["C:/fw/new", ""]

    class Dialog:
        @staticmethod
        def getExistingDirectory(parent, title, start):  # noqa: N802 (Qt's name)
            opened.append((title, start))
            return answers.pop(0)

    bridge = _shell_bridge(monkeypatch, Dialog)

    assert bridge.pickFolder("firmware_vault", LOCAL_FOLDER) == os.path.normpath("C:/fw/new")
    # The second dialog is cancelled, and it was not started in a folder on another computer.
    assert bridge.pickFolder("firmware_vault", "\\\\host\\share\\fw") == ""
    assert opened == [("Select firmware vault folder", LOCAL_FOLDER),
                      ("Select firmware vault folder", "")]
