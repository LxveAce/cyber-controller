import pytest

pytest.importorskip("flask")

from src.core.cross_comm import EventBus, TargetPool  # noqa: E402
from src.core.ble_analyzer import BleAnalyzerModel  # noqa: E402
from src.core.device_manager import DeviceManager  # noqa: E402
from src.core.flash_engine import FlashEngine  # noqa: E402
from src.core.wifi_analyzer import WifiAnalyzerModel  # noqa: E402
from src.ui.web.app import create_app  # noqa: E402
from tests.test_analysis_runtime import Stream  # noqa: E402


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    now = [100.0]
    stream = Stream()
    app, _ = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                        analyzer_ingestor=stream, clock=lambda: now[0])
    client = app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
        session["cred_gen"] = app.extensions["cc_web_credentials"].generation
    yield app, client, stream, now
    app.extensions["cc_begin_close"]()
    app.extensions["cc_finish_close"]()


def test_route_is_authenticated_read_only_and_starts_empty(runtime):
    app, client, stream, _ = runtime
    assert app.test_client().get("/api/analyzers").status_code == 401
    response = client.get("/api/analyzers")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    body = response.get_json()
    assert body["ble"]["summary"]["total"] == 0
    assert body["ble"]["rows"] == []
    assert body["ble"]["series"] == {}
    assert body["wifi"]["summary"]["total"] == 0
    assert body["wifi"]["rows"] == []
    assert body["wifi"]["channels"] == [
        {"channel": channel, "count": 0, "strongest": None} for channel in range(1, 15)]
    assert client.post("/api/analyzers").status_code == 405
    assert len(stream.observers) == 1


def test_get_does_not_open_a_board_or_network(runtime, monkeypatch):
    _, client, _, _ = runtime

    def forbidden(*_args, **_kwargs):
        raise AssertionError("a read attempted I/O")

    with monkeypatch.context() as patched:
        patched.setattr(DeviceManager, "open_connection", forbidden)
        patched.setattr("socket.socket", forbidden)
        assert client.get("/api/analyzers").status_code == 200


def test_app_recreation_detaches_old_observer(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    stream = Stream()
    first, _ = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                          analyzer_ingestor=stream, clock=lambda: 100.0)
    stream.emit("ble_found", {"mac": "aa:bb:cc:dd:ee:ff", "rssi": -40})
    assert first.extensions["cc_analyzers"].ble.get("aa:bb:cc:dd:ee:ff").hits == 1
    first.extensions["cc_begin_close"]()
    first.extensions["cc_finish_close"]()
    assert stream.observers == []

    second, _ = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                           analyzer_ingestor=stream, clock=lambda: 101.0)
    try:
        stream.emit("ble_found", {"mac": "aa:bb:cc:dd:ee:ff", "rssi": -50})
        assert len(stream.observers) == 1
        assert first.extensions["cc_analyzers"].ble.get("aa:bb:cc:dd:ee:ff").hits == 1
        assert second.extensions["cc_analyzers"].ble.get("aa:bb:cc:dd:ee:ff").hits == 1
    finally:
        second.extensions["cc_begin_close"]()
        second.extensions["cc_finish_close"]()


def test_route_matches_models_for_fresh_stale_and_hostile_names(runtime):
    app, client, stream, now = runtime
    ble_name = "<img src=x onerror=alert(1)>\nAP: 00:00:00:00:00:02"
    ssid = "<script>bad()</script>\nBLE: 00:00:00:00:00:03"
    stream.emit("ble_found", {"addr": "aa:bb:cc:dd:ee:ff", "name": ble_name,
                              "rssi": -45, "tracker": True})
    stream.emit("ap_found", {"bssid": "00:00:00:00:00:01", "ssid": ssid,
                             "channel": 44, "rssi": -50, "auth": "WPA2"})
    state = app.extensions["cc_analyzers"]
    body = client.get("/api/analyzers").get_json()
    assert body["ble"]["summary"] == state.ble.summary(now=now[0])
    assert len(body["ble"]["rows"]) == 1
    assert body["ble"]["rows"][0]["name"] == ble_name
    assert body["ble"]["series"]["aa:bb:cc:dd:ee:ff"] == [[100.0, -45]]
    assert body["wifi"]["summary"] == state.wifi.summary(now=now[0])
    assert body["wifi"]["rows"][0]["ssid"] == ssid
    assert body["wifi"]["rows"][0]["security_grade"] == "strong"
    assert body["wifi"]["channels"][-1] == {"channel": 44, "count": 1, "strongest": -50}
    assert body["ble"]["summary"]["total"] == 1
    assert body["wifi"]["summary"]["total"] == 1
    now[0] = 200.0
    stale = client.get("/api/analyzers").get_json()
    assert stale["ble"]["summary"]["fresh"] == 0
    assert stale["ble"]["series"] == {}
    assert stale["wifi"]["summary"]["fresh"] == 0
    assert stale["wifi"]["channels"] == [
        {"channel": channel, "count": 0, "strongest": None} for channel in range(1, 15)]


def test_route_rows_and_series_obey_model_bounds(runtime):
    app, client, stream, now = runtime
    state = app.extensions["cc_analyzers"]
    state.ble = BleAnalyzerModel(max_devices=2, max_samples=2)
    state.wifi = WifiAnalyzerModel(max_aps=2)
    for i in range(3):
        now[0] = 100.0 + i
        stream.emit("ble_found", {"mac": f"00:00:00:00:00:0{i}", "rssi": -40})
        stream.emit("ap_found", {"bssid": f"00:00:00:00:00:0{i}", "channel": 6,
                                 "rssi": -50})
    for i in range(3):
        now[0] = 103.0 + i
        stream.emit("ble_found", {"mac": "00:00:00:00:00:02", "rssi": -45 - i})
    body = client.get("/api/analyzers").get_json()
    assert {row["addr"] for row in body["ble"]["rows"]} == {
        "00:00:00:00:00:02", "00:00:00:00:00:01"}
    assert {row["bssid"] for row in body["wifi"]["rows"]} == {
        "00:00:00:00:00:02", "00:00:00:00:00:01"}
    assert body["ble"]["series"]["00:00:00:00:00:02"] == [[104.0, -46], [105.0, -47]]
