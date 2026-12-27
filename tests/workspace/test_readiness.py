import json
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from src.core.field.sdr import Receiver
from src.core.hostradio import service, wifi_inventory
from src.core.sdr import discovery
from src.core.serial_handler import SerialConnection
from src.models.device import Device
from src.ui.web import sdr_api
from src.ui.web.workspace.handlers import readiness
from src.ui.web.workspace.handlers.parity_hardware_changes import _FAILURES
from src.ui.web.workspace.kit.providers import board_id
from tests.workspace.bench import signed_in, workspace_app
from tests.workspace.test_dispatch import HOME, INVOKE, bootstrap

NOON = 43200
REPORT = "inventory.readiness"
WINDOWS = "Intel(R) Wi-Fi 6 AX200 160MHz"


@contextmanager
def passive():
    with ExitStack() as stack:
        guards = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            "socket.socket.connect", "subprocess.Popen", "serial.Serial.open",
            "serial.tools.list_ports.comports", "src.core.device_manager.DeviceManager.identify",
            "src.core.device_manager.DeviceManager.open_connection",
            "src.core.serial_handler.SerialConnection.write",
            "src.config.settings.save_settings", "src.config.settings.patch_settings",
            "src.core.sdr.discovery.list_receivers", "src.core.sdr.discovery.check",
            "src.core.hostradio.wifi_inventory.wifi_adapters",
        )]
        yield guards
        for guard in guards:
            guard.assert_not_called()


@pytest.fixture
def desk(monkeypatch):
    with workspace_app() as app, passive():
        bench = signed_in(app, "inventory")
        bench.field = app.extensions["cc_field"]
        bench.manager = bench.field.device_manager
        bench.ops = app.extensions["cc_receiver_checks"].__self__
        bench.now = NOON
        monkeypatch.setattr(readiness, "time", lambda: bench.now)
        yield bench


def visit(desk, query):
    desk.boot = bootstrap(desk.client, HOME + query)[1]
    desk.document = desk.boot["documentId"]


def read(desk, **kwargs):
    outcome = desk.send(REPORT, **kwargs)
    assert outcome.state == "done" and outcome.again is None, outcome
    return outcome.result


def adapters(desk, *rows, at=NOON):
    host = service.HostRadioService(SimpleNamespace())
    with patch.object(service, "time", return_value=at):
        with host._lock:
            host._remember_adapters(rows)
    desk.field._services["hostradio"] = host
    return host


def receivers(ops, rows, at=NOON):
    devices = [Receiver(key, key.split(":")[0], 0, serial, "private-product", "", "private-label",
                        None, None, None, None) for key, serial in rows]
    with (patch.object(sdr_api, "time", return_value=at),
          patch.object(ops, "owner", return_value=SimpleNamespace(owner_of=lambda _: None)),
          patch.object(discovery, "list_receivers", return_value=devices),
          patch.object(sdr_api.calibration, "applied_ppm", return_value=None)):
        ops.inventory()


def check(at=NOON, ok=True, detail="private-output", loss=None):
    return dict(at=at, ok=ok, detail=detail, sample_loss=loss)


def populate(desk):
    adapters(desk, dict(interface="private-interface", driver="iwlwifi"))
    receivers(desk.ops, [("rtlsdr:private-radio", "private-serial")])
    desk.ops.checks["rtlsdr:private-radio"] = check()


def test_report(desk):
    for locked in (False, True):
        with patch("src.ui.web.gate_api.state", return_value=dict(locked=locked, state="unconfigured", vault="ok")):
            for path in ("", "?pane=health"):
                visit(desk, path)
                assert desk.boot["role"] == ("viewer" if locked else "operator")
                result = read(desk)
                assert [row["state"] for row in result["sources"]] == ["Reported", "Not checked", "Not checked"]
                assert len(result["checks"]["rows"]) == 2
    assert desk.client.application.test_client().post(INVOKE, json={}).status_code == 401
    desk.csrf = "wrong"
    assert desk.send(REPORT).status == 403


def test_scope(desk):
    populate(desk)
    assert len(read(desk)["sources"]) == 3
    desk.manager._devices.pop("USB-B")
    assert len(read(desk)["sources"]) == 3
    desk.manager.add_device(Device("USB-B"))
    visit(desk, "?pane=health&device=" + board_id("USB-A", desk.manager.generation("USB-A")))
    result = read(desk)
    assert [row["source"] for row in result["sources"]] == ["Boards"]
    assert "One board selected." in result["summary"]
    assert "USB-B" not in json.dumps(result)
    assert desk.send(REPORT, device=board_id("USB-B", 1)).state == "refused"


