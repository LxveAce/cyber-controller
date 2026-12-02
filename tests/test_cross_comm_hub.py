"""CrossCommHub (comms rework, S2): the six cross-comm parts assemble in ONE core object instead of being
hand-wired inside the Qt window. Behavior-preserving — same parts, same wiring, just on the spine. These
tests pin the assembly + the routed-command send sink so the UI can stay a thin consumer.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.core.broadcast import BroadcastVerb
from src.core.cross_comm import EventBus, RouteUncertain, RoutingRule, TargetPool
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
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

    def __init__(self, connected: bool = True) -> None:
        self.is_connected = connected
        self.line_ending = "\n"
        self.written: list[str] = []

    def write(self, command: str) -> None:
        self.written.append(command)


def _dm_with_conn(port: str, firmware: str, connected: bool = True) -> tuple[DeviceManager, _FakeConn]:
    dm = DeviceManager()
    dm.add_device(Device(port=port, firmware=firmware))
    conn = _FakeConn(connected=connected)
    dm._connections[port] = conn  # inject a live connection without real hardware (mirrors open_connection)
    identified(dm, port)  # a routed send is the app's own, and goes only to an identified board
    return dm, conn


def test_hub_assembles_all_parts():
    hub = CrossCommHub(DeviceManager())
    assert isinstance(hub.bus, EventBus)
    assert isinstance(hub.pool, TargetPool)
    assert hub.ingestor is not None
    assert hub.router is not None
    assert hub.broadcast is not None
    # action_resolver is optional but importable in this tree, so it should be present here.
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
    # No live connection on the port -> a logged warning, never an exception.
    hub = CrossCommHub(DeviceManager())
    hub.send_to_port("COM_NOPE", "reboot")  # must not raise


def test_send_to_port_skips_a_dead_connection():
    dm, conn = _dm_with_conn("COM_D", "marauder", connected=False)
    hub = CrossCommHub(dm)
    hub.send_to_port("COM_D", "stop")
    assert conn.written == []  # a disconnected port is not written to


def test_a_write_that_raised_after_handover_has_an_uncertain_result():
    handed = []

    def send_text(port, command, **_kwargs):
        handed.append((port, command))
        raise OSError("the write raised after bytes were handed out")

    hub = SimpleNamespace(dm=SimpleNamespace(send_text=send_text))
    outcome = CrossCommHub._route(hub, "BOARD", "channel 6")

    assert handed == [("BOARD", "channel 6")]
    assert isinstance(outcome, RouteUncertain)
    assert outcome.reason == "the write to BOARD raised and may have reached the board"


def test_router_dispatches_through_the_hub_send_sink():
    # The end-to-end spine: a discovered AP on the bus -> AutoRouter rule -> hub.send_to_port -> serial write.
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
    # A scan on "device A" lands an AP in the shared pool; that publishes target.added on the hub bus.
    # A real RSSI (-50) that clears the -90 floor — an unknown (0) reading is correctly rejected by an
    # explicit floor, and this test exercises the dispatch spine, not the proximity gate.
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
