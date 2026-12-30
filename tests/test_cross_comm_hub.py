"""Exercise the shared hub without Qt. Discoveries and routed sends must use the same bus
and device manager.
"""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from src.core.broadcast import BroadcastVerb
from src.core.cross_comm import EventBus, RouteUncertain, RoutingRule, TargetPool
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
from src.core.observe.feed import AtClose
from src.core.observe.store import Kind
from src.core.stop_order import StopOrder
from src.models.device import Device
from src.models.target import Target, TargetType
from tests.ports import identified


class _FakeConn:
    """Minimal stand-in for a live SerialConnection: records writes + the terminator set on it."""

    #: Its DTR line, low as a port opens unless a person said the board is a Flipper.
    dtr = False

    @property
    def dtr_taken(self):
        """The line as the port took it: a stand-in takes every line it is asked for."""
        return self.dtr

    #: The line as the last write went, as the real connection reads it.
    dtr_at_write = False

    def __init__(self, connected: bool = True) -> None:
        self.is_connected = connected
        self.line_ending = "\n"
        self.written: list[str] = []

    def write(self, command: str) -> None:
        self.dtr_at_write = self.dtr_taken
        self.written.append(command)


def _dm_with_conn(port: str, firmware: str, connected: bool = True) -> tuple[DeviceManager, _FakeConn]:
    dm = DeviceManager()
    dm.add_device(Device(port=port, firmware=firmware))
    conn = _FakeConn(connected=connected)
    dm._connections[port] = conn
    identified(dm, port)  # a routed send is the app's own, and goes only to an identified board
    return dm, conn


def test_hub_assembles_all_parts():
    hub = CrossCommHub(DeviceManager())
    assert isinstance(hub.bus, EventBus)
    assert isinstance(hub.pool, TargetPool)
    assert hub.ingestor is not None
    assert hub.router is not None
    assert hub.broadcast is not None
    assert hub.action_resolver is not None


def test_hub_reuses_supplied_bus_and_pool():
    bus = EventBus()
    pool = TargetPool(bus)
    hub = CrossCommHub(DeviceManager(), bus=bus, pool=pool)
    assert hub.bus is bus
    assert hub.pool is pool


def test_pool_publishes_on_the_hub_bus():
    # The pool must share the hub's bus, or the router (subscribed to that bus) never sees discoveries.
    hub = CrossCommHub(DeviceManager())
    assert hub.pool.bus is hub.bus


def test_send_to_port_writes_with_firmware_terminator():
    dm, conn = _dm_with_conn("COM_T", "flipper")
    hub = CrossCommHub(dm)
    hub.send_to_port("COM_T", "scanap")
    assert conn.written == ["scanap"]
    assert conn.line_ending == "\r"  # Flipper CLI submits on CR, not LF


def test_send_to_port_no_connection_is_safe():
    hub = CrossCommHub(DeviceManager())
    hub.send_to_port("COM_NOPE", "reboot")


def test_send_to_port_skips_a_dead_connection():
    dm, conn = _dm_with_conn("COM_D", "marauder", connected=False)
    hub = CrossCommHub(dm)
    hub.send_to_port("COM_D", "stop")
    assert conn.written == []


def test_a_write_that_raised_after_handover_has_an_uncertain_result():
    handed = []

    def send_text(port, command, **_kwargs):
        handed.append((port, command))
        raise OSError("the write raised after bytes were handed out")

    hub = SimpleNamespace(dm=SimpleNamespace(send_text=send_text, stop_order=StopOrder()))
    outcome = CrossCommHub._route(hub, "BOARD", "channel 6")

    assert handed == [("BOARD", "channel 6")]
    assert isinstance(outcome, RouteUncertain)
    assert outcome.reason == "the write to BOARD raised and may have reached the board"


def test_router_dispatches_through_the_hub_send_sink():
    dm, conn = _dm_with_conn("COM_B", "marauder")
    hub = CrossCommHub(dm)
    hub.router.add_rule(RoutingRule(
        name="ap-to-B",
        target_type=TargetType.AP,
        ssid_pattern="lab",
        min_rssi=-90,
        command_template="channel {channel}",
        device_port="COM_B",
        cooldown=0.0,
        enabled=True,
    ))
    # Give the fixture a known signal above the configured threshold so proximity filtering
    # cannot mask a routing failure.
    hub.pool.add(Target(target_type=TargetType.AP, mac="AA:BB:CC:DD:EE:FF", ssid="lab-ap", channel=6, rssi=-50))
    assert conn.written == ["channel 6"]


