"""Child processes inherit environment variables, so the shell must pass the login directly to
its server. The doubles open no windows or sockets.
"""
from __future__ import annotations

import os
import sys
import types

import pytest
from webview_double import fake_webview

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.security import web_auth
from src.security.desktop_bootstrap import DesktopBootstrap
from src.ui.web import app as webapp
from src.ui.web import desktop


@pytest.fixture(autouse=True)
def no_login_configured(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.delenv("CC_WEB_USER", raising=False)
    monkeypatch.delenv("CC_WEB_PASS", raising=False)
    monkeypatch.setattr(web_auth, "_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(web_auth, "_WEB_AUTH_FILE", tmp_path / "web_auth.json")
    monkeypatch.setattr(web_auth, "_SECRET_KEY_FILE", tmp_path / "web_secret.key")


class StopBeforeTheWindow(Exception):
    pass


@pytest.fixture
def server_request(monkeypatch):
    """Capture what a shell asks the server factory for, then stop the shell."""
    asked = {}

    def create_desktop_server(*args, **kwargs):
        asked.update(kwargs)
        raise StopBeforeTheWindow

    monkeypatch.setattr(webapp, "create_desktop_server", create_desktop_server)
    return asked


def _assert_shell_login(holder):
    assert isinstance(holder, DesktopBootstrap)
    user, password = holder.credential
    assert user == "cc-desktop" and len(password) >= 24
    assert "CC_WEB_PASS" not in os.environ and "CC_WEB_USER" not in os.environ


def test_pywebview_shell_passes_its_login_and_leaves_the_environment_alone(monkeypatch,
                                                                            server_request):
    monkeypatch.setitem(sys.modules, "webview", fake_webview())
    with pytest.raises(StopBeforeTheWindow):
        desktop.launch_desktop(object(), object(), object(), object(), port=4321)
    assert server_request["port"] == 4321
    _assert_shell_login(server_request["desktop_token"])


def test_qt_shell_passes_its_login_and_leaves_the_environment_alone(monkeypatch, server_request):
    pytest.importorskip("PyQt5.QtWebChannel")
    from src.ui.web import desktop_qt

    engine = types.SimpleNamespace(QWebEnginePage=object, QWebEngineScript=object,
                                   QWebEngineSettings=object, QWebEngineView=object)
    monkeypatch.setitem(sys.modules, "PyQt5.QtWebEngineWidgets", engine)
    monkeypatch.setattr("src.ui.web.desktop_engine.application", lambda cls: object())
    monkeypatch.setattr("src.ui.web.desktop_engine.probe_qt",
                        lambda app: types.SimpleNamespace(reason=None))
    with pytest.raises(StopBeforeTheWindow):
        desktop_qt.launch_desktop_qt(object(), object(), object(), object(), port=4321)
    assert server_request["port"] == 4321
    _assert_shell_login(server_request["desktop_token"])


def test_shell_keeps_a_user_name_the_operator_set(monkeypatch, server_request):
    monkeypatch.setenv("CC_WEB_USER", "operator")
    monkeypatch.setitem(sys.modules, "webview", fake_webview())
    with pytest.raises(StopBeforeTheWindow):
        desktop.launch_desktop(object(), object(), object(), object())
    assert server_request["desktop_token"].credential[0] == "operator"
    assert "CC_WEB_PASS" not in os.environ


def _app(holder, **kwargs):
    built, _socketio = webapp.create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                                         desktop_token=holder, macro_recorder=object(), **kwargs)
    return built


def test_server_takes_the_login_from_the_shell(capsys):
    served = _app(DesktopBootstrap(credential=("cc-desktop", "shell-made-password")))
    login = served.extensions["cc_web_credentials"]
    assert login.verify("cc-desktop", "shell-made-password")
    assert not login.verify("admin", "shell-made-password")
    assert "password" not in capsys.readouterr().err, "nothing is printed for a login nobody types"


def test_shell_login_is_readable_in_remote_access_settings():
    holder = DesktopBootstrap(credential=("cc-desktop", "shell-made-password"))
    token = holder.rotate()
    client = _app(holder, host_shell_loopback=True).test_client()
    assert client.get(f"/desktop-auth?token={token}").status_code == 302
    shown = client.get("/api/remote-access").get_json()
    assert shown["source"] == "generated" and shown["username"] == "cc-desktop"
    assert shown["password"] == "shell-made-password"


def test_operator_password_from_the_environment_still_wins(monkeypatch):
    monkeypatch.setenv("CC_WEB_USER", "operator")
    monkeypatch.setenv("CC_WEB_PASS", "operator-chosen-password")
    login = _app(DesktopBootstrap(credential=("cc-desktop", "shell-made-password"))
                 ).extensions["cc_web_credentials"]
    assert login.source == "env"
    assert login.verify("operator", "operator-chosen-password")
    assert not login.verify("cc-desktop", "shell-made-password")


def test_password_saved_in_the_app_still_wins():
    web_auth.save_web_password("owner", "saved-in-settings")
    login = _app(DesktopBootstrap(credential=("cc-desktop", "shell-made-password"))
                 ).extensions["cc_web_credentials"]
    assert login.source == "saved"
    assert login.verify("owner", "saved-in-settings")


def test_browser_holder_carries_no_login_so_the_server_makes_and_prints_one(capsys):
    assert DesktopBootstrap().credential is None
    login = _app(DesktopBootstrap()).extensions["cc_web_credentials"]
    assert login.source == "generated" and login.generated_password
    assert login.generated_password in capsys.readouterr().err