def test_changed_generation(desk):
    with patch.object(desk.manager, "generation", side_effect=lambda port: int(port == "USB-B") + 100):
        result = read(desk)
    assert result["sources"][0]["state"] == "Partial"
    assert "2" in result["sources"][0]["note"]
    assert result["checks"]["rows"] == []


def test_board_facts(desk):
    class Unsupported(Device):
        driver_type = "unsupported"

    manager = desk.manager
    manager.get_device("USB-A").health = "alive"
    manager.get_device("USB-A").firmware = "generic"
    for device in (Device("silent", connected=True, health="no-reply"),
                   Device("stream", firmware="meshtastic", connected=True, health="no-cli"),
                   Device("relay", firmware="node", connected=True, health="alive"),
                   Device("gate", connected=True), Device("odd", connected=True, health="private-health"),
                   Unsupported("unsupported", connected=True)):
        manager.add_device(device)
    serial = Mock(spec=SerialConnection, is_connected=True)
    with (patch.object(manager, "gate", side_effect=lambda port: object() if port == "gate" else None),
          patch.object(manager, "get_connection", side_effect={"USB-A": serial, "relay": object()}.get),
          patch.object(manager.port_arbiter, "is_reserved", side_effect=lambda port: port == "silent")):
        result = read(desk)
    rows = {row["equipment"].split(" · ")[0]: row for row in result["checks"]["rows"]}
    assert rows["USB-A"]["appDriver"] == "text-cli, assumed"
    assert rows["USB-A"]["equipment"].endswith("Firmware unknown")
    assert rows["USB-A"]["hostDriver"] == "Port open, driver unnamed"
    assert rows["USB-A"]["check"].startswith("Cached reply, time unknown.")
    assert rows["USB-A"]["state"] == rows["stream"]["state"] == "Reported"
    assert rows["stream"]["lookIn"] is None
    assert rows["relay"]["hostDriver"] == "Not applicable"
    assert rows["silent"]["link"] == "Connected, reserved"
    assert rows["silent"]["state"] == rows["unsupported"]["state"] == "Attention"
    assert rows["gate"]["link"] == "At its gate"
    assert rows["USB-B"]["state"] == rows["gate"]["state"] == "Incomplete"
    assert rows["USB-B"]["hostDriver"] == "No driver evidence"
    assert rows["odd"]["state"] == "Unknown"
    assert all(row["age"] is None and row["observed"] is None for row in rows.values())
    with patch.object(manager.port_arbiter, "is_reserved", side_effect=OSError):
        row = readiness._board(manager, dict(port="USB-A", link="Connected", id="id"),
                               manager.get_device("USB-A"))
        assert row.link == "Connected, reservation unknown"


def test_isolated_sources(desk, caplog):
    adapters(desk)
    receivers(desk.ops, [])
    assert [r["state"] for r in read(desk)["sources"]][1:] == ["Empty at last check"] * 2
    populate(desk)
    for index, name in enumerate(("_boards", "_adapters", "_receivers")):
        with patch.object(readiness, name, side_effect=RuntimeError("private-error")):
            result = read(desk)
        assert result["sources"][index]["state"] == "Unavailable"
        assert len(result["checks"]["rows"]) == (2 if index == 0 else 3)
        assert "private" not in json.dumps(result)
    assert "private-error" not in caplog.text
    desk.field._failed["hostradio"] = RuntimeError()
    assert read(desk)["sources"][1]["state"] == "Unavailable"


def test_adapter_cache():
    host = service.HostRadioService(SimpleNamespace())
    assert host.cached_adapters() == (None, [])
    adapter = dict(interface="wifi7", driver="iwlwifi")
    with (patch.object(service, "time", side_effect=[NOON, NOON + 1]),
          patch.object(wifi_inventory, "wifi_adapters", side_effect=[[], [adapter]])):
        host.adapters(refresh=True)
        assert host.cached_adapters() == (NOON, [])
        assert not host.sweep_now("missing")["ok"]
    host._deep_records["wifi7"] = SimpleNamespace(identity=service._identity(adapter), restored=False)
    stamp, rows = host.cached_adapters()
    assert stamp == NOON + 1 and rows == host.adapters()
    assert rows[0]["reason"] == "Adapter restoration unconfirmed"
    rows[0]["driver"] = "changed"
    assert host.cached_adapters()[1][0]["driver"] == "iwlwifi"


