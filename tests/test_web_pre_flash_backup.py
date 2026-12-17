"""A pre-flash backup is a local, eligible, explicit choice."""

import threading
from types import SimpleNamespace

import pytest

pytest.importorskip("flask")
from flask import render_template

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine, FlashOutcome
from src.models.device import Device
from src.ui.web import app as webapp


class Engine(FlashEngine):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.finished = threading.Event()

    def flash_outcome(self, port, profile, progress_callback=None, **options):
        self.calls.append((port, options))
        self.finished.set()
        return FlashOutcome(False, wrote=False)


@pytest.fixture
def rig(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    devices = DeviceManager()
    devices.add_device(Device(port="COM9", name="test board"))
    devices.scan_ports = devices.list_devices
    engine = Engine()
    bus = EventBus()
    app, _socket = webapp.create_app(devices, engine, bus, TargetPool(bus), host_shell_loopback=True)
    client = app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
        session["cred_gen"] = app.extensions["cc_web_credentials"].generation
        session["csrf"] = "tok"
    yield app, client, engine
    app.extensions["cc_begin_close"]()
    app.extensions["cc_finish_close"]()


def post(client, **changes):
    body = {"port": "COM9", "profile_id": "ESP32 Marauder", "pre_backup": True, **changes}
    return client.post("/api/flash", json=body, headers={"X-CSRF-Token": "tok"})


def test_network_request_is_refused_before_work(rig):
    _app, client, engine = rig
    answer = client.post("/api/flash", json={"port": "COM9", "profile_id": "ESP32 Marauder",
                                             "pre_backup": True}, headers={"X-CSRF-Token": "tok"},
                         environ_overrides={"REMOTE_ADDR": "192.0.2.10"})
    assert answer.status_code == 403
    assert answer.get_json()["error"] == "not_here"
    assert engine.calls == []


@pytest.mark.parametrize("value", [None, 1, "true", [], {}])
def test_backup_choice_requires_a_boolean(rig, value):
    _app, client, engine = rig
    answer = post(client, pre_backup=value)
    assert answer.status_code == 400
    assert engine.calls == []


@pytest.mark.parametrize("backend, port", [("qflipper", "required"), ("esptool", "none")])
def test_ineligible_firmware_is_refused_before_work(rig, monkeypatch, backend, port):
    _app, client, engine = rig
    monkeypatch.setattr(webapp.flash_badges, "rows", lambda **_kwargs: (SimpleNamespace(
        backend=backend, port=port),))
    answer = post(client)
    assert answer.status_code == 400
    assert engine.calls == []


def test_local_request_hands_backup_choice_to_engine(rig):
    _app, client, engine = rig
    answer = post(client)
    assert answer.status_code == 200
    assert engine.finished.wait(5)
    [(port, options)] = engine.calls
    same_board = options.pop("same_board")
    assert (port, options) == ("COM9", {"work_id": answer.get_json()["flash"], "pre_backup": True})
    # The engine is handed the check of the board the flash was asked for: it is still on COM9.
    assert same_board() is True


def test_page_offers_backup_only_for_esptool_with_a_port(rig):
    app, _client, _engine = rig
    rows = [
        {"name": "Serial", "id": "serial", "cat": "Test", "backend": "esptool", "port": "required"},
        {"name": "Tool", "id": "tool", "cat": "Test", "backend": "qflipper", "port": "required"},
        {"name": "Portless", "id": "portless", "cat": "Test", "backend": "esptool", "port": "none"},
    ]
    with app.test_request_context():
        page = render_template("views/device-fw.html", flash={
            "cats": ["Test"], "flashable": rows, "unavailable": []})
    assert page.count('class="fw-pre-backup"') == 1
    assert 'class="fw-pre-backup" type="checkbox" data-profile="Serial"' in page
