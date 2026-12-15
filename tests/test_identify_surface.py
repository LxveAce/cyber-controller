import pytest

from src.core.device_manager import DeviceManager, IDENTIFY_OVERTAKEN
from src.core.handshake import HandshakeResult
from src.core.cross_comm import EventBus, TargetPool
from src.core.flash_engine import FlashEngine
from src.models.device import Device
from src.ui.web.app import create_app


class Connection:
    is_connected = True


@pytest.fixture(autouse=True)
def credentials(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


@pytest.mark.parametrize("origin", ["press", "connect"])
@pytest.mark.parametrize("identified,note,not_sure", [
    (True, "The name remains unproven.", ""),
    (False, "The answer named both Marauder and Bruce.", "two"),
    (False, "The name was withheld because a nearby device may have answered.", ""),
])
def test_identify_answers_carry_core_note(monkeypatch, origin, identified, note, not_sure):
    manager = DeviceManager(identify_on_connect=lambda: True)
    manager.add_device(Device(port="COM9"))
    connection = Connection()
    manager._connections["COM9"] = connection
    monkeypatch.setattr(manager, "open_connection", lambda port, baud=None, owner=None: connection)
    result = HandshakeResult(health="alive", alive=True, identified=identified,
                             firmware="marauder" if identified else "", sent=1,
                             note=note, not_sure=not_sure)
    monkeypatch.setattr(manager, "identify", lambda port, *, origin: result)
    app, _ = create_app(manager, FlashEngine(), EventBus(), TargetPool())
    client = app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
        session["cred_gen"] = app.extensions["cc_web_credentials"].generation
        session["csrf"] = "tok"
    route = "/api/device/identify" if origin == "press" else "/api/connect"
    response = client.post(route, json={"port": "COM9"}, headers={"X-CSRF-Token": "tok"})
    assert response.status_code == 200
    answer = response.get_json()
    answer = answer if origin == "press" else answer["probe"]
    assert answer["note"] == note
    assert answer["not_sure"] == not_sure


@pytest.mark.parametrize("origin", ["press", "connect"])
def test_overtaken_identify_keeps_its_reason(monkeypatch, origin):
    manager = DeviceManager(identify_on_connect=lambda: True)
    manager.add_device(Device(port="COM9"))
    connection = Connection()
    manager._connections["COM9"] = connection
    monkeypatch.setattr(manager, "open_connection", lambda port, baud=None, owner=None: connection)
    result = HandshakeResult(health="stale", stale=True, sent=0, note=IDENTIFY_OVERTAKEN)
    monkeypatch.setattr(manager, "identify", lambda port, *, origin: result)
    app, _ = create_app(manager, FlashEngine(), EventBus(), TargetPool())
    client = app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
        session["cred_gen"] = app.extensions["cc_web_credentials"].generation
        session["csrf"] = "tok"
    route = "/api/device/identify" if origin == "press" else "/api/connect"
    response = client.post(route, json={"port": "COM9"}, headers={"X-CSRF-Token": "tok"})
    assert response.status_code == (409 if origin == "press" else 200)
    answer = response.get_json()
    answer = answer if origin == "press" else answer["probe"]
    assert answer["note"] == IDENTIFY_OVERTAKEN
    assert answer["overtaken"] is True
    assert answer["sent"] == 0
    if origin == "press":
        assert answer["error"] == IDENTIFY_OVERTAKEN + " No command had been sent yet."