def test_driver_names_and_redaction(desk):
    adapters(desk, dict(interface="private-d", driver="192.0.2.7", reason="private-reason"),
             dict(interface="private-a", driver=WINDOWS), dict(interface="private-b", driver="iwlwifi"),
             dict(interface="private-c", driver="saved/private-file"))
    result = read(desk)
    assert "private" not in json.dumps(result) and "192.0.2" not in json.dumps(result)
    rows = {row["equipment"]: row for row in result["checks"]["rows"]}
    assert rows["Wi-Fi adapter 1"]["hostDriver"] == WINDOWS
    assert rows["Wi-Fi adapter 2"]["hostDriver"] == "iwlwifi"
    assert rows["Wi-Fi adapter 3"]["state"] == "Incomplete"
    assert rows["Wi-Fi adapter 4"]["state"] == "Attention"


def test_receiver_checks(desk):
    ops = desk.ops
    listed = []
    for detail, state in _FAILURES.items():
        key = "rtlsdr:private-" + state
        if key not in ops.checks:
            listed.append((key, "private-serial"))
            ops.checks[key] = check(ok=False, detail=detail)
    for key in ("rtlsdr:private-failed", "rtlsdr:private-good", "hackrf:private-good",
                "rtlsdr:private-duplicate", "rtlsdr:private-duplicate", "rtlsdr:index2",
                "rtlsdr:private-session", "rtlsdr:private-undated"):
        listed.append((key, "private-serial"))
        if not key.endswith("session"):
            ops.checks[key] = check(ok=not key.endswith("failed"), loss=12 if key.endswith("failed") else 0)
    del ops.checks["rtlsdr:private-undated"]["at"]
    ops.checks["rtlsdr:private-orphan"] = check()
    receivers(ops, listed)
    stamp, copied = ops.cached_checks()
    assert stamp == NOON and len(copied) == len(listed)
    copied[0][2]["ok"] = True
    result = read(desk)
    assert "private" not in json.dumps(result)
    rows = [row for row in result["checks"]["rows"] if row["id"].startswith("receiver-")]
    assert len(rows) == len(listed) - 1
    assert sum(row["equipment"] == "Ambiguous receiver" for row in rows) == 1
    assert sum(row["check"] == "Identity unverified." for row in rows) == 2
    assert sum(row["check"] == "No device check in this cache." for row in rows) == 1
    assert sum(row["state"] == "Unknown" for row in rows) == 1
    assert sum(row["state"] == "Attention" for row in rows) == 7
    assert sum(row["state"] == "Reported" for row in rows) == 2
    words = {row["check"]: row for row in rows}
    assert words["The driver did not recognize the receiver."]["hostDriver"] == "Mismatch reported"
    assert words["The receiver did not open."]["hostDriver"] == "No driver evidence"
    assert words["The check failed. Lost at least 12 bytes."]["state"] == "Attention"
    assert words["Responded. Sampling was not tested."]["hostDriver"] == "Test passed, driver unnamed"
    with patch.object(readiness, "_receiver", return_value="collision"):
        rows = read(desk)["checks"]["rows"]
        assert len(rows) == 3 and rows[-1]["equipment"] == "Ambiguous receiver"


def test_report_age(desk):
    populate(desk)
    for elapsed in (300, 599.9, 600):
        desk.now = NOON + elapsed
        reply = desk.send(REPORT)
        assert reply.again is None
        assert reply.expires == pytest.approx(0.1 if elapsed == 599.9 else 60)
        result = reply.result
        if elapsed == 300:
            assert result["asOf"] == "1970-01-01T12:05:00Z"
        for row in result["checks"]["rows"][2:] + result["sources"][1:]:
            assert row["observed"] == "1970-01-01T12:00:00Z" and row["age"] == int(elapsed)
            assert row["state"] == ("Old" if elapsed == 600 else "Reported")
    for stamp in (None, 0, -1, float("inf"), float("nan"), NOON + 601):
        desk.ops.checks["rtlsdr:private-radio"] = check(at=stamp)
        assert read(desk)["checks"]["rows"][-1]["state"] == "Unknown"
    desk.ops.checks["rtlsdr:private-radio"] = check(at=desk.now, ok=False)
    latest = read(desk)["checks"]["rows"][-1]
    assert latest["state"] == "Old" and latest["check"] == "The check failed."


def test_totals_before_filter(desk):
    adapters(desk, *(dict(interface=f"private-{i}", driver="iwlwifi") for i in range(499)))
    result = read(desk)
    rows = result["checks"]["rows"]
    assert len(rows) == 500 and result["checks"]["all"] == 501
    assert all(row["id"].startswith("board-") for row in rows[:2])
    assert rows[2:] == sorted(rows[2:], key=lambda row: row["id"])
    filtered = read(desk, sift=dict(sort="equipment", down=True, find="adapter 499"))
    assert filtered["checks"]["total"] == 1
    assert filtered["summary"] == result["summary"] == "Incomplete 2 · Reported 499"
