import json
import time
from contextlib import contextmanager
from unittest.mock import Mock, patch

import pytest

from src.core.cross_comm_hub import CrossCommHub
from src.core.geo import gpsd, position
from src.core.port_arbitration import PortArbiter
from src.models.device import Device
from src.ui.web.workspace.kit.providers import board_id
from tests.test_gps_sure_by_what_the_board_showed import _Board
from tests.test_position import GGA, sentence
from tests.workspace.bench import signed_in, workspace_app
from tests.workspace.test_readiness import passive, visit

READ = "inventory.position"


@contextmanager
def station():
    with workspace_app() as app, passive() as guards, patch.object(
            gpsd.socket, "create_connection", side_effect=ConnectionRefusedError):
        desk = signed_in(app, "inventory")
        desk.guards = guards
        desk.field = app.extensions["cc_field"]
        desk.manager = desk.field.device_manager
        desk.manager.port_arbiter = PortArbiter()
        desk.field._services["position"] = desk.service = position.build(desk.field)
        desk.service._load_settings = Mock(return_value={})
        desk.tracker = desk.field.gps_tracker
        hub = app.config["cc_hub"] = CrossCommHub(desk.manager)
        try:
            yield desk
        finally:
            desk.service.close()
            hub.close()
            desk.manager.scan_ports.assert_not_called()


@pytest.fixture
def desk():
    with station() as bench:
        yield bench


def test_passive_read(desk):
    assert READ in {item["id"] for item in desk.snapshot()["commands"]}
    reply = desk.send(READ)
    assert reply.state == "done" and reply.again == 2, reply
    assert reply.result["choice"] == "Not started"
    desk.service._load_settings.assert_not_called()
    assert not desk.tracker._listeners


def test_reserved_after_receipt(desk):
    attach(desk, "COM7", firmware="lxveos")
    fix = desk.service.current()
    assert fix.source == "nmea:COM7"
    lease = desk.manager.port_arbiter.reserve("com07")
    try:
        assert desk.service.current() is None
        assert desk.service.nearest(fix.time_utc) is None
    finally:
        lease.close()


def attach(desk, port, description="", serial="private-usb", firmware="", *, feed=True):
    device = Device(port, connected=True, firmware=firmware, description=description,
                    vid="10C4", pid="ea60", serial_number=serial)
    desk.manager.add_device(device)
    board = desk.manager._connections[port] = _Board(port)
    desk.manager._fire_conn_opened(port, board)
    token = desk.tracker.links()[port]
    board.on_line(lambda line: desk.tracker.update(line, port, token=token))
    if feed:
        board.say(sentence(GGA))
    return board


def read(desk):
    reply = desk.send(READ)
    assert reply.state == "done", reply
    assert reply.again == 2
    return reply.result


def rows(desk):
    return {r["receiver"]: r for r in read(desk)["sources"]["rows"]}


def test_inventory_and_air_rule(desk):
    attach(desk, "USB-C", "private-description GPS")
    attach(desk, "USB-D", "CP210x", "other-id")
    attach(desk, "USB-E", "CP2104", "", feed=False)
    attach(desk, "USB-F", "notgps", feed=False)
    assert desk.service.current() is None
    attach(desk, "USB-G", firmware="lxveos")
    assert desk.service.current().source == "nmea:USB-G"
    result = read(desk)
    assert result["inUse"] == "USB-G"
    assert "Other ports without GPS evidence: 3" in result["why"]
    assert not any(word in json.dumps(result) for word in (
        "private-", "other-id", "48.117", "127.0.0.1", "GNGGA", "10C4", "ea60"))
    table = rows(desk)
    assert table["USB-C"]["kind"] == "Dedicated candidate"
    assert table["USB-D"]["kind"] == "Board stream"
    assert table["USB-E"]["kind"] == "Possible handheld"
    assert "USB-F" not in table
    for port in ("USB-C", "USB-D"):
        assert table[port]["fix"].startswith("Not trusted")
    for port in ("USB-C", "USB-D", "USB-E", "USB-G"):
        assert table[port]["id"] == board_id(port, desk.manager.generation(port))
    assert table["USB-G"]["fix"] == "Usable fix"
    assert table["USB-G"]["received"].endswith("Z")
    assert table["USB-G"]["fixTime"] is None


def test_ambiguous_alias_and_reservation_failure(desk):
    for port in ("COM9", "com09", "invalid\n", "a" * 60):
        attach(desk, port, "GNSS", firmware="lxveos")
    assert desk.service.current() is None
    assert [r.availability for r in desk.service.inspect().sources if r.port] == [
        "Ambiguous"] * 4
    attach(desk, "USB-C", firmware="lxveos")
    assert desk.service.current().source == "nmea:USB-C"
    for arbiter in (None, Mock(is_reserved=Mock(side_effect=RuntimeError))):
        desk.manager.port_arbiter = arbiter
        assert desk.service.current() is None
        assert next(r.availability for r in desk.service.inspect().sources
                    if r.label == "USB-C") == "Reservation unknown"


def test_read_scope_and_missing_service(desk):
    visit(desk, "?pane=health&device=" + board_id("USB-A", desk.manager.generation("USB-A")))
    with patch.object(desk.field, "loaded_service", side_effect=AssertionError):
        assert desk.send(READ).code == "denied"
    visit(desk, "?pane=health")
    desk.field._services.pop("position")
    assert desk.send(READ).code == "unavailable"
    desk.field._failed["position"] = "unavailable"
    assert desk.send(READ).code == "unavailable"


def test_preference_recovery_and_history(desk, monkeypatch):
    now = time.time()
    monkeypatch.setattr("time.time", lambda: now)
    desk.tracker._clock = lambda: now
    board = attach(desk, "USB-C", firmware="lxveos")
    first = desk.service.current()
    assert first.source == "nmea:USB-C"
    now += 1
    attach(desk, "USB-D", "NMEA", firmware="lxveos")
    assert desk.service.current().source == "nmea:USB-D"
    assert desk.service.nearest(first.time_utc) is None
    assert desk.service.inspect().previous == board_id("USB-C", desk.manager.generation("USB-C"))
    lease = desk.manager.port_arbiter.reserve("USB-D")
    try:
        board.say(sentence(GGA))
        assert desk.service.current().source == "nmea:USB-C"
        assert "Reserved" in read(desk)["why"]
    finally:
        lease.close()
    assert desk.service.current().source == "nmea:USB-D"
