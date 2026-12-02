"""The Qt desktop window hands only web addresses to the system.

A link to another host leaves the window: the system opens it. The system opens a ``file:`` or
``smb:`` link to another host by reaching the share, and a link with another program's scheme by
starting that program, so only ``http`` and ``https`` go out. Any other is refused, and the log
says so without the address. These tests use no window: the page is built on a stand-in for
Qt's page class, and the addresses are Qt's own ``QUrl``.
"""
from __future__ import annotations

import logging
import sys
from types import ModuleType, SimpleNamespace

import pytest

from src.ui.web import desktop_qt

QtCore = pytest.importorskip("PyQt5.QtCore", reason="PyQt5 is not installed")
QUrl = QtCore.QUrl

LINK = 0   # the navigation type is handed through, never read


@pytest.mark.parametrize("scheme, host, opens", [
    ("https", "github.com", True),
    ("http", "example.invalid", True),
    ("HTTPS", "example.invalid", True),
    ("file", "h", False),
    ("smb", "h", False),
    ("ftp", "h", False),
    ("javascript", "", False),
    ("ms-settings", "", False),
    ("https", "", False),
])
def test_only_a_web_address_opens_outside(scheme, host, opens):
    assert desktop_qt.opens_outside(scheme, host) is opens


class Signal:
    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def emit(self, value):
        for slot in self.slots:
            slot(value)


class StandInPage:
    """Qt's page as far as the window's page uses it: the default answer and a new page."""

    def __init__(self, parent=None):
        self.parent, self.asked, self.deleted = parent, [], False
        self.urlChanged = Signal()

    def acceptNavigationRequest(self, qurl, nav_type, is_main_frame):  # noqa: N802 (Qt's name)
        self.asked.append(qurl.toString())
        return True

    def deleteLater(self):  # noqa: N802 (Qt's name)
        self.deleted = True


@pytest.fixture
def shell():
    opened = []
    page = desktop_qt.shell_page_class(StandInPage, lambda qurl: opened.append(qurl.toString()))()
    return page, opened


@pytest.mark.parametrize("scheme, host, stays", [
    ("http", "127.0.0.1", True),
    ("https", "localhost", True),
    ("http", "::1", True),
    ("blob", "", True),
    ("BLOB", "", True),
    ("http", "example.invalid", False),
    ("http", "", False),
    ("ftp", "127.0.0.1", False),
    ("file", "", False),
    ("about", "", False),
    ("data", "", False),
    ("mailto", "", False),
    ("ms-settings", "", False),
])
def test_only_the_app_and_its_own_blobs_stay_in_the_window(scheme, host, stays):
    assert desktop_qt.stays_in_window(scheme, host) is stays


@pytest.mark.parametrize("address", [
    "file://no-such-host.invalid/s/a",
    "smb://no-such-host.invalid/s",
    "ftp://no-such-host.invalid/a",
    "ms-settings://no-such-host.invalid/",
    "ms-settings:network",
    "mailto:a@no-such-host.invalid",
    "smb:///no-such-host.invalid/s",
    "file:///C:/Windows/win.ini",
    "ftp://127.0.0.1/a",
    "about:blank",
    "data:text/html,no-such-host.invalid",
])
def test_a_link_that_is_not_a_web_address_is_refused_with_or_without_a_host(shell, address,
                                                                             caplog):
    page, opened = shell
    with caplog.at_level(logging.WARNING, logger=desktop_qt.log.name):
        assert page.acceptNavigationRequest(QUrl(address), LINK, True) is False
    scheme = address.split(":")[0]
    assert opened == [] and page.asked == []
    assert [r.getMessage() for r in caplog.records] == [f"A link to {scheme} was not opened."]
    assert "no-such-host" not in caplog.text


@pytest.mark.parametrize("address", [
    "https://github.com/LxveAce/cyber-controller/releases",
    "http://example.invalid/a?b=c",
])
def test_a_web_address_on_another_host_opens_in_the_system_browser(shell, address, caplog):
    page, opened = shell
    with caplog.at_level(logging.WARNING, logger=desktop_qt.log.name):
        assert page.acceptNavigationRequest(QUrl(address), LINK, True) is False
    assert opened == [address] and page.asked == [] and caplog.records == []


