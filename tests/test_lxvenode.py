"""The fake target parser records what reaches it, so relay tests need no particular target
firmware.
"""

from __future__ import annotations

import pytest

from src.protocols.base import ParsedEvent
from src.protocols.events import LineKind, TextLine
from src.protocols.lxvenode import LxveNodeProtocol


class _FakeTarget:
    protocol_name = "fake"

    def __init__(self) -> None:
        self.seen: list[str] = []

    def parse_line(self, line: str) -> ParsedEvent:
        self.seen.append(line)
        return ParsedEvent(event_type="fake_event", data={"text": line}, raw=line)


@pytest.fixture()
def proto() -> LxveNodeProtocol:
    return LxveNodeProtocol()


def test_node_frame_becomes_device_info(proto):
    ev = proto.parse_line(
        "LXVENODE/1 node role=base fw=0.1.0 board=lxvenode_compact_s3 batt=87 caps=0x0b peers=1"
    )
    assert ev is not None
    assert ev.event_type == "device_info"
    assert ev.data["role"] == "base"
    assert ev.data["fw"] == "0.1.0"
    assert ev.data["batt"] == 87
    assert ev.data["peers"] == 1
    assert ev.data["proto_version"] == 1
    assert ev.data["source"] == "node_frame"


def test_caps_bitmask_decodes_to_tokens(proto):
    # 0x0b = 0b1011 -> bits 0,1,3 -> wifi, ble, lora (design bit order wifi/ble/espnow/lora/nrf24/gps)
    ev = proto.parse_line("LXVENODE/1 node role=relay caps=0x0b")
    assert ev.data["caps"] == 0x0b
    assert ev.data["caps_tokens"] == ["wifi", "ble", "lora"]


def test_caps_beyond_known_range_is_forward_compat_capN(proto):
    ev = proto.parse_line("LXVENODE/1 node caps=0x80")
    assert ev.data["caps_tokens"] == ["cap7"]


def test_caps_absurdly_large_stays_raw_string(proto):
    # Leave masks wider than 64 bits raw to avoid quadratic work on the reader thread.
    big = "0x" + "f" * 64  # 256 bits
    ev = proto.parse_line(f"LXVENODE/1 node caps={big}")
    assert ev.data["caps"] == big
    assert "caps_tokens" not in ev.data


def test_link_frame_becomes_link_state(proto):
    ev = proto.parse_line(
        "LXVENODE/1 link tier=lora rssi=-104 snr=-7 dr=sf9bw125 latency_ms=620 up=1 peer=nodeA mode=compact"
    )
    assert ev.event_type == "link_state"
    assert ev.data["link_event"] == "link"
    assert ev.data["tier"] == "lora"
    assert ev.data["rssi"] == -104
    assert ev.data["snr"] == -7
    assert ev.data["latency_ms"] == 620
    assert ev.data["dr"] == "sf9bw125"
    assert ev.data["up"] is True
    assert ev.data["peer"] == "nodeA"
    assert ev.data["mode"] == "compact"


def test_tier_failover_becomes_link_state(proto):
    ev = proto.parse_line("LXVENODE/1 tier from=wifi to=lora reason=rssi")
    assert ev.event_type == "link_state"
    assert ev.data["link_event"] == "tier"
    assert ev.data["from"] == "wifi"
    assert ev.data["to"] == "lora"
    assert ev.data["reason"] == "rssi"


def test_stats_and_busy_are_link_state(proto):
    ev = proto.parse_line("LXVENODE/1 stats conoutq=6144 evtq=3 cmdq=0 dropped_evt=2 airtime_pct=41")
    assert ev.event_type == "link_state"
    assert ev.data["conoutq"] == 6144
    assert ev.data["dropped_evt"] == 2
    assert ev.data["airtime_pct"] == 41
    busy = proto.parse_line("LXVENODE/1 busy cmdq=full")
    assert busy.event_type == "link_state"
    assert busy.data["link_event"] == "busy"
    assert busy.data["cmdq"] == "full"


def test_tgt_status_hex_digest_decodes(proto):
    ev = proto.parse_line("LXVENODE/1 tele batt=64 vbus=1 tgt=up tgt_status=41726d3d73616665")
    assert ev.event_type == "link_state"
    assert ev.data["batt"] == 64
    assert ev.data["vbus"] is True
    assert ev.data["tgt"] == "up"
    assert ev.data["tgt_status"] == "Arm=safe"
    assert ev.data["tgt_status_hex"] == "41726d3d73616665"


def test_rx_frame_delegates_to_target_parser(proto):
    fake = _FakeTarget()
    proto.set_target_protocol(fake)
    payload_hex = "hello world".encode().hex()
    ev = proto.parse_line(f"LXVENODE/1 rx seq=418 src=target payload={payload_hex}")
    assert ev.event_type == "fake_event"
    assert ev.data["text"] == "hello world"
    assert fake.seen == ["hello world"]


