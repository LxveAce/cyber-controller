"""Serial defaults offered by the workspace, without opening a port."""
from __future__ import annotations

import json
import re
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip("flask")

from src.config import settings as app_settings
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.models.device import Device
from src.ui.web.app import create_app

RATES = (19200, 38400, 57600)
TOKEN = {"X-CSRF-Token": "tok"}


@pytest.fixture
def workspace(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    path = tmp_path / "settings.json"
    monkeypatch.setattr(app_settings, "SETTINGS_DIR", tmp_path)
    monkeypatch.setattr(app_settings, "SETTINGS_PATH", path)
    manager = DeviceManager()
    app, _ = create_app(manager, FlashEngine(), EventBus(), TargetPool())
    client = app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
        session["cred_gen"] = app.extensions["cc_web_credentials"].generation
        session["csrf"] = "tok"

    def open_connection(port, baud, owner):
        link = SimpleNamespace(is_connected=True, authenticated_at=1.0)
        return manager.attach_connection(manager.get_device(port), link, owner=owner)

    monkeypatch.setattr(manager, "open_connection", Mock(side_effect=open_connection))
    monkeypatch.setattr(manager, "scan_ports", lambda: [Device(port="COM7")])
    yield client, manager, path
    app.extensions["cc_begin_close"]()
    app.extensions["cc_finish_close"]()


@pytest.mark.parametrize("rate", RATES)
def test_serial_rate_is_saved_read_back_and_used_by_connect(workspace, rate):
    client, manager, path = workspace
    saved = client.post("/api/settings", json={"serial": {"default_baud": rate}}, headers=TOKEN)
    assert saved.status_code == 200
    assert saved.get_json()["settings"]["serial"]["default_baud"] == rate
    assert client.get("/api/settings").get_json()["settings"]["serial"]["default_baud"] == rate
    assert json.loads(path.read_text(encoding="utf-8"))["serial"]["default_baud"] == rate
    assert app_settings.load_settings()["serial"]["default_baud"] == rate

    connected = client.post("/api/connect", json={"port": "COM7"}, headers=TOKEN)
    assert connected.status_code == 200
    manager.open_connection.assert_called_once_with("COM7", baud=rate, owner="web")


@pytest.mark.parametrize("bad", ["not a rate", 19200.5, -19200, 74880, 0, None])
def test_unlisted_or_malformed_rate_is_refused_before_connect(workspace, bad):
    client, manager, path = workspace
    assert client.post("/api/settings", json={"serial": {"default_baud": 38400}},
                       headers=TOKEN).status_code == 200
    original = path.read_bytes()
    answer = client.post("/api/settings", json={"serial": {"default_baud": bad}}, headers=TOKEN)
    assert answer.status_code == 400
    assert answer.get_json()["errors"] == ["serial.default_baud"]
    assert path.read_bytes() == original
    assert client.get("/api/settings").get_json()["settings"]["serial"]["default_baud"] == 38400

    assert client.post("/api/connect", json={"port": "COM7"}, headers=TOKEN).status_code == 200
    manager.open_connection.assert_called_once_with("COM7", baud=38400, owner="web")


def test_serial_card_has_eight_rates_and_flash_card_is_unchanged(workspace):
    client, _, _ = workspace
    page = client.get("/reform").get_data(as_text=True)
    serial = re.search(r'<select[^>]*id="set-serial-baud"[^>]*>(.*?)</select>', page).group(1)
    flash = re.search(r'<select[^>]*id="set-flash-baud"[^>]*>(.*?)</select>', page).group(1)
    assert re.findall(r"<option>(\d+)</option>", serial) == [
        "9600", "19200", "38400", "57600", "115200", "230400", "460800", "921600"]
    assert re.findall(r"<option>(\d+)</option>", flash) == [
        "921600", "460800", "230400", "115200"]


@pytest.mark.parametrize("rate", RATES)
def test_serial_choice_is_not_new_flash_choice(workspace, rate):
    client, _, path = workspace
    answer = client.post("/api/settings", json={"flash": {"flash_baud": rate}}, headers=TOKEN)
    assert answer.status_code == 400
    assert answer.get_json()["errors"] == ["flash.flash_baud"]
    assert not path.exists()


@pytest.mark.parametrize("rate", RATES)
def test_refused_file_keeps_rate_for_run_then_writes_pending_edits(workspace, monkeypatch, rate):
    client, _, path = workspace
    path.write_text('{"serial": {"default_baud": 9600}}', encoding="utf-8")
    original = path.read_bytes()
    real_open = open

    def opening(file, mode="r", *args, **kwargs):
        if file == path and "r" in mode:
            raise PermissionError(13, "Permission denied", str(file))
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(app_settings, "open", opening, raising=False)
    answer = client.post("/api/settings", json={"serial": {"default_baud": rate}}, headers=TOKEN)
    assert answer.status_code == 200
    body = answer.get_json()
    assert body["settings"]["serial"]["default_baud"] == rate
    assert body.get("run_only") is True
    assert "could not be opened" in body["problem"]
    assert path.read_bytes() == original

    monkeypatch.setattr(app_settings, "open", real_open, raising=False)
    assert client.get("/api/settings").get_json()["settings"]["serial"]["default_baud"] == rate
    assert path.read_bytes() == original
    saved = client.post("/api/settings", json={"updates": {"enabled": False}}, headers=TOKEN)
    assert saved.status_code == 200 and "run_only" not in saved.get_json()
    assert json.loads(path.read_text(encoding="utf-8"))["serial"]["default_baud"] == rate
