"""Unattended rules must check the command after substituting target values. Dangerous
results require arming. Device-supplied text can never count as confirmation.
"""
from __future__ import annotations

import pytest

from src.config import settings as app_settings
from src.core.cross_comm import AutoRouter, EventBus, RoutingRule
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
from src.core.safety import command_danger
from src.models.device import Device
from src.models.target import Target, TargetType
from tests.ports import identified


def _router(needs_confirm):
    bus = EventBus()
    sent, refused = [], []
    bus.subscribe("route.refused", lambda _topic, payload: refused.append(payload))
    router = AutoRouter(bus, lambda port, command: sent.append((port, command)),
                        needs_confirm=needs_confirm)
    return bus, router, sent, refused


def _typed_text_is_dangerous(_port, text):
    return bool(command_danger(text))


def _see(bus, ssid="lab-ap", mac="AA:BB:CC:DD:EE:FF", channel=6):
    bus.publish("target.added", {
        "target_type": "ap", "mac": mac, "ssid": ssid, "rssi": -50, "channel": channel})


def _rule(template, **fields):
    return RoutingRule(name="r", device_port="COM7", command_template=template, cooldown=0.0,
                       **fields)


def test_a_network_named_like_an_attack_cannot_make_a_safe_rule_send_one():
    bus, router, sent, refused = _router(_typed_text_is_dangerous)
    router.add_rule(_rule("{ssid}"))

    _see(bus, ssid="attack -t deauth")
    assert sent == []
    assert refused == [{"rule": "r", "port": "COM7",
                        "reason": "the target's name reads as a dangerous command"}]

    _see(bus, ssid="info", mac="AA:BB:CC:DD:EE:01")
    assert sent == [("COM7", "info")]


def test_device_text_is_never_confirmed_even_for_an_armed_rule():
    bus, router, sent, refused = _router(_typed_text_is_dangerous)
    router.add_rule(_rule("ssid -a -n {ssid}", confirmed=True))

    _see(bus, ssid="HomeNet")
    _see(bus, ssid="deauth everyone", mac="AA:BB:CC:DD:EE:01")
    assert sent == [("COM7", "ssid -a -n HomeNet")]
    assert [item["reason"] for item in refused] == [
        "the target's name reads as a dangerous command"]


def test_a_dangerous_command_fires_only_from_a_rule_armed_for_it():
    bus, router, sent, refused = _router(_typed_text_is_dangerous)
    router.add_rule(_rule("attack -t deauth -c {channel}"))

    _see(bus)
    assert sent == []
    assert refused[0]["reason"] == "the command is dangerous and the rule was not armed for it"

    router.remove_rule("r")
    router.add_rule(_rule("attack -t deauth -c {channel}", confirmed=True))
    _see(bus, mac="AA:BB:CC:DD:EE:01")
    assert sent == [("COM7", "attack -t deauth -c 6")]


def test_a_router_built_without_the_check_behaves_as_before():
    bus = EventBus()
    sent = []
    router = AutoRouter(bus, lambda port, command: sent.append((port, command)))
    router.add_rule(_rule("attack -t deauth"))
    _see(bus)
    assert sent == [("COM7", "attack -t deauth")]


class _Conn:
    is_connected = True

    def __init__(self):
        self.written = []

    def write(self, text):
        self.written.append(text)


@pytest.fixture
def hub_with(monkeypatch):
    state = {"confirm": True, "suppress": False}
    monkeypatch.setattr(app_settings, "load_settings", lambda: {
        "_disclaimer_ack": True,
        "safety": {"confirm_dangerous": state["confirm"],
                   "suppress_all_warnings": state["suppress"]}})

    def build(firmware, name=""):
        manager = DeviceManager()
        manager.add_device(Device(port="COM7", firmware=firmware, name=name))
        conn = _Conn()
        manager._connections["COM7"] = conn
        identified(manager, "COM7")  # these tests are about the command, not about the board
        return CrossCommHub(manager), conn, state
    return build


def _discover(hub, ssid, mac="AA:BB:CC:DD:EE:FF"):
    hub.pool.add(Target(target_type=TargetType.AP, mac=mac, ssid=ssid, channel=6, rssi=-50))