def test_desktop_launch_wires_external_links_to_the_system_browser(monkeypatch):
    from PyQt5.QtGui import QDesktopServices

    from src.ui.web import app as web_app
    from src.ui.web import server_lifecycle

    class BeforeWindow(Exception):
        pass

    web_engine = ModuleType("PyQt5.QtWebEngineWidgets")
    for name in ("QWebEnginePage", "QWebEngineScript", "QWebEngineSettings", "QWebEngineView"):
        setattr(web_engine, name, object)
    monkeypatch.setitem(sys.modules, web_engine.__name__, web_engine)

    def opener(_url):
        pass

    passed = []

    def capture(_page_class, open_url):
        passed.append(open_url)
        raise BeforeWindow

    server = SimpleNamespace(port=0, start=lambda: None, wait_ready=lambda: True)
    monkeypatch.setattr(desktop_qt.DesktopBootstrap, "for_shell",
                        lambda: SimpleNamespace(rotate=lambda: "token"))
    monkeypatch.setattr(web_app, "create_desktop_server", lambda *a, **k: server)
    monkeypatch.setattr(server_lifecycle, "close_preserving_primary", lambda *a: None)
    monkeypatch.setattr(QDesktopServices, "openUrl", staticmethod(opener))
    monkeypatch.setattr(desktop_qt, "shell_page_class", capture)

    with pytest.raises(BeforeWindow):
        desktop_qt.launch_desktop_qt(None, None, None, None)

    assert passed == [opener]


@pytest.mark.parametrize("address", [
    "http://127.0.0.1:5000/reform",
    "http://localhost:5000/reform",
    "blob:http://127.0.0.1:5000/0b2c6a4e-0000-4000-8000-000000000000",
])
def test_a_link_on_this_machine_stays_with_the_window(shell, address):
    page, opened = shell
    assert page.acceptNavigationRequest(QUrl(address), LINK, True) is True
    assert opened == [] and page.asked == [QUrl(address).toString()]


def test_a_frame_inside_the_page_stays_with_the_window(shell):
    page, opened = shell
    assert page.acceptNavigationRequest(QUrl("smb://no-such-host.invalid/s"), LINK, False) is True
    assert opened == [] and page.asked == ["smb://no-such-host.invalid/s"]


def test_a_new_window_hands_out_only_a_web_address(shell, caplog):
    page, opened = shell
    first, second = page.createWindow(None), page.createWindow(None)
    assert first.parent is page
    with caplog.at_level(logging.WARNING, logger=desktop_qt.log.name):
        first.urlChanged.emit(QUrl("smb://no-such-host.invalid/s"))
        second.urlChanged.emit(QUrl("http://127.0.0.1:5000/reform#hunt"))
    assert opened == ["http://127.0.0.1:5000/reform#hunt"]
    assert first.deleted and second.deleted
    assert [r.getMessage() for r in caplog.records] == ["A link to smb was not opened."]


def test_a_new_window_refuses_an_address_before_it_loads(shell, caplog):
    page, opened = shell
    share, local = page.createWindow(None), page.createWindow(None)
    with caplog.at_level(logging.WARNING, logger=desktop_qt.log.name):
        assert share.acceptNavigationRequest(QUrl("smb://no-such-host.invalid/s"), LINK, True) \
            is False
        assert local.acceptNavigationRequest(QUrl("http://127.0.0.1:5000/reform#hunt"), LINK,
                                             True) is False
        assert opened == ["http://127.0.0.1:5000/reform#hunt"]
        assert share.deleted and local.deleted
        # Qt may tell of the same address once more as it changes: nothing more is done.
        share.urlChanged.emit(QUrl("smb://no-such-host.invalid/s"))
        local.urlChanged.emit(QUrl("http://127.0.0.1:5000/reform#hunt"))
    assert share.asked == [] and local.asked == []
    assert opened == ["http://127.0.0.1:5000/reform#hunt"]
    assert share.deleted and local.deleted
    assert [r.getMessage() for r in caplog.records] == ["A link to smb was not opened."]


def test_the_real_page_class_refuses_a_share():
    try:
        from PyQt5.QtWebEngineWidgets import QWebEnginePage
    except ImportError as exc:
        pytest.skip(f"PyQtWebEngine does not import here ({exc}), so Qt's own page is not tried")
    opened = []
    page_class = desktop_qt.shell_page_class(QWebEnginePage, opened.append)
    # The refusal answers before Qt's page is asked, so no page has to exist.
    share = QUrl("file://no-such-host.invalid/s/a")
    answer = page_class.acceptNavigationRequest(None, share,
                                                QWebEnginePage.NavigationTypeLinkClicked, True)
    assert answer is False and opened == []
