"""What each connected board offers for a found network, station or device, with every line it
would write and how dangerous the action is."""
from __future__ import annotations

import dataclasses
import types

import pytest

from src.core import action_resolver
from src.core.action_resolver import ActionResolver
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.models.action import ActionCategory, TargetAction
from src.models.device import Device
from src.models.target import Target, TargetType

BSSID = "AA:BB:CC:DD:EE:01"


def _boards(*boards: tuple[str, str]) -> DeviceManager:
    """A device manager with these (port, firmware) boards connected, in this order."""
    dm = DeviceManager(identify_on_connect=lambda: False)
    for port, firmware in boards:
        dm.add_device(Device(port=port, firmware=firmware, connected=True))
    return dm


def _network(source: str = "COM3", index: int | None = 3) -> Target:
    """An access point as the pool holds it after the board on *source* found it."""
    pool = TargetPool(EventBus())
    found = Target(mac=BSSID, target_type=TargetType.AP, ssid="Lab", channel=6,
                   device_source=source, extra={} if index is None else {"index": index})
    pool.add(found)
    return pool.get(found.key)


def _by_name(offer) -> dict:
    return {action.name: action for action in offer.actions}


def test_an_action_needs_no_argument_unless_it_says_so():
    plain = TargetAction("Sniff PMKID", "sniffpmkid", "Capture PMKID handshakes")
    bare = TargetAction("SubGHz Replay", "subghz tx", "Replay a signal", needs_argument=True)
    assert plain.needs_argument is False
    assert bare.needs_argument is True


def test_the_board_that_found_a_network_offers_its_numbered_actions_with_every_line():
    dm = _boards(("COM3", "marauder"), ("COM4", "marauder"))

    offers = ActionResolver(dm).offers(_network())

    assert [(offer.port, offer.firmware) for offer in offers] == [
        ("COM3", "marauder"), ("COM4", "marauder")]
    found_by = _by_name(offers[0])
    deauth = found_by["Deauth AP"]
    assert deauth.lines == ("select -a 3", "attack -t deauth")
    assert deauth.danger == "lab-only"
    assert deauth.uses_index is True
    assert deauth.category is ActionCategory.ATTACK
    assert deauth.chain_events == ("deauth_detected",)
    pmkid = found_by["Sniff PMKID"]
    assert pmkid.lines == ("channel -s 6", "sniffpmkid")
    assert pmkid.danger == ""
    assert pmkid.uses_index is False
    assert pmkid.chain_events == ()
    # The other Marauder has its own list of numbers. Number 3 there is another network.
    other = offers[1].actions
    assert other and not any(action.uses_index for action in other)
    assert "Sniff PMKID" in _by_name(offers[1])


def test_a_network_with_no_number_gets_no_numbered_action_from_any_board():
    offers = ActionResolver(_boards(("COM3", "marauder"))).offers(_network(index=None))
    assert offers and not any(action.uses_index for action in offers[0].actions)


def test_a_board_that_offers_nothing_for_the_target_is_left_out():
    dm = _boards(("COM5", "flipper"), ("COM3", "marauder"), ("COM6", ""))
    dm.add_device(Device(port="COM7", firmware="marauder", connected=False))

    assert [offer.port for offer in ActionResolver(dm).offers(_network())] == ["COM3"]


def test_an_offer_carries_what_its_table_says_of_the_action(monkeypatch):
    table = {TargetType.AP: [TargetAction(
        "Replay", "replay {mac}", "Replay what was heard from this network",
        ActionCategory.CAPTURE, pre_commands=["channel {channel}"],
        chain_events=["capture_added"], needs_argument=True)]}
    monkeypatch.setattr(action_resolver, "get_protocol_module",
                        lambda name: types.SimpleNamespace(TARGET_ACTIONS=table))

    offer = ActionResolver(_boards(("COM3", "marauder"))).offers(_network())[0]

    (replay,) = offer.actions
    assert replay.name == "Replay"
    assert replay.description == "Replay what was heard from this network"
    assert replay.category is ActionCategory.CAPTURE
    assert replay.lines == ("channel 6", f"replay {BSSID}")
    assert replay.needs_argument is True
    assert replay.chain_events == ("capture_added",)


def test_what_is_offered_cannot_be_changed_by_whoever_holds_it():
    offer = ActionResolver(_boards(("COM3", "marauder"))).offers(_network())[0]
    with pytest.raises(dataclasses.FrozenInstanceError):
        offer.actions[0].lines = ("attack -t deauth",)
    with pytest.raises(dataclasses.FrozenInstanceError):
        offer.port = "COM4"