def test_the_hub_judges_a_routed_command_for_the_firmware_it_goes_to(hub_with):
    # START is BlueStress's transmit verb and carries no danger word of its own.
    hub, conn, _state = hub_with("bluestress")
    hub.router.add_rule(_rule("{ssid}"))
    _discover(hub, "START")
    assert conn.written == []

    hub, conn, _state = hub_with("marauder")
    hub.router.add_rule(_rule("{ssid}"))
    _discover(hub, "START")
    assert conn.written == ["START"]


def test_the_hub_lets_an_armed_rule_fire_and_holds_an_unarmed_one(hub_with):
    hub, conn, _state = hub_with("marauder")
    hub.router.add_rule(_rule("attack -t deauth"))
    _discover(hub, "lab-ap")
    assert conn.written == []

    hub.router.remove_rule("r")
    hub.router.add_rule(_rule("attack -t deauth", confirmed=True))
    _discover(hub, "lab-ap", mac="AA:BB:CC:DD:EE:01")
    assert conn.written == ["attack -t deauth"]


def test_with_confirmations_off_a_routed_command_is_treated_like_a_typed_one(hub_with):
    hub, conn, state = hub_with("marauder")
    state["confirm"] = False
    hub.router.add_rule(_rule("attack -t deauth"))
    _discover(hub, "lab-ap")
    assert conn.written == ["attack -t deauth"]


@pytest.mark.parametrize("choice", [{"confirm": False}, {"suppress": True}])
def test_with_warnings_off_a_name_from_the_air_still_cannot_be_a_dangerous_command(
        hub_with, choice):
    hub, conn, state = hub_with("marauder")
    state.update(choice)
    refused = []
    hub.bus.subscribe("route.refused", lambda _topic, payload: refused.append(payload["reason"]))
    hub.router.add_rule(_rule("{ssid}"))

    _discover(hub, "attack -t deauth")
    assert conn.written == []
    assert refused == ["the target's name reads as a dangerous command"]

    _discover(hub, "info", mac="AA:BB:CC:DD:EE:01")
    assert conn.written == ["info"]


@pytest.mark.parametrize("board", [("bluestress", ""), ("", "bluestress")],
                         ids=["by firmware", "by name"])
def test_with_warnings_off_the_name_is_judged_for_the_board_it_would_reach(hub_with, board):
    hub, conn, state = hub_with(*board)
    state["suppress"] = True
    hub.router.add_rule(_rule("{ssid}"))
    _discover(hub, "START")
    assert conn.written == []


@pytest.mark.parametrize("name", ["attack -t deauth", "att\x01ack -t deauth",
                                  "a" * 33 + " attack -t deauth"],
                         ids=["plain", "broken by a control character", "behind a long start"])
def test_with_warnings_off_an_armed_rule_still_judges_the_name_that_is_written(hub_with, name):
    hub, conn, state = hub_with("marauder")
    state["suppress"] = True
    hub.router.add_rule(_rule("ssid -a -n {ssid}", confirmed=True))

    _discover(hub, name)
    assert conn.written == []

    _discover(hub, "lab-ap", mac="AA:BB:CC:DD:EE:01")
    assert conn.written == ["ssid -a -n lab-ap"]


@pytest.mark.parametrize("choice", [{"confirm": False}, {"suppress": True}])
@pytest.mark.parametrize("armed", [False, True], ids=["unarmed", "armed"])
def test_a_harmless_name_cannot_turn_a_harmless_command_into_a_dangerous_one(
        hub_with, choice, armed):
    hub, conn, state = hub_with("marauder")
    state.update(choice)
    hub.router.add_rule(_rule("sniffpmkid {ssid}", confirmed=armed))

    _discover(hub, "-d")
    assert conn.written == []

    _discover(hub, "lab-ap", mac="AA:BB:CC:DD:EE:01")
    assert conn.written == ["sniffpmkid lab-ap"]


def test_with_warnings_off_a_dangerous_command_may_carry_a_harmless_name(hub_with):
    hub, conn, state = hub_with("marauder")
    state["suppress"] = True
    hub.router.add_rule(_rule("sniffdeauth {ssid}"))
    _discover(hub, "lab-ap")
    assert conn.written == ["sniffdeauth lab-ap"]
