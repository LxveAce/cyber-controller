from __future__ import annotations

import itertools
import re
from contextlib import ExitStack, contextmanager
from unittest.mock import patch

import pytest

pytest.importorskip("flask")

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.models.device import Device
from src.security.web_auth import new_csrf_token
from src.ui.web.app import create_app


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    # Isolate the gate config so a test never touches the real machine gate.
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


@pytest.fixture(autouse=True)
def _close_apps(monkeypatch, _creds):
    """Drain each test's admitted work before its credentials and capture are torn down."""
    apps = []
    factory = create_app

    def tracked(*args, **kwargs):
        app, socketio = factory(*args, **kwargs)
        apps.append(app)
        return app, socketio

    monkeypatch.setitem(globals(), "create_app", tracked)
    try:
        yield
    finally:
        # Fence every app first. ExitStack still closes the others if one cleanup raises.
        with ExitStack() as cleanup:
            for app in apps:
                cleanup.callback(app.extensions["cc_finish_close"])
            for app in apps:
                app.extensions["cc_begin_close"]()


def _client(dm, authed=True):
    app, _sio = create_app(dm, FlashEngine(), EventBus(), TargetPool())
    c = app.test_client()
    if authed:
        with c.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = c.application.extensions["cc_web_credentials"].generation
            sess["csrf"] = new_csrf_token()
    return c


def test_reform_requires_auth():
    c = _client(DeviceManager(), authed=False)
    assert c.get("/reform").status_code == 401


def test_reform_renders_the_shell_and_live_regions():
    c = _client(DeviceManager())
    body = c.get("/reform").get_data(as_text=True)
    assert c.get("/reform").status_code == 200
    for needle in ("DEVICE", "HUNT", "OPERATE", "CRACK", "MAP", "System Health", "Cross-Comm"):
        assert needle in body, f"missing shell element: {needle}"
    for needle in ("reform.css", "reform.js", 'data-metric="cpu"', "dash-devices", "dash-pool"):
        assert needle in body, f"missing live hook: {needle}"


def test_reform_lists_connected_device():
    dm = DeviceManager()
    dm.add_device(Device(port="COM9", name="Marauder", firmware="marauder", connected=True))
    body = _client(dm).get("/reform").get_data(as_text=True)
    assert "COM9" in body
    assert 'id="armlamp-sel"' in body
    assert 'id="sel-title">none selected</span>' in body
    assert '<div id="sel-body" hidden>' in body


def test_reform_polish_batch_honesty_and_wiring():
    body = _client(DeviceManager()).get("/reform").get_data(as_text=True)
    # The page script needs both lamps and their .lt spans to show changes in arm state.
    for needle in ('id="lamp-top"', 'id="armlamp-op"', 'class="lt"'):
        assert needle in body, f"armed-state hook missing: {needle}"
    assert "Flash OS" not in body and "Get flash command" in body
    assert "Export&#8230;" not in body and "Export…" not in body
    assert re.findall(r'id="subtab-map-([^"]+)"', body) == ["layers", "flock", "offline"]
    assert 'class="card2"' in body
    assert "text-align:center;color:var(--mut);padding:22px;border:1px dashed" not in body
    # The command grid needs the flexible track to fit more than one column.
    assert 'class="split ops"' in body


def test_reform_a11y_and_inert_toggle_removal():
    body = _client(DeviceManager()).get("/reform").get_data(as_text=True)
    # The flash engine ignores these options, so the page mustn't offer them.
    assert "set-flash-verify" not in body and "set-flash-backup" not in body
    assert "Verify after flash" not in body and "Back up flash before write" not in body
    # The script adds roles and roving tabindex at runtime.
    assert 'class="visually-hidden">Cyber Controller</h1>' in body
    assert 'id="lamp-top" role="status"' in body
    assert 'id="armlamp-op" role="status"' in body
    assert body.count('role="status"') >= 2
    assert 'rel="icon"' in body and "favicon.svg" in body
    assert 'name="theme-color"' in body
    assert 'id="os-rescan" class="linkbtn"' in body
    assert 'href="#" id="os-rescan"' not in body


def test_reform_selected_device_card_waits_for_explicit_selection():
    dm = DeviceManager()
    dev = Device(port="COM9", name="Marauder", firmware="marauder", connected=True, health="alive")
    dev.runtime_capabilities = frozenset({"wifi", "ble"})
    dev.telemetry = {"board": "esp32-s3", "fw": "v1.5b", "heap": 214 * 1024}
    dm.add_device(dev)
    client = _client(dm)
    body = client.get("/reform").get_data(as_text=True)
    assert 'id="sel-title">none selected</span>' in body
    assert '<div id="sel-body" hidden>' in body
    assert "Select a device to view its reported details." in body
    assert "fw v1.5b" not in body and "heap 214 KB" not in body
    assert 'id="sel-capabilities"></div>' in body
    data = next(d for d in client.get("/api/devices").get_json() if d["port"] == "COM9")
    assert data["runtime_capabilities"] == ["ble", "wifi"]
    assert data["telemetry"] == {"board": "esp32-s3", "fw": "v1.5b", "heap": 214 * 1024}


