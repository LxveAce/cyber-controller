from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.config import settings
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.health_monitor import AccessoryHealth
from src.core.storage import paths
from src.models.device import Device
from src.protocols.lxvenode import LxveNodeProtocol
from src.ui.web import app as web
from src.ui.web.workspace.kit import registry, routes

REPORT = "/api/health/inventory"
SCRIPT = "/work/assets/pages/devices/health/inventory.js"


def event(**data):
    return SimpleNamespace(event_type="link_state", data=data)


def test_each_field_expires_on_its_own_and_cannot_reappear():
    monitor = AccessoryHealth(lambda: now, lambda: 1700000000 + now)
    now = 0
    monitor.observe(event(vbus=False, batt=0, clock="00:00:00"), "USB-A")
    now = 59
    monitor.observe(event(vbus=True), "USB-A")
    fields = monitor.readings("USB-A")
    assert fields["battery"] == {"value": 0, "age_s": 59, "observed_at": 1700000000}
    assert fields["power"]["value"] is True
    assert fields["clock"]["value"] == "00:00:00"
    now = 60
    assert monitor.readings("USB-A")["battery"]["value"] is None
    assert monitor.readings("USB-A")["power"]["age_s"] == 1
    monitor.observe(event(present=False), "USB-A")
    monitor.observe(event(batt=40), "USB-A")
    fields = monitor.readings("USB-A")
    assert fields["power"]["value"] is None
    assert fields["power"]["age_s"] == 1
    assert fields["battery"]["value"] == 40
    monitor.forget("USB-A")
    assert not monitor.readings("USB-A")


def test_link_mode_is_not_usb_mode_and_only_explicit_usb_mode_renews_it(desktop):
    client, dm, observers = desktop
    sign_in(client)
    monitor = client.application.extensions["cc_accessory_health"]
    now = 0
    monitor._now = lambda: now
    monitor._wall = lambda: 1700000000 + now

    def receive(words):
        parsed = LxveNodeProtocol().parse_line("LXVENODE/1 link " + words)
        assert parsed.event_type == "link_state"
        for observer in observers:
            observer(parsed, "USB-A")
        return client.get(REPORT).json["ports"][0]["readings"]

    assert receive("mode=HUB") == {}
    fields = receive("vbus=0 batt=0 clock=00:00:00 usb_mode=hUb")
    assert fields["power"]["value"] is False
    assert fields["battery"]["value"] == 0
    assert fields["clock"]["value"] == "00:00:00"
    assert fields["usb_mode"]["value"] == "HUB"
    now = 59
    assert receive("usb_mode=otg")["battery"]["age_s"] == 59
    now = 60
    fields = receive("mode=HUB")
    assert fields["usb_mode"] == dict(value="OTG", age_s=1, observed_at=1700000059)
    for name in ("clock", "power", "battery"):
        assert fields[name] == dict(value=None, age_s=60, observed_at=1700000000)
    now = 61
    fields = receive("usb_mode=host")
    assert fields["usb_mode"] == dict(value=None, age_s=0, observed_at=1700000061)
    assert fields["battery"]["age_s"] == 61
    monitor.observe(event(usb_mode=False), "USB-A")
    assert monitor.readings("USB-A")["usb_mode"]["value"] is None
    dm.open_connection.assert_not_called()


@pytest.mark.parametrize("bad", [True, -1, 101, "98", float("nan"), None])
def test_unsupported_fields_never_report_healthy(bad):
    monitor = AccessoryHealth()
    monitor.observe(event(vbus=1, batt=bad, clock="25:01:00", other="ignored"), "A")
    fields = monitor.readings("A")
    assert set(fields) == {"battery", "power", "clock"}
    assert all(r["value"] is None for r in fields.values())
    monitor.observe(SimpleNamespace(event_type="ap_found", data={"batt": 90}), "B")
    assert not monitor.readings("B")


@pytest.fixture
def desktop(monkeypatch, data_root, request):
    data_root.mkdir()
    monkeypatch.setattr(web, "load_or_create_secret_key", lambda: "fixture")
    monkeypatch.setattr(web, "resolve_web_credentials",
                        lambda *_: (SimpleNamespace(generation="sample"), False))
    monkeypatch.setattr(web.web_lockout, "status", lambda _address: {"locked": False})
    monkeypatch.setattr(web.web_lockout, "take_attempt", lambda _address: {"locked": False})
    if hasattr(request, "param"):
        paths.file("settings").write_bytes(request.param)
        monkeypatch.setattr(settings, "_set_aside", Mock(
            side_effect=AssertionError("Inventory triggered settings recovery")))
    else:
        settings.patch_settings({"serial": {"default_port": "USB-B"}})
    dm = DeviceManager()
    dm._devices = {p: Device(p, connected=True) for p in ("USB-A", "USB-B")}
    dm._conn_owners = {"USB-A": {"terminal", "web"}, "USB-B": {"wardrive"}}
    dm.scan_ports = Mock(side_effect=AssertionError("unexpected scan"))
    dm.open_connection = dm.close_connection = dm.send_text = Mock(
        side_effect=AssertionError("unexpected board access"))
    flash = FlashEngine()
    flash.active_ports = lambda: ["USB-A"]
    flash.held_ports = lambda: ["USB-C"]
    observers = []
    ingestor = SimpleNamespace(add_event_observer=observers.append,
                               remove_event_observer=observers.remove)
    app, _ = web.create_app(dm, flash, EventBus(), TargetPool(), analyzer_ingestor=ingestor)
    app.testing = True
    client = app.test_client()
    try:
        yield client, dm, observers
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()
        assert not observers


