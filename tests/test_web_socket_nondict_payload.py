"""A nonempty list or string passes a truth check but has no get method. Socket handlers must
ignore non-object payloads without raising."""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from flask import session

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.models.device import Device
from src.ui.web import app as webapp


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


def _capture_socket_handlers(monkeypatch) -> dict:
    captured: dict = {}
    orig_on = webapp.SocketIO.on

    def patched_on(self, message, namespace=None):
        deco = orig_on(self, message, namespace=namespace)

        def capturing(handler):
            captured[message] = handler
            return deco(handler)

        return capturing

    monkeypatch.setattr(webapp.SocketIO, "on", patched_on)
    return captured


@pytest.mark.parametrize("payload", [[1, 2], "hello", 5, True])
@pytest.mark.parametrize("event", ["send_command", "subscribe_serial"])
def test_socket_handlers_ignore_non_dict_payload(monkeypatch, event, payload):
    captured = _capture_socket_handlers(monkeypatch)
    monkeypatch.setattr(webapp, "emit", lambda *a, **k: None)
    # Outside a socket there is no room to join or leave either.
    monkeypatch.setattr(webapp, "join_room", lambda *a, **k: None)
    monkeypatch.setattr(webapp, "leave_room", lambda *a, **k: None)

    dm = DeviceManager()
    dm.add_device(Device(port="COM3", name="Marauder", firmware="marauder", connected=True))
    app, _sio = webapp.create_app(dm, FlashEngine(), EventBus(), TargetPool())
    handler = captured[event]

    with app.test_request_context(environ_base={"REMOTE_ADDR": "10.0.0.9"}):
        session["authenticated"] = True
        session["cred_gen"] = app.extensions["cc_web_credentials"].generation
        handler(payload)