def test_system_health_endpoint_shape():
    c = _client(DeviceManager())
    r = c.get("/api/system-health")
    assert r.status_code == 200
    data = r.get_json()
    for key in ("cpu_percent", "memory_percent", "disk_percent", "gps_fix"):
        assert key in data
    assert r.headers.get("Cache-Control") == "no-store"


def test_system_health_requires_auth():
    c = _client(DeviceManager(), authed=False)
    assert c.get("/api/system-health").status_code == 401


def test_quick_commands_returns_real_registry_for_firmware():
    # Commands come from the firmware's own registry.
    c = _client(DeviceManager())
    data = c.get("/api/quick-commands?firmware=marauder").get_json()
    assert data["firmware"] == "marauder"
    assert data["groups"], "marauder should expose grouped commands"
    assert all(g["category"] in {"Scanning", "Attack", "Network", "Other"} for g in data["groups"])
    cmds = [cmd for g in data["groups"] for cmd in g["commands"]]
    assert any(cmd["command"] == "scanall" for cmd in cmds)
    assert all(set(cmd) == {"command", "label", "danger", "native"} for cmd in cmds)


def test_quick_commands_requires_auth():
    c = _client(DeviceManager(), authed=False)
    assert c.get("/api/quick-commands?firmware=marauder").status_code == 401


def test_gate_status_returns_booleans_never_secrets():
    # The settings page only needs the gate state. Keep credentials out of the response.
    from src.security import access_gate
    c = _client(DeviceManager())
    data = c.get("/api/gate-status").get_json()
    assert set(data) == set(access_gate.gate_state()) | {"configured", "recovery_proven",
                                                         "unprotected_files"}
    unprotected = data["unprotected_files"]
    assert set(unprotected) <= {"count", "files"} and type(unprotected["count"]) is int
    assert all(set(item) == {"kind", "reason"} for item in unprotected.get("files", ()))
    assert data["state"] in ("unconfigured", "configured", "corrupt")
    assert data["configured"] is (data["state"] == "configured")
    assert "password" not in data and "key" not in data and "verifier" not in data
    assert "salt" not in str(data) and "hash" not in str(data)


def test_gate_status_of_a_corrupt_gate_says_corrupt_and_not_unconfigured(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    monkeypatch.setenv("CC_VAULT_DIR", str(tmp_path))
    (tmp_path / "access_gate.json").write_text('{"policy": 3}', encoding="utf-8")
    data = _client(DeviceManager()).get("/api/gate-status").get_json()
    assert data["state"] == "corrupt" and data["configured"] is False


def test_gate_status_that_cannot_be_read_is_an_error_not_an_open_gate(monkeypatch):
    from src.security import access_gate

    def broken():
        raise OSError("the disk went away")

    monkeypatch.setattr(access_gate, "gate_state", broken)
    answer = _client(DeviceManager()).get("/api/gate-status")
    assert answer.status_code == 503
    assert "configured" not in answer.get_json()


def test_gate_status_requires_auth():
    c = _client(DeviceManager(), authed=False)
    assert c.get("/api/gate-status").status_code == 401


def test_crack_tools_is_detection_only():
    # Checking availability must never start a job. Each run requires consent.
    c = _client(DeviceManager())
    data = c.get("/api/crack-tools").get_json()
    assert "native" in data["backends"]
    assert isinstance(data["tools"], list)


def test_crack_tools_say_first_that_a_bundled_tool_was_left_out(monkeypatch):
    from src.core import tool_bundle
    from src.core.tool_installer import guidance_for

    monkeypatch.setattr(tool_bundle, "left_out",
                        lambda tool: "Left out." if tool == "aircrack-ng" else "")
    rows = {row["tool"]: row["guidance"]
            for row in _client(DeviceManager()).get("/api/crack-tools").get_json()["availability"]}
    assert rows["aircrack-ng"] == "Left out. " + guidance_for("aircrack-ng")
    assert rows["hashcat"] == guidance_for("hashcat")


def test_crack_tools_requires_auth():
    c = _client(DeviceManager(), authed=False)
    assert c.get("/api/crack-tools").status_code == 401


def test_nodes_status_fails_closed_locked():
    # A locked vault must hide even the list of nodes.
    c = _client(DeviceManager())
    data = c.get("/api/nodes-status").get_json()
    assert data["unlocked"] is False
    assert data["rows"] == []


def test_nodes_status_requires_auth():
    c = _client(DeviceManager(), authed=False)
    assert c.get("/api/nodes-status").status_code == 401


def test_flock_bbox_validation():
    c = _client(DeviceManager())
    assert c.get("/api/flock?bbox=1,2,3").status_code == 400        # not four values
    assert c.get("/api/flock?bbox=a,b,c,d").status_code == 400      # not numbers


def test_flock_refuses_an_area_too_large_for_overpass(monkeypatch):
    from src.core import flock_osm

    def fetch(*_a, **_k):
        raise AssertionError("a too-large area must not reach Overpass")

    monkeypatch.setattr(flock_osm, "_default_fetch", fetch)
    reply = _client(DeviceManager()).get("/api/flock?bbox=-90,-180,90,180")
    assert reply.status_code == 400 and "too large" in reply.get_json()["error"]


def test_flock_imports_cameras(monkeypatch):
    # Use a fake response to keep the test offline.
    from src.core import flock_osm

    sample = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-74.0, 40.71]},
         "properties": {"ssid": "CityCam", "mac": "osm:1"}},
    ]}
    monkeypatch.setattr(flock_osm, "fetch_alpr_geojson", lambda bbox, **k: sample)
    c = _client(DeviceManager())
    data = c.get("/api/flock?bbox=40.70,-74.02,40.75,-73.96").get_json()
    assert data["count"] == 1
    assert data["cameras"][0]["lat"] == 40.71 and data["cameras"][0]["lon"] == -74.0
    assert data["attribution"]  # ODbL attribution surfaced


