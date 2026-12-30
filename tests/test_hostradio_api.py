from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from src.ui.web import hostradio_api


@pytest.fixture
def radios():
    wifi, ble, deep = Mock(), Mock(), Mock()
    wifi.stopped.return_value = False
    wifi.adapters.return_value = [
        {"interface": "built-in", "external": False},
        {"interface": "usb1", "external": True},
        {"interface": "usb2", "external": True},
    ]
    wifi.status.return_value = {"selected": [], "active": True}
    ble.status.return_value = {"running": False, "restarts": 1}
    deep.status.return_value = {"listeners": [], "requested": False}
    deep.capabilities.return_value = [{"interface": "usb1", "reason": "needs privilege"}]
    services = {"hostradio": wifi, "host_ble": ble, "deepscan": deep}
    ctx = SimpleNamespace(
        admit=lambda: wifi.stopped,
        requires_auth=lambda view: view, requires_csrf=lambda view: view,
        local_only=True, behind_proxy=False, starting=lambda: nullcontext(True),
        service=services.get, load_settings=lambda: {"hostradio": {"tshark_path": "private"}},
        patch_settings=Mock(), audit=Mock(),
    )
    app = Flask(__name__)
    app.testing = True
    hostradio_api.register(app, ctx)
    return app.test_client(), ctx, services


def test_only_explicit_refresh_probes_adapters_and_capabilities(radios):
    client, ctx, services = radios
    wifi, deep = services["hostradio"], services["deepscan"]
    wifi.status.return_value["adapters_checked"] = False
    adapters = wifi.adapters.return_value
    wifi.adapters.return_value = []
    initial = client.get("/api/hostradio/state").json
    assert not initial["wifi"]["adapters_checked"] and not initial["adapters"]
    assert initial["capabilities_reason"] == "not looked yet"
    wifi.adapters.assert_called_once_with()
    deep.capabilities.assert_not_called()

    wifi.adapters.return_value = adapters
    wifi.status.return_value["adapters_checked"] = True
    assert client.post("/api/hostradio/refresh", json={}).json["count"] == 3
    wifi.adapters.assert_called_with(refresh=True)
    state = client.get("/api/hostradio/state")
    assert state.json["capabilities"][0]["reason"] == "needs privilege"
    assert state.json["adapters"][1]["interface"] == "usb1"
    assert state.json["tshark_configured"] and b"private" not in state.data
    wifi.adapters.assert_called_with()
    wifi.adapters.return_value = [{"interface": "new"}]
    assert not client.get("/api/hostradio/state").json["capabilities"]
    wifi.adapters.return_value = adapters
    ctx.load_settings = lambda: {}
    changed = client.get("/api/hostradio/state").json
    assert not changed["capabilities"] and changed["capabilities_reason"] == "not looked yet"
    deep.capabilities.assert_called_once_with()


def test_brief_state_keeps_listener_counts_without_checking_hardware(radios):
    client, _, services = radios
    listener = {"interface": "usb1", "frames": 8, "dropped": 2}
    services["deepscan"].status.return_value["listeners"] = [listener]
    services["host_ble"] = None
    short = client.get("/api/hostradio/state?brief=1").json
    assert short["deepscan"]["listeners"] == [listener]
    assert not short["ble"]["available"] and short["wifi"]["active"]
    services["deepscan"].capabilities.assert_not_called()
    services["hostradio"].adapters.assert_not_called()
    assert client.post("/api/hostradio/ble", json={"action": "on"}).status_code == 503


def test_sweep_summary_and_bluetooth_controls(radios):
    client, ctx, services = radios
    wifi, ble = services["hostradio"], services["host_ble"]
    wifi.sweep_now.return_value = {"ok": True, "count": 1, "observations": [{}]}
    result = client.post("/api/hostradio/sweep", json={"adapter": "usb1"})
    assert result.json == {"ok": True, "count": 1}
    wifi.sweep_now.assert_called_once_with("usb1", stopped=wifi.stopped)
    ble.start.return_value = ble.stop.return_value = {"ok": True}
    assert client.post("/api/hostradio/ble", json={"action": "on"}).status_code == 200
    ctx.starting = lambda: nullcontext(False)
    assert client.post("/api/hostradio/ble", json={"action": "on"}).status_code == 503
    assert client.post("/api/hostradio/ble", json={"action": "off"}).status_code == 200
    ble.start.assert_called_once_with(stopped=wifi.stopped)
    ble.stop.assert_called_once_with()


def test_deep_scan_uses_inventory_and_keeps_the_service_refusal(radios):
    client, _, services = radios
    wifi, deep = services["hostradio"], services["deepscan"]
    url = "/api/hostradio/deepscan"
    start = {"action": "start", "adapter": "usb1", "plan": "flock"}
    for bad in ({"adapter": "absent"}, {"adapter": {}}, {"plan": "unknown"}):
        assert client.post(url, json=start | bad).status_code == 400
    wifi.status.return_value = {"selected": ["usb1"]}
    assert client.post(url, json=start).status_code == 409
    deep.start.assert_not_called()
    wifi.status.return_value = {"selected": []}
    deep.start.return_value = {"ok": False, "reason": "needs privilege"}
    result = client.post(url, json=start)
    assert result.status_code == 409 and result.json["reason"] == "needs privilege"
    deep.start.assert_called_once_with("flock", wifi.adapters.return_value[:2],
                                       stopped=wifi.stopped)
    deep.stop.return_value = {"ok": True}
    assert client.post(url, json={"action": "stop"}).status_code == 200
    deep.stop.assert_called_once_with()


def test_forwarded_requests_cannot_probe_or_control_radios(radios):
    client, ctx, services = radios
    headers = {"X-Forwarded-For": "192.0.2.1"}
    assert not client.get("/api/hostradio/state", headers=headers).json["local"]
    services["deepscan"].capabilities.assert_not_called()
    for route in ("programs", "deepscan", "sweep", "ble", "refresh"):
        assert client.post("/api/hostradio/" + route, headers=headers, json={}).status_code == 403
    ctx.starting = lambda: nullcontext(False)
    assert client.post("/api/hostradio/refresh", json={}).status_code == 503
    services["hostradio"].adapters.assert_called_once_with()
    services["deepscan"].capabilities.assert_not_called()
    ctx.local_only = False
    assert client.post("/api/hostradio/programs", json={"path": ""}).status_code == 403
    ctx.patch_settings.assert_not_called()


def test_program_path_requires_a_local_tshark_version_and_can_be_cleared(radios, monkeypatch):
    client, ctx, _ = radios
    url = "/api/hostradio/programs"
    path = str(Path.cwd() / "tshark.exe")
    probe = SimpleNamespace(code=0, seen_gone=True, stdout="another program")
    capture = Mock(return_value=probe)
    monkeypatch.setattr(hostradio_api.tool_process, "capture", capture)
    monkeypatch.setattr(Path, "is_file", lambda self: True)
    for bad in ("tshark", "//server/share/tshark", path + ".cmd", None):
        assert client.post(url, json={"path": bad}).status_code == 400
    capture.assert_not_called()
    assert client.post(url, json={"path": path}).status_code == 400
    ctx.patch_settings.assert_not_called()
    probe.stdout = "TShark (Wireshark) 4.2.0"
    assert client.post(url, json={"path": path}).json["tshark_configured"]
    capture.assert_called_with([path, "--version"], whole=3)
    ctx.patch_settings.assert_called_once_with({"hostradio": {"tshark_path": path}})
    assert not client.post(url, json={"path": ""}).json["tshark_configured"]
    ctx.patch_settings.assert_called_with({"hostradio": {"tshark_path": ""}})
