from contextlib import nullcontext
from threading import Event, Thread, current_thread
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from src.core.field.hub import FieldHub
from src.core.hostradio import service, wifi_inventory, wifi_sweep
from src.ui.web import hostradio_api


@pytest.fixture
def desktop(monkeypatch):
    adapter = dict(interface="wifi0", phy="phy0", bands=["5"], external=True)
    inventory = Mock(return_value=[adapter, dict(adapter, interface="alias")])
    direct = Mock(return_value=[])
    monkeypatch.setattr(wifi_inventory, "wifi_adapters", inventory)
    monkeypatch.setattr(wifi_sweep.Scanner, "sweep", direct)
    services = {}
    ctx = SimpleNamespace(
        admit=lambda: lambda: False,
        hub=FieldHub(), service=services.get, local_only=True, behind_proxy=False,
        requires_auth=lambda view: view, requires_csrf=lambda view: view,
        starting=lambda: nullcontext(True), patch_settings=Mock(),
    )
    app = Flask(__name__)
    app.testing = True
    hostradio_api.register(app, ctx)
    helper = Mock(spec=["describe", "sweep"])
    helper.describe.return_value = {"version": "1.2.3", "operations": ["sweep", "unknown"]}
    helper.sweep.return_value = []
    yield SimpleNamespace(ctx=ctx, client=app.test_client(), services=services,
                          inventory=inventory, direct=direct, helper=helper)
    if "hostradio" in services:
        services["hostradio"].close()


def attach(desktop, helper):
    host = service.build(desktop.ctx, helper=helper)
    desktop.services["hostradio"] = host
    return host


def observations(interface):
    batch = wifi_sweep._Batch(interface, 5, {})
    batch.add("02:00:00:00:00:01", "Sample", "", mhz=5180, rssi=-65)
    return batch.rows


def test_state_negotiates_once_without_starting_work_or_changing_access(desktop):
    desktop.ctx.hostradio_helper = desktop.helper
    desktop.services["hostradio"] = service.build(desktop.ctx)
    for suffix in ("", "?brief=1"):
        wifi = desktop.client.get("/api/hostradio/state" + suffix).json["wifi"]
        assert wifi["service"] == dict(mode="helper", version="1.2.3", operations=["sweep"],
                                       direct_operations=["adapters", "sweep"], reason="")
        assert "1.2.3" in wifi["fallback"] and "sweeps" in wifi["fallback"]
        assert not wifi["adapters_checked"] and not wifi["owners"]
    desktop.helper.describe.assert_called_once_with()
    desktop.inventory.assert_not_called()
    desktop.direct.assert_not_called()
    desktop.helper.sweep.assert_not_called()
    desktop.ctx.patch_settings.assert_not_called()

    seen = []
    desktop.ctx.hub.subscribe("observation", seen.append)
    desktop.helper.sweep.return_value = observations("wifi0")
    result = desktop.client.post("/api/hostradio/sweep", json={"adapter": "wifi0"})
    assert result.status_code == 200 and result.json["count"] == 1
    assert result.json["method"] == "local service" and "observations" not in result.json
    assert len(seen) == 1 and seen[0].source.id == "wifi0"
    desktop.direct.assert_not_called()


@pytest.mark.parametrize("description", [
    None, OSError("private details"), {}, {"version": "2.0", "operations": ["sweep"]},
    {"version": "1.0", "operations": ["unknown"]},
    {"version": "1.0", "operations": "sweep"},
    {"version": "1.0 private details", "operations": ["sweep"]},
])
def test_unavailable_or_incompatible_service_uses_desktop(desktop, description):
    if isinstance(description, OSError):
        desktop.helper.describe.side_effect = description
    else:
        desktop.helper.describe.return_value = description
    host = attach(desktop, desktop.helper if description is not None else None)
    state = desktop.client.get("/api/hostradio/state").json["wifi"]
    assert state["service"]["mode"] == "direct"
    assert state["service"]["reason"] and not state["service"]["operations"]
    assert "Desktop" in state["fallback"] and "private details" not in str(state)
    desktop.inventory.assert_not_called()
    assert host.sweep_now("wifi0")["ok"]
    desktop.direct.assert_called_once_with()
    desktop.helper.sweep.assert_not_called()