def test_flock_requires_auth():
    c = _client(DeviceManager(), authed=False)
    assert c.get("/api/flock?bbox=0,0,1,1").status_code == 401


def _client_with_pool(pool):
    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), pool)
    c = app.test_client()
    with c.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = c.application.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok-xyz"
    return c


def test_targets_clear_empties_the_pool():
    from src.models.target import Target, TargetType

    pool = TargetPool()
    pool.add(Target(mac="AA:BB:CC:DD:EE:01", target_type=TargetType.AP, ssid="net", rssi=-50))
    assert pool.count == 1
    c = _client_with_pool(pool)
    r = c.post("/api/targets/clear", headers={"X-CSRF-Token": "tok-xyz"})
    assert r.status_code == 200
    assert r.get_json()["count"] == 1
    assert pool.count == 0


def test_targets_clear_requires_csrf():
    c = _client(DeviceManager())  # authed but no CSRF header
    assert c.post("/api/targets/clear").status_code == 403


def test_targets_export_is_csv_download():
    from src.models.target import Target, TargetType

    pool = TargetPool()
    pool.add(Target(mac="AA:BB:CC:DD:EE:02", target_type=TargetType.AP, ssid="MyNet", rssi=-60))
    c = _client_with_pool(pool)
    r = c.get("/api/targets/export")
    assert r.status_code == 200
    assert "text/csv" in r.content_type
    assert "attachment" in r.headers.get("Content-Disposition", "")
    assert "MyNet" in r.get_data(as_text=True)


def test_targets_export_requires_auth():
    c = _client(DeviceManager(), authed=False)
    assert c.get("/api/targets/export").status_code == 401


def test_macros_list_is_display_only_no_path_leak():
    # The browser has no use for local macro paths.
    c = _client(DeviceManager())
    r = c.get("/api/macros")
    assert r.status_code == 200
    data = r.get_json()
    assert set(data) == {"macros", "skipped", "store", "recording", "firmwares"}
    for m in data["macros"]:
        assert set(m) == {"id", "store", "revision", "name", "description", "device_protocol",
                          "steps", "variables", "dangerous", "starter"}
        assert "path" not in m


def test_macros_requires_auth():
    c = _client(DeviceManager(), authed=False)
    assert c.get("/api/macros").status_code == 401


class _FakeConn:
    is_connected = True

    def __init__(self):
        self.writes = []

    def write(self, s):
        self.writes.append(s)


def _macro_run_client(tmp_path):
    from src.core.macro_recorder import Macro, MacroRecorder, MacroStep

    rec = MacroRecorder(macros_dir=tmp_path)
    rec.save_macro(Macro(name="Recon Sweep", steps=[MacroStep(command="scanall")],
                         device_protocol="marauder"))
    rec.save_macro(Macro(name="[TEMPLATE] Deauth", steps=[MacroStep(command="attack -t deauth")],
                         device_protocol="marauder"))
    dm = DeviceManager()
    dm.add_device(Device(port="COM9", name="M", firmware="marauder", connected=True))
    dm._connections["COM9"] = _FakeConn()
    app, _sio = create_app(dm, FlashEngine(), EventBus(), TargetPool(), macro_recorder=rec)
    c = app.test_client()
    with c.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = c.application.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
    return c


class _ProbeConn:
    """The fake board's help reply contains the command names that identify Marauder."""
    is_connected = True

    def __init__(self, reply_lines):
        self._reply = list(reply_lines)
        self._cbs = []
        self.writes = []

    def on_line(self, cb):
        self._cbs.append(cb)

    def remove_line_callback(self, cb):
        if cb in self._cbs:
            self._cbs.remove(cb)

    def write(self, s):
        self.writes.append(s)
        if str(s).strip() == "help":
            for ln in self._reply:
                for cb in list(self._cbs):
                    cb(ln)