def sign_in(client):
    with client.session_transaction() as session:
        session.update(authenticated=True, cred_gen="sample", csrf="sample")


@pytest.mark.parametrize("desktop", [b"x"], indirect=True)
def test_factory_and_inventory_leave_unreadable_settings_in_place(desktop):
    client, dm, _ = desktop
    assert paths.file("settings").read_bytes() == b"x"
    sign_in(client)
    snapshot = client.get(REPORT).json
    assert snapshot["startup"] is None
    assert snapshot["run_only"] is True
    assert paths.file("settings").read_bytes() == b"x"
    assert settings.recovery_outcome() is None
    dm.scan_ports.assert_not_called()


def test_startup_preference_precedes_the_first_inventory_request(desktop):
    client, _, _ = desktop
    settings.patch_settings({"serial": {"default_port": "USB-A"}})
    sign_in(client)
    snapshot = client.get(REPORT).json
    assert snapshot["startup"] == "USB-B"
    assert snapshot["next_start"] == "USB-A"
    assert snapshot["run_only"] is False


def test_refused_inventory_read_does_not_change_settings_write_state(desktop, monkeypatch):
    client, _, _ = desktop
    sign_in(client)
    with monkeypatch.context() as patch:
        patch.setattr(settings, "open", Mock(side_effect=PermissionError), raising=False)
        snapshot = client.get(REPORT).json
        assert snapshot["startup"] == "USB-B"
        assert snapshot["run_only"] is True
        assert settings.last_change_written()
        assert settings.recovery_outcome() is None
    assert client.get(REPORT).json["next_start"] == "USB-B"


def test_factory_mount_is_private_and_keeps_the_existing_entry(desktop):
    client, dm, _ = desktop
    assert client.get(REPORT).status_code == 401
    assert client.get(SCRIPT).status_code == 404
    client.application.config["WORKSPACE_ENABLED"] = True
    for url in (REPORT, SCRIPT, "/api/work/routes", "/work/assets/kit/frame.js",
                "/work/devices/inventory"):
        assert client.get(url).status_code == 401
    client.application.config["WORKSPACE_ENABLED"] = False
    sign_in(client)
    assert client.get("/").location == "/reform"
    assert client.get("/work/devices/inventory").status_code == 404
    client.application.config["WORKSPACE_ENABLED"] = True
    response = client.get("/api/work/routes")
    assert response.cache_control.no_store
    modules = {m["slug"]: m for m in response.json["modules"]}
    assert {"inventory", "health", "frame", "appearance", "routes", "contract"} <= modules.keys()
    health = modules["health"]
    assert health["page"] == "inventory"
    assert {"name": "inventory", "title": "Top board and shared ports"} in health["panels"]
    assert SCRIPT.removeprefix("/work/assets/") in health["extensions"]
    with client.get(SCRIPT) as asset:
        assert asset.status_code == 200
        assert asset.cache_control.no_store
    assert client.get(SCRIPT[:-3] + ".json").status_code == 404
    assert client.get("/work/assets/kit/routes.py").status_code == 404
    dm.scan_ports.assert_not_called()


def test_health_registry_reports_ports_without_another_editor():
    path = "pages/devices/health.json"
    host = registry.read_manifest(routes.ROOT / path)
    handlers = {item["handler"] for item in host["commands"]}
    commands = registry.Registry(
        registry.load_manifests({path}), pages={"inventory"},
        handlers=handlers | {"health.refreshInventory"},
        roles={"viewer", "operator"}, contexts={"document"}, capabilities=set(),
    )

    def visible(role):
        view = commands.snapshot(registry.Access(role, "browser", {}))
        return {item["id"]: item for item in view["commands"]}

    assert "health.preferPort" not in visible("viewer")
    assert visible("viewer")["health.refreshInventory"]["dangerClass"] == ["READ"]
    assert "health.preferPort" not in visible("operator")
    assert visible("operator")["health.refreshInventory"]["dangerClass"] == ["READ"]


def test_passive_reports_and_preference_leave_shared_owners_alone(desktop):
    client, dm, observers = desktop
    sign_in(client)
    for observe in observers:
        observe(event(vbus=True, batt=73, clock="12:34:56"), "USB-A")
    response = client.get(REPORT)
    assert response.cache_control.no_store
    snapshot = response.json
    assert snapshot["startup"] == snapshot["next_start"] == "USB-B"
    rows = {row["port"]: row for row in snapshot["ports"]}
    assert rows["USB-A"]["readings"]["battery"]["value"] == 73
    assert set(rows["USB-A"]["owners"]) == {"Terminal", "Web", "Board job"}
    assert rows["USB-C"]["owners"] == ["Board tool (release unconfirmed)"]
    assert rows["USB-B"]["readings"] == {}
    dm.scan_ports.assert_not_called()
    change = {"serial": {"default_port": "USB-A"}}
    assert client.post("/api/settings", json=change).status_code == 403
    dm.scan_ports = Mock(return_value=dm.list_devices())
    saved = client.post("/api/settings", json=change, headers={"X-CSRF-Token": "sample"})
    assert saved.json["ok"]
    assert settings.load_settings()["serial"]["default_port"] == "USB-A"
    dm._devices["USB-A"].connected = False
    updated = client.get(REPORT).json
    assert updated["next_start"] == "USB-A"
    assert updated["startup"] == "USB-B"
    assert updated["ports"][0]["readings"]["battery"]["value"] is None
    assert dm._conn_owners["USB-A"] == {"terminal", "web"}
    dm.open_connection.assert_not_called()
