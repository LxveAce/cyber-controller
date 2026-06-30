"""Meshtastic exchanges protobuf frames over StreamAPI. Text commands are ignored and plain
serial lines cannot establish structured telemetry.
"""

from __future__ import annotations

from src.models.target import TargetType
from src.protocols import get_protocol, meshtastic
from src.protocols.base import ParsedEvent
from src.protocols.meshtastic import MeshtasticProtocol


def test_get_commands_is_empty() -> None:
    assert MeshtasticProtocol().get_commands() == []


def test_get_commands_claims_no_device_control() -> None:
    cmds = MeshtasticProtocol().get_commands()
    control_words = ("info", "nodes", "send", "reboot", "relay")
    for ci in cmds:
        name = ci.name.lower()
        assert not any(w in name for w in control_words), ci.name


def test_cached_commands_also_empty() -> None:
    assert get_protocol("meshtastic").cached_commands() == []


def test_target_actions_has_no_ap_action() -> None:
    assert not meshtastic.TARGET_ACTIONS.get(TargetType.AP)


def test_target_actions_is_empty() -> None:
    assert meshtastic.TARGET_ACTIONS == {}


def test_broadcast_capabilities_is_empty() -> None:
    assert meshtastic.BROADCAST_CAPABILITIES == {}


def test_parse_line_emits_generic_info_only() -> None:
    """The firmware does not emit pipe-delimited Node lines. Show them as text without
    inferring telemetry.
    """
    line = "Node: !a1b2c3d4 | Name: BaseCamp | SNR: 9.5 | Battery: 92%"
    event = MeshtasticProtocol().parse_line(line)
    assert isinstance(event, ParsedEvent)
    assert event.event_type == "info"
    assert event.raw == line
    # No structured telemetry claims.
    assert set(event.data.keys()) <= {"message"}
    for fabricated in ("snr", "battery", "node_id", "lat", "lon"):
        assert fabricated not in event.data


def test_parse_line_blank_is_noise() -> None:
    assert MeshtasticProtocol().parse_line("   ") is None