def test_web_identify_detects_firmware(monkeypatch):
    # Connect only listens. Identify asks the board which firmware it runs.
    dm = DeviceManager()
    dm.add_device(Device(port="COM9", name="ESP32", connected=False))
    conn = _ProbeConn(["ESP32 Marauder v1.12.3", "scanall", "sniffpmkid", "evilportal"])
    dm._connections["COM9"] = conn
    # The route passes the saved baud rate to open_connection.
    monkeypatch.setattr(dm, "open_connection", lambda port, baud=None, owner=None: conn)
    app, _sio = create_app(dm, FlashEngine(), EventBus(), TargetPool())
    c = app.test_client()
    with c.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = c.application.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
    r = c.post("/api/connect", json={"port": "COM9"}, headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 200
    assert r.get_json()["identified"] is False and conn.writes == []
    r = c.post("/api/device/identify", json={"port": "COM9"}, headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 200
    assert r.get_json()["firmware"] == "marauder"
    assert dm.get_device("COM9").firmware == "marauder"


def test_remote_access_reveals_generated_password(monkeypatch):
    # A windowed build hides stderr. A signed-in desktop user needs the one-time password to
    # connect a phone. Only reveal it on a loopback bind.
    monkeypatch.delenv("CC_WEB_PASS", raising=False)
    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                           host_shell_loopback=True)
    c = app.test_client()
    with c.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = c.application.extensions["cc_web_credentials"].generation
    r = c.get("/api/remote-access")
    assert r.status_code == 200
    body = r.get_json()
    assert body["generated"] is True
    assert body["revealed"] is True
    assert isinstance(body["password"], str) and len(body["password"]) >= 12
    assert body["username"] == "admin"


def test_remote_access_withholds_password_over_lan(monkeypatch):
    # A LAN response could expose a reusable password in cleartext. Report only whether one
    # exists.
    monkeypatch.delenv("CC_WEB_PASS", raising=False)
    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                           host_shell_loopback=False)
    c = app.test_client()
    with c.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = c.application.extensions["cc_web_credentials"].generation
    body = c.get("/api/remote-access").get_json()
    assert body["generated"] is True
    assert body["revealed"] is False
    assert body["password"] is None


def test_remote_access_never_echoes_user_set_password(monkeypatch):
    # Never return a user-chosen password, even on loopback.
    monkeypatch.setenv("CC_WEB_PASS", "owner-chosen-secret")
    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                           host_shell_loopback=True)
    c = app.test_client()
    with c.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = c.application.extensions["cc_web_credentials"].generation
    body = c.get("/api/remote-access").get_json()
    assert body["generated"] is False
    assert body["password"] is None


def test_remote_access_requires_auth():
    c = _client(DeviceManager(), authed=False)
    assert c.get("/api/remote-access").status_code == 401


