from __future__ import annotations

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.wardrive_import import import_file
from src.ui.web.app import create_app


CSV = (
    "WigleWifi-1.4,appRelease=1\n"
    "MAC,SSID,AuthMode,FirstSeen,Channel,RSSI,CurrentLatitude,CurrentLongitude,"
    "AltitudeMeters,AccuracyMeters,Type\n"
    "AA:BB:CC:DD:EE:01,Home,[ESS],2020,6,-42,47.6,-122.3,0,0,WIFI\n"
)


def test_core_imports_a_person_chosen_file(tmp_path):
    path = tmp_path / "drive.wiglecsv"
    path.write_text(CSV, encoding="utf-8")

    result = import_file(str(path))

    assert result == {
        "ok": True,
        "format": "wigle",
        "count": 1,
        "points": [[47.6, -122.3, "Home", "AA:BB:CC:DD:EE:01"]],
    }


def test_route_requires_sign_in_and_request_token(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    path = tmp_path / "drive.wiglecsv"
    path.write_text(CSV, encoding="utf-8")
    app, _ = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool())
    try:
        client = app.test_client()
        url = "/api/maps/import-file"
        assert client.post(url, json={"path": str(path)}).status_code == 401
        with client.session_transaction() as session:
            session["authenticated"] = True
            session["cred_gen"] = app.extensions["cc_web_credentials"].generation
            session["csrf"] = "test-token"
        assert client.post(url, json={"path": str(path)}).status_code == 403
        response = client.post(url, json={"path": str(path)},
                               headers={"X-CSRF-Token": "test-token"})
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        assert response.get_json() == import_file(str(path))
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()