def test_bare_passthrough_line_delegates_to_target_parser(proto):
    # On Wi-Fi and nearby ESP-NOW links, console lines arrive without a node prefix.
    fake = _FakeTarget()
    proto.set_target_protocol(fake)
    line = "LXVEOS/1 ap bssid=aa:bb:cc:dd:ee:ff ssid=4d794e6574 ch=6 rssi=-42 auth=wpa2"
    ev = proto.parse_line(line)
    assert ev.event_type == "fake_event"
    assert fake.seen == [line]


def test_rx_without_payload_is_benign_info(proto):
    fake = _FakeTarget()
    proto.set_target_protocol(fake)
    ev = proto.parse_line("LXVENODE/1 rx seq=419 src=target payload=")
    assert ev.event_type == "info"
    assert ev.data["node_event"] == "rx"
    assert fake.seen == []


def test_node_target_hint_is_only_shown(proto):
    # A name the far board prints can write a `node` line, so its target= binds nothing
    ev = proto.parse_line("LXVENODE/1 node role=base target=marauder")
    assert ev.data["target_said"] == "marauder"
    assert proto.target_protocol_name == ""


def test_set_target_protocol_by_name_is_idempotent(proto):
    proto.set_target_protocol("marauder")
    inst1 = proto._target_proto
    proto.set_target_protocol("marauder")   # same name -> keep the same instance (preserves scan ordinals)
    assert proto._target_proto is inst1


def test_txack_is_info(proto):
    ev = proto.parse_line("LXVENODE/1 txack seq=77 state=delivered")
    assert ev.event_type == "info"
    assert ev.data["node_event"] == "txack"
    assert ev.data["seq"] == 77
    assert ev.data["state"] == "delivered"


def test_unknown_node_type_is_surfaced_not_dropped(proto):
    ev = proto.parse_line("LXVENODE/1 wibble foo=bar answer=42")
    assert ev.event_type == "info"
    assert ev.data["node_event"] == "wibble"
    assert ev.data["fields"] == {"foo": "bar", "answer": "42"}


def test_unknown_key_on_known_type_is_kept(proto):
    ev = proto.parse_line("LXVENODE/1 link tier=wifi rssi=-40 futurekey=xyz")
    assert ev.data["tier"] == "wifi"
    assert ev.data["futurekey"] == "xyz"


def test_empty_value_is_tolerated(proto):
    ev = proto.parse_line("LXVENODE/1 link tier=lost peer=")
    assert ev.event_type == "link_state"
    assert ev.data["tier"] == "lost"
    assert ev.data["peer"] == ""


def test_forward_compat_higher_version_still_parses(proto):
    ev = proto.parse_line("LXVENODE/2 node role=base fw=9.9.9")
    assert ev.event_type == "device_info"
    assert ev.data["proto_version"] == 2


def test_lxnode_prefix_alias_is_accepted(proto):
    # The wire specification also uses the ASCII prefix LXNODE/.
    ev = proto.parse_line("LXNODE/1 link tier=espnow rssi=-60")
    assert ev.event_type == "link_state"
    assert ev.data["tier"] == "espnow"


def test_hostile_long_digit_run_does_not_raise(proto):
    # A 4301-digit version exceeds Python's integer conversion limit. The target parser should
    # receive the line unchanged.
    line = "LXVENODE/" + ("9" * 4301) + " node role=base"
    assert proto.parse_line(line) == TextLine(kind=LineKind.INFO, text=line)

    fake = _FakeTarget()
    proto.set_target_protocol(fake)
    ev = proto.parse_line(line)
    assert ev.event_type == "fake_event"
    assert fake.seen == [line]


def test_blank_line_is_none(proto):
    assert proto.parse_line("   ") is None


def test_identify_claims_node_lines(proto):
    assert proto.identify("LXVENODE/1 node role=base fw=0.1.0") is True
    assert proto.identify("LXNODE/1 link tier=wifi") is True
    assert proto.identify("hello from LxveNode compact") is True
    assert proto.identify("LXVEOS/1 status board=x") is False
    assert proto.identify("random serial noise") is False


def test_metadata(proto):
    assert proto.protocol_name == "lxvenode"
    assert proto.driver_type == "text-cli"
    assert proto.line_ending == "\n"


def test_node_commands_present_and_danger_free(proto):
    cmds = {c.name: c for c in proto.get_commands()}
    assert "nodeinfo" in cmds
    assert "tier" in cmds
    assert "target" in cmds
    assert "target flash" in cmds
    # No Node verb is danger-classed (the node transmits nothing offensive)
    assert all(c.danger == "" for c in cmds.values())


def test_format_command(proto):
    assert proto.format_command("tier", {"mode": "lora"}) == "tier lora"
    assert proto.format_command("nodeinfo") == "nodeinfo"