def test_broadcast_metadata_danger_verb_gated_by_firmware():
    # A command can require consent on just one target. The firmware metadata decides when the
    # verb alone is ambiguous.
    dm = DeviceManager()
    dm.add_device(Device(port="COM9", name="BlueStress", firmware="bluestress", connected=True))
    dm._connections["COM9"] = _ProbeConn([])
    app, _sio = create_app(dm, FlashEngine(), EventBus(), TargetPool())
    c = app.test_client()
    with c.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = c.application.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
    r = c.post("/api/broadcast", json={"command": "START", "ports": ["COM9"]},
               headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 403
    r2 = c.post("/api/broadcast", json={"command": "START", "ports": ["COM9"], "consent": True},
                headers={"X-CSRF-Token": "tok"})
    assert r2.status_code == 200


def test_macro_run_offensive_refused_without_consent(tmp_path):
    # The route requires consent even though the engine also refuses an unarmed run.
    c = _macro_run_client(tmp_path)
    r = c.post("/api/macros/run", json={"name": "[TEMPLATE] Deauth", "port": "COM9"},
               headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 403


def test_macro_run_offensive_allowed_with_consent(tmp_path):
    c = _macro_run_client(tmp_path)
    body = {"name": "[TEMPLATE] Deauth", "port": "COM9", "consent": True}
    r = c.post("/api/macros/run", json=body, headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 202


def test_macro_run_recon_no_consent_needed(tmp_path):
    c = _macro_run_client(tmp_path)
    r = c.post("/api/macros/run", json={"name": "Recon Sweep", "port": "COM9"},
               headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 202


def test_macro_run_requires_csrf():
    c = _client(DeviceManager())
    assert c.post("/api/macros/run").status_code == 403


def test_macro_run_requires_auth():
    c = _client(DeviceManager(), authed=False)
    assert c.post("/api/macros/run").status_code == 401


def _broadcast_client():
    dm = DeviceManager()
    conns = {}
    for port in ("COM9", "COM10"):
        dm.add_device(Device(port=port, name="M", firmware="marauder", connected=True))
        conns[port] = _FakeConn()
        dm._connections[port] = conns[port]
    dm.add_device(Device(port="COM11", name="M", firmware="marauder", connected=False))
    app, _sio = create_app(dm, FlashEngine(), EventBus(), TargetPool())
    c = app.test_client()
    with c.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = c.application.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
    return c, conns


def test_broadcast_requires_auth():
    c = _client(DeviceManager(), authed=False)
    assert c.post("/api/broadcast").status_code == 401


def test_broadcast_requires_csrf():
    assert _client(DeviceManager()).post("/api/broadcast").status_code == 403


def test_broadcast_rejects_empty_ports():
    c, _ = _broadcast_client()
    r = c.post("/api/broadcast", json={"command": "scanall", "ports": []},
               headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 400


def test_broadcast_recon_fans_out_to_all_connected():
    c, conns = _broadcast_client()
    r = c.post("/api/broadcast", json={"command": "scanall", "ports": ["COM9", "COM10"]},
               headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 200
    body = r.get_json()
    assert body["offensive"] is False and body["sent"] == 2 and body["failed"] == 0
    assert conns["COM9"].writes == ["scanall"] and conns["COM10"].writes == ["scanall"]


def test_broadcast_offensive_refused_without_consent():
    c, conns = _broadcast_client()
    r = c.post("/api/broadcast", json={"command": "attack -t deauth", "ports": ["COM9", "COM10"]},
               headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 403
    assert conns["COM9"].writes == [] and conns["COM10"].writes == []


def test_broadcast_offensive_allowed_with_consent():
    c, conns = _broadcast_client()
    r = c.post("/api/broadcast",
               json={"command": "attack -t deauth", "ports": ["COM9"], "consent": True},
               headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 200
    body = r.get_json()
    assert body["offensive"] is True and body["sent"] == 1
    assert conns["COM9"].writes == ["attack -t deauth"]


def test_broadcast_skips_disconnected_port_without_failing_batch():
    c, conns = _broadcast_client()
    r = c.post("/api/broadcast", json={"command": "scanall", "ports": ["COM9", "COM11"]},
               headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 200
    body = r.get_json()
    assert body["sent"] == 1 and body["failed"] == 1
    results = {x["port"]: x for x in body["results"]}
    assert results["COM9"]["status"] == "sent"
    assert "error" in results["COM11"]
    assert conns["COM9"].writes == ["scanall"]


def test_broadcast_metadata_danger_verb_is_gated_like_rules():
    # Firmware metadata can require confirmation even if the verb alone looks harmless.
    c, conns = _broadcast_client()
    r = c.post("/api/broadcast", json={"command": "startportal", "ports": ["COM9"]},
               headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 403
    assert conns["COM9"].writes == []


def _rules_client():
    from src.core.cross_comm import AutoRouter

    bus = EventBus()
    router = AutoRouter(bus, lambda port, command: None)
    app, _sio = create_app(DeviceManager(), FlashEngine(), bus, TargetPool(bus), auto_router=router)
    c = app.test_client()
    with c.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = c.application.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
    return c, router


_HDR = {"X-CSRF-Token": "tok"}


def test_rule_add_offensive_refused_without_consent():
    c, _ = _rules_client()
    r = c.post("/api/rules",
               json={"name": "d", "command_template": "attack -t deauth", "device_port": "COM4"},
               headers=_HDR)
    assert r.status_code == 403


def test_rule_add_offensive_lands_disabled_with_consent():
    # Adding a rule must never trigger a transmission, even with consent.
    c, router = _rules_client()
    r = c.post("/api/rules",
               json={"name": "d", "command_template": "attack -t deauth", "device_port": "COM4",
                     "consent": True},
               headers=_HDR)
    assert r.status_code == 201
    assert r.get_json()["enabled"] is False
    assert all(not rr.enabled for rr in router.list_rules() if rr.name == "d")


def test_rule_add_recon_enabled():
    c, _ = _rules_client()
    r = c.post("/api/rules",
               json={"name": "s", "command_template": "scanall", "device_port": "COM4"},
               headers=_HDR)
    assert r.status_code == 201
    assert r.get_json()["enabled"] is True


def test_rule_arm_offensive_needs_consent():
    c, _ = _rules_client()
    c.post("/api/rules",
           json={"name": "d", "command_template": "attack -t deauth", "device_port": "COM4",
                 "consent": True}, headers=_HDR)
    r = c.post("/api/rules/toggle", json={"name": "d", "enabled": True}, headers=_HDR)
    assert r.status_code == 403
    r2 = c.post("/api/rules/toggle",
                json={"name": "d", "enabled": True, "consent": True}, headers=_HDR)
    assert r2.status_code == 200


def test_rules_list_and_remove():
    c, _ = _rules_client()
    c.post("/api/rules",
           json={"name": "s", "command_template": "scanall", "device_port": "COM4"}, headers=_HDR)
    assert any(x["name"] == "s" for x in c.get("/api/rules").get_json())
    rm = c.post("/api/rules/remove", json={"name": "s"}, headers=_HDR)
    assert rm.get_json()["status"] == "removed"


def test_a_rule_added_twice_is_one_rule_through_a_toggle():
    c, _ = _rules_client()
    for command in ("scanall", "scanap"):
        assert c.post("/api/rules", json={"name": "r", "command_template": command,
                                          "device_port": "COM4"}, headers=_HDR).status_code == 201

    def listed():
        return [(rule["name"], rule["command_template"], rule["enabled"])
                for rule in c.get("/api/rules").get_json()]

    assert listed() == [("r", "scanap", True)]
    assert c.post("/api/rules/toggle", json={"name": "r", "enabled": False},
                  headers=_HDR).status_code == 200
    assert listed() == [("r", "scanap", False)]


def test_rules_require_csrf():
    c = _client(DeviceManager())
    assert c.post("/api/rules").status_code == 403


def test_rule_metadata_offensive_verbs_are_gated():
    # The rules check must consult metadata too, or a new rule could transmit without consent.
    for verb in ("subghz tx", "evilportal", "rfid emulate", "startportal"):
        c, _ = _rules_client()
        r = c.post("/api/rules",
                   json={"name": "x", "command_template": verb, "device_port": "COM4"},
                   headers=_HDR)
        assert r.status_code == 403, f"{verb!r} should be refused without consent"


def test_os_images_lists_catalog():
    c = _client(DeviceManager())
    r = c.get("/api/os/images")
    assert r.status_code == 200
    data = r.get_json()
    assert isinstance(data, list) and data
    assert all("id" in i and "name" in i for i in data)


def test_os_drives_removable_only_shape(monkeypatch):
    # Stub removable drive detection to avoid enumerating real hardware.
    from src.core.backends import sd_backend

    monkeypatch.setattr(sd_backend, "detect_sd_cards",
                        lambda _l: [{"device": "\\\\.\\PhysicalDrive9", "name": "USB", "size": 8e9,
                                     "bus": "USB", "removable": True}])
    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                           desktop_token="desktop-only-token", host_shell_loopback=True)
    c = app.test_client()
    assert c.get("/desktop-auth?token=desktop-only-token").status_code == 302
    page = c.get("/reform")
    assert page.status_code == 200
    csrf = re.search(r'window\.CSRF_TOKEN = "([^"]+)";', page.get_data(as_text=True)).group(1)
    response = c.get("/api/os/drives", headers={"X-CSRF-Token": csrf})
    assert response.status_code == 200
    data = response.get_json()
    assert data and data[0]["device"] == "\\\\.\\PhysicalDrive9"
    assert set(data[0]) == {"device", "name", "size", "bus"}


def test_os_read_endpoints_require_auth():
    c = _client(DeviceManager(), authed=False)
    assert c.get("/api/os/images").status_code == 401
    assert c.get("/api/os/drives").status_code == 401


def test_os_work_routes_are_local_authenticated_and_csrf_gated(monkeypatch):
    from src.core import os_catalog
    from src.core.backends import sd_backend

    def no_download(*_args, **_kwargs):
        raise ValueError("inert image")

    monkeypatch.setattr(os_catalog, "prepare_os_image", no_download)
    monkeypatch.setattr(sd_backend, "detect_sd_cards", lambda _line: [{
        "device": "fake-disk", "name": "External", "size": 4096, "bus": "USB",
        "removable": True, "identity": "unique-disk", "system": False, "boot": False,
        "fixed": True, "labels": ["DATA"], "labels_known": True}])
    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                           host_shell_loopback=True)
    c = app.test_client()
    assert c.get("/api/os/choices").status_code == 401
    with c.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
        sess["csrf"] = "test-csrf"
    choice, = c.get("/api/os/choices").get_json()
    assert choice["fixed"] is True and choice["labels"] == ["DATA"]
    assert "fixed" in c.get("/api/os/drives").get_json()[0]["name"].lower()
    body = {"image_id": "arch", "selection": choice["selection"]}
    assert c.post("/api/os/work", json=body).status_code == 403
    assert c.post("/api/os/work", json={"image_id": "arch", "device": "fake-disk"},
                  headers={"X-CSRF-Token": "test-csrf"}).status_code == 400
    assert c.post("/api/os/work", json={"image_id": "arch", "selection": []},
                  headers={"X-CSRF-Token": "test-csrf"}).status_code == 400

    lan, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                           host_shell_loopback=False)
    remote = lan.test_client()
    with remote.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = lan.extensions["cc_web_credentials"].generation
        sess["csrf"] = "test-csrf"
    assert remote.get("/api/os/choices").status_code == 403


def test_desktop_os_write_reaches_one_final_event_with_fake_disk(monkeypatch, data_root):
    import hashlib
    from io import BytesIO

    from src.core import os_catalog
    from src.core.backends import sd_backend

    payload = b"a small image"
    digest = hashlib.sha256(payload).hexdigest()
    disk = {"device": "fake-disk", "name": "External", "size": 4096, "bus": "USB",
            "removable": True, "identity": "unique-disk", "system": False, "boot": False,
            "fixed": True, "labels": ["DATA"], "labels_known": True}
    writes = []
    monkeypatch.setattr(sd_backend, "detect_sd_cards", lambda _line: [disk])
    monkeypatch.setattr(sd_backend, "write_image",
                        lambda image, device, *_a, **_k: writes.append((image, device)) or 0)
    monkeypatch.setattr(sd_backend, "verify_write", lambda *_a, **_k: True)
    monkeypatch.setattr(os_catalog, "resolve", lambda entry, _line, **_k:
                        os_catalog.Resolved(entry.id, "v1", "https://archlinux.org/arch.iso",
                                            "iso", "image_sig", sha256=digest, source="pinned"))

    def image_response(*_args, **_kwargs):
        response = os_catalog.requests.Response()
        response.status_code = 200
        response.headers["Content-Length"] = str(len(payload))
        response.raw = BytesIO(payload)
        return response

    monkeypatch.setattr(os_catalog.requests, "get", image_response)
    app, socketio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                               desktop_token="desktop-only-token", host_shell_loopback=True)
    c = app.test_client()
    assert c.get("/desktop-auth?token=desktop-only-token").status_code == 302
    with c.session_transaction() as sess:
        csrf = sess["csrf"]
    socket = socketio.test_client(app, flask_test_client=c, auth={"csrf": csrf})
    try:
        choice, = c.get("/api/os/choices").get_json()
        response = c.post("/api/os/work", json={"image_id": "arch",
                                                "selection": choice["selection"]},
                          headers={"X-CSRF-Token": csrf})
        assert response.status_code == 202
        work_id = response.get_json()["work_id"]
        work = app.extensions["cc_os_work"]
        work.wait(work_id)
        preview = c.get(
            "/api/os/work/status", query_string={"work_id": work_id}
        ).get_json()["preview"]
        assert c.post("/api/os/work/confirm", json={
            "work_id": work_id, "confirmation": None,
            "erase_question": preview["erase_question"]},
            headers={"X-CSRF-Token": csrf}).status_code == 400
        response = c.post("/api/os/work/confirm", json={
            "work_id": work_id, "confirmation": preview["confirmation"],
            "erase_question": preview["erase_question"]}, headers={"X-CSRF-Token": csrf})
        assert response.status_code == 202
        work.wait(work_id)
        assert c.get("/api/os/work/status", query_string={"work_id": work_id}).get_json()[
            "phase"] == "success"
        events = [item["args"][0] for item in socket.get_received()
                  if item["name"] == "os_work" and item["args"][0]["work_id"] == work_id]
        assert [event["phase"] for event in events] == [
            "resolve", "fetch", "check", "ready", "writing", "read-back", "success"]
        assert sum(event["terminal"] for event in events) == 1
        (_image, target), = writes
        assert (target.device, target.identity) == (disk["device"], disk["identity"])
    finally:
        socket.disconnect()


@contextmanager
def _visible_route(client, rule, path, method):
    if not rule.endpoint.startswith("workspace."):
        yield
        return

    # The disabled workspace must be hidden. Enable it to exercise the same guards as every
    # other route, then restore the default so legacy URLs still reach their own views.
    assert client.open(path, method=method).status_code == 404, path
    with patch.dict(client.application.config, WORKSPACE_ENABLED=True):
        yield


def test_every_mutating_route_is_csrf_gated():
    class RouteAudit:
        def __init__(self):
            self.events = []

        def record(self, action, details):
            self.events.append((action, details))

        def record_repeat(self, action, details, *, source):
            self.events.append((action, details))

    audit = RouteAudit()
    app, _sio = create_app(
        DeviceManager(), FlashEngine(), EventBus(), TargetPool(), audit=audit,
        host_shell_loopback=True, clock=itertools.count(0, 1000).__next__)
    c = app.test_client()
    with c.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = c.application.extensions["cc_web_credentials"].generation
    checked = 0
    for rule in app.url_map.iter_rules():
        methods = rule.methods - {"GET", "HEAD", "OPTIONS"}
        path = re.sub(r"<int:[^>]+>", "1", rule.rule)
        path = re.sub(r"<[^>]+>", "x", path)
        for method in sorted(methods):
            with _visible_route(c, rule, path, method):
                audit.events.clear()
                resp = c.open(path, method=method)
            token_refused = any(
                action == "web_csrf_fail" and details.get("path") == path
                for action, details in audit.events)
            assert resp.status_code == 403 and token_refused, (
                f"Add @requires_csrf to {method} {rule.rule}: answered {resp.status} "
                f"without web_csrf_fail for {path}")
            checked += 1
    assert checked >= 90, f"Token sweep reached only {checked} mutating methods"


def _without_route_token(make, path, method):
    def app_without_token(*args, **kwargs):
        app, socketio = make(*args, **kwargs)
        rule = next(rule for rule in app.url_map.iter_rules()
                    if rule.rule == path and method in rule.methods)
        layer = app.view_functions[rule.endpoint]
        while getattr(layer, "__wrapped__", None) is not None:
            under = layer.__wrapped__
            if "requires_csrf" in under.__code__.co_qualname:
                for cell in layer.__closure__ or ():
                    if cell.cell_contents is under:
                        cell.cell_contents = under.__wrapped__
                        return app, socketio
            layer = under
        raise AssertionError(f"{method} {path} has no token layer to remove")

    return app_without_token


@pytest.mark.parametrize("path,method", [
    ("/api/command", "POST"),
    ("/api/backups/<name>", "DELETE"),
    ("/api/activity-log/clear", "POST"),
])
def test_token_sweep_sees_a_route_without_its_token(monkeypatch, path, method):
    monkeypatch.setitem(globals(), "create_app", _without_route_token(create_app, path, method))
    with pytest.raises(AssertionError, match=(
        f"Add @requires_csrf to {method} {re.escape(path)}: "
        r"answered \d{3} [A-Z ]+ without web_csrf_fail")):
        test_every_mutating_route_is_csrf_gated()


PUBLIC_ROUTES = {
    "/desktop-auth": "one-time desktop sign-in",
    "/manifest.webmanifest": "installable app manifest",
    "/sw.js": "installable app service worker",
    "/static/<path:filename>": "page assets needed before sign-in",
}


def test_every_private_route_requires_sign_in():
    app, _sio = create_app(
        DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
        host_shell_loopback=True, clock=itertools.count(0, 1000).__next__)
    routes = {rule.rule for rule in app.url_map.iter_rules()}
    for path, reason in PUBLIC_ROUTES.items():
        assert path in routes, f"Remove stale public exception {path} ({reason})"
    c = app.test_client()
    checked = 0
    for rule in app.url_map.iter_rules():
        if rule.rule in PUBLIC_ROUTES:
            continue
        path = re.sub(r"<int:[^>]+>", "1", rule.rule)
        path = re.sub(r"<[^>]+>", "x", path)
        for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
            with _visible_route(c, rule, path, method):
                response = c.open(path, method=method)
            assert response.status_code == 401, (
                f"Add @requires_auth to {method} {rule.rule}: answered "
                f"{response.status} with no session")
            checked += 1
    assert checked > 150, f"Sign-in sweep reached only {checked} methods"


@pytest.mark.parametrize("path", [
    "/api/gate/drives", "/terminal/<port>", "/api/host-shell", "/api/rayhunter/export",
])
def test_sign_in_sweep_sees_a_route_without_its_guard(monkeypatch, path):
    from src.security import physical_key

    monkeypatch.setattr(physical_key, "key_drives", lambda: [])
    made = create_app

    def without_sign_in(*args, **kwargs):
        app, socketio = made(*args, **kwargs)
        rule = next(rule for rule in app.url_map.iter_rules() if rule.rule == path)
        view = app.view_functions[rule.endpoint]
        assert "requires_auth" in view.__code__.co_qualname
        app.view_functions[rule.endpoint] = view.__wrapped__
        return app, socketio

    monkeypatch.setitem(globals(), "create_app", without_sign_in)
    with pytest.raises(AssertionError, match=(
        f"Add @requires_auth to GET {re.escape(path)}: "
        r"answered \d{3} [A-Z ]+ with no session")):
        test_every_private_route_requires_sign_in()


def test_os_write_routes_refuse_requests_through_a_local_proxy(monkeypatch):
    from src.core.backends import sd_backend

    monkeypatch.setattr(sd_backend, "detect_sd_cards",
                        lambda _line: pytest.fail("a proxied request scanned drives"))
    app, _socketio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                                host_shell_loopback=True, trusted_proxies=["127.0.0.1"])
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
        sess["csrf"] = "token"
    headers = {"X-Forwarded-For": "203.0.113.9", "X-CSRF-Token": "token"}
    for method, path in (("get", "/api/os/choices"),
                         ("get", "/api/os/work/status?work_id=missing"),
                         ("post", "/api/os/work"),
                         ("post", "/api/os/work/confirm")):
        response = getattr(client, method)(path, headers=headers)
        assert response.status_code == 403, path


def test_tails_reports_a_persistent_device():
    # Inject a tracker with a device seen across the last few windows (relative to real now, so the
    # endpoint's time.time() query lands in the same span) → it flags as a persistent tail.
    import time as _t

    from src.core.tail_detect import PersistenceTracker

    tracker = PersistenceTracker(window_seconds=300, num_windows=4)
    now = _t.time()
    for i in range(4):
        tracker.observe("ble:e2:14:9c", now - i * 300 - 1, label="AirTag")
    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                           tail_tracker=tracker)
    c = app.test_client()
    with c.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = c.application.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
    data = c.get("/api/tails").get_json()
    assert any(h["device"] == "ble:e2:14:9c" and h["persistence"] >= 0.5 for h in data)


def test_tails_empty_by_default_and_requires_auth():
    c = _client(DeviceManager())
    assert c.get("/api/tails").get_json() == []
    c2 = _client(DeviceManager(), authed=False)
    assert c2.get("/api/tails").status_code == 401


def _client_with_desktop_token(token):
    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                           desktop_token=token)
    return app.test_client()


def test_desktop_auth_bootstraps_a_clean_session():
    # Redirect to a clean URL so credentials stay out of subsequent requests.
    c = _client_with_desktop_token("secret-token-xyz")
    r = c.get("/desktop-auth?token=secret-token-xyz")
    assert r.status_code == 302
    assert r.headers["Location"].endswith("/reform")
    assert c.get("/reform").status_code == 200


def test_desktop_auth_is_single_use():
    c = _client_with_desktop_token("one-shot")
    assert c.get("/desktop-auth?token=one-shot").status_code == 302
    # Consume the token on first use to prevent replay.
    fresh = c.application.test_client()
    assert fresh.get("/desktop-auth?token=one-shot").status_code == 404


def test_desktop_auth_rejects_bad_token():
    c = _client_with_desktop_token("right")
    assert c.get("/desktop-auth?token=wrong").status_code == 403


def test_desktop_auth_inert_without_token():
    # The LAN server has no desktop token and must never accept a desktop sign-in.
    c = _client(DeviceManager(), authed=False)
    assert c.get("/desktop-auth?token=anything").status_code == 404


def test_desktop_shell_module_importable():
    # Importing the shell must work without the optional webview dependency.
    from src.ui.web import desktop

    assert callable(desktop.launch_desktop)


def test_reform_flasher_grouped_search_and_categories():
    body = _client(DeviceManager()).get("/reform").get_data(as_text=True)
    assert 'id="fw-search"' in body
    assert 'id="fw-cat"' in body
    assert "data-cat=" in body and "data-name=" in body
    assert "Wi-Fi / BLE multitools" in body
    assert "fw-flash" in body and "fw-variant" in body


def test_api_gps_requires_auth():
    assert _client(DeviceManager(), authed=False).get("/api/gps").status_code == 401


def test_api_gps_reports_no_fix_by_default():
    data = _client(DeviceManager()).get("/api/gps").get_json()
    assert data == {"has_fix": False}