@pytest.mark.parametrize("defer", [False, True])
def test_the_hub_hands_the_broadcast_its_question_about_a_flash(defer):
    dm, conn = _dm_with_conn("COM7", "marauder")
    dm.get_device("COM7").connected = True
    asked: list[str] = []

    def busy(port: str) -> bool:
        asked.append(port)
        return True

    hub = CrossCommHub(dm, defer=defer, busy=busy)
    if defer:
        hub.initialize()
    try:
        plan = hub.broadcast.plan(BroadcastVerb.FIND_APS)
    finally:
        hub.close()

    assert plan.concrete == []
    assert plan.skipped == [("COM7", "marauder", "busy with a flash")]
    assert asked == ["COM7"] and conn.written == []


def test_a_hub_told_nothing_of_a_flash_plans_the_board():
    dm, _conn = _dm_with_conn("COM7", "marauder")
    dm.get_device("COM7").connected = True
    hub = CrossCommHub(dm)
    try:
        plan = hub.broadcast.plan(BroadcastVerb.FIND_APS)
    finally:
        hub.close()

    assert [(c.port, c.command) for c in plan.concrete] == [("COM7", "scanall")]


class _SpeakingConn(_FakeConn):
    """A connection that hands a line to whoever reads its port. It opens no port."""

    def __init__(self, port: str) -> None:
        super().__init__()
        self.port = port
        self.callbacks = []

    def on_line(self, callback) -> None:
        self.callbacks.append(callback)

    def remove_line_callback(self, callback) -> None:
        self.callbacks.remove(callback)

    def feed(self, line: str) -> None:
        for callback in tuple(self.callbacks):
            callback(line)


def _speaking(hub: CrossCommHub, port: str, firmware: str) -> _SpeakingConn:
    hub.dm.add_device(Device(port=port, firmware=firmware))
    conn = _SpeakingConn(port)
    hub.dm._connections[port] = conn
    hub._attach_ingestor(port, conn)
    return conn


def test_a_line_a_board_prints_is_a_row_of_the_live_store_until_the_hub_closes():
    before = set(threading.enumerate())
    hub = CrossCommHub(DeviceManager())
    try:
        worker, = (each for each in set(threading.enumerate()) - before
                   if each.name == "feed live store")
        state, = (each for each in hub.feed.handlers() if each.name == "live store")
        assert (state.queue, state.at_close, state.raw) == (4096, AtClose.DROP, False)

        board, guard = _speaking(hub, "PORT_A", "marauder"), _speaking(hub, "PORT_B", "halehound")
        board.feed("AP: MyLab BSSID: DE:AD:BE:EF:00:11 Ch: 6 RSSI: -42")
        board.feed("BLE: 02:00:00:00:00:01 Name: Watch RSSI: -60")
        board.feed("Client: 11:22:33:44:55:66 AP: AA:BB:CC:DD:EE:FF")
        # This parser reads a later line that names a device as a name heard on the air.
        board.feed("-61 Device: Tag")
        guard.feed("[GUARDIAN] ROGUE AP: EvilTwin | BSSID: 11:22:33:44:55:66 | CH: 6 | RSSI: -30")
        assert hub.feed.idle(10)

        ap = hub.store.row(Kind.AP, "DE:AD:BE:EF:00:11")
        assert (ap.name, ap.channel, ap.rssi, ap.rogue) == ("MyLab", 6, -42, False)
        assert [(each.port, each.firmware) for each in ap.seen_by] == [("PORT_A", "marauder")]
        rogue = hub.store.row(Kind.AP, "11:22:33:44:55:66")
        assert (rogue.name, rogue.rssi, rogue.rogue) == ("EvilTwin", -30, True)
        assert [each.port for each in rogue.seen_by] == ["PORT_B"]
        client, = hub.store.table(Kind.CLIENT).rows
        assert (client.address, client.ap) == ("11:22:33:44:55:66", "AA:BB:CC:DD:EE:FF")
        ble, = hub.store.table(Kind.BLE).rows
        assert (ble.address, ble.name, ble.rssi) == ("02:00:00:00:00:01", "Watch", -60)
        report, = hub.store.table(Kind.BLE_REPORT).rows
        assert (report.label, report.rssi, report.port) == ("Tag", -61, "PORT_A")
    finally:
        hub.close()
    worker.join(10)
    assert not worker.is_alive()