def test_unknown_requests_and_remote_control_do_no_work(desktop):
    host = attach(desktop, desktop.helper)
    for options in ({"operation": "unknown"}, {"hostradio": {}, "operation": "unknown"},
                    {"deep_scan": True, "deep_scan_plan": "unknown"}, {"wifi": "yes"}):
        assert not host.start("drive", options)["ok"]
    url = "/api/hostradio/sweep"
    assert desktop.client.post(url, json={"adapter": "wifi0", "operation": "unknown"}).status_code == 400
    assert desktop.client.post(url, json={"adapter": "wifi0"},
                               headers={"X-Forwarded-For": "192.0.2.1"}).status_code == 403
    desktop.inventory.assert_not_called()
    assert not host.sweep_now("absent")["ok"]
    assert not host.sweep_now({"interface": "wifi0", "operation": "unknown"})["ok"]
    desktop.helper.sweep.assert_not_called()
    desktop.direct.assert_not_called()


def test_bad_sweep_never_retries_on_desktop_or_publishes_a_partial_batch(desktop):
    host = attach(desktop, desktop.helper)
    seen = []
    desktop.ctx.hub.subscribe("observation", seen.append)
    desktop.helper.sweep.side_effect = [
        OSError("private details"), observations("wifi0") + observations("alias"), [],
    ]
    for _ in range(2):
        reply = host.sweep_now("wifi0")
        assert not reply["ok"] and "private details" not in str(reply)
        assert not host.status()["owners"]
    assert host.sweep_now("alias")["ok"] and not seen
    desktop.direct.assert_not_called()


@pytest.mark.parametrize("identity", ["phy", "guid"])
def test_claim_lasts_through_cancellation_and_excludes_other_owners(desktop, identity):
    if identity == "guid":
        desktop.inventory.return_value = [
            dict(interface="wifi0", guid="ABCD"), dict(interface="alias", guid="abcd"),
        ]
    entered, finish = Event(), Event()
    replies = []

    def sweep(interface, stop):
        entered.set()
        assert finish.wait(5)
        return observations(interface)

    desktop.helper.sweep.side_effect = sweep
    host = attach(desktop, desktop.helper)
    other = service.build(desktop.ctx)
    deep = desktop.services["deepscan"] = Mock()
    deep.status.return_value = {"running": False}
    first = Thread(target=lambda: replies.append(host.sweep_now("wifi0")))
    first.start()
    try:
        assert entered.wait(3)
        assert host.status()["owners"] == {"wifi0": "sweep", "alias": "sweep"}
        assert not host.sweep_now("alias")["ok"]
        assert not other.start("second", {})["ok"]
        for adapter in ("alias", "auto"):
            response = desktop.client.post("/api/hostradio/deepscan",
                                           json={"action": "start", "adapter": adapter})
            assert response.status_code == 409
        deep.start.assert_not_called()
        host.cancel_all()
        assert not other.sweep_now("alias")["ok"]
        desktop.helper.sweep.assert_called_once()
        desktop.direct.assert_not_called()
    finally:
        finish.set()
        first.join(3)
        other.close()
    assert not first.is_alive() and not replies[0]["ok"]
    assert not host.status()["owners"]
    assert host.sweep_now(desktop.inventory.return_value[1])["ok"]


def test_drive_claims_one_physical_adapter_and_rejects_a_second_session(desktop):
    host = attach(desktop, desktop.helper)
    entered = Event()
    workers = []

    def sweep(interface, stop):
        workers.append(current_thread())
        entered.set()
        stop.wait(5)
        return []

    desktop.helper.sweep.side_effect = sweep
    try:
        assert host.start("first", {})["selected"] == ["wifi0"]
        assert entered.wait(3)
        assert not host.start("second", {})["ok"]
        assert host.status()["session_id"] == "first"
        assert not host.sweep_now("alias")["ok"]
        desktop.inventory.return_value = [dict(interface="another", external=True)]
        assert not host.sweep_now("absent")["ok"]
        assert host.status()["selected"] == ["wifi0"]
        assert not desktop.helper.sweep.call_args.args[1].is_set()
        desktop.helper.sweep.assert_called_once()
        desktop.direct.assert_not_called()
    finally:
        host.stop()
        for worker in workers:
            worker.join(3)
    assert not host.status()["owners"]


def test_existing_listener_owns_all_names_of_a_radio(desktop):
    host = attach(desktop, desktop.helper)
    deep = desktop.services["deepscan"] = Mock()
    deep.status.return_value = dict(running=True, listeners=[{"original": "wifi0", "interface": "mon0"}])
    assert not host.sweep_now("alias")["ok"]
    assert not host.start("drive", {})["ok"]
    deep.stop.assert_not_called()
    desktop.helper.sweep.assert_not_called()
    desktop.direct.assert_not_called()
