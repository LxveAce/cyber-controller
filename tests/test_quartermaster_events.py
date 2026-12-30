"""A Quartermaster node and a Dragon Detector are known by their own lines, and what a node
hears reaches the Hunt tables."""
from __future__ import annotations

from functools import reduce
from operator import xor

import pytest

from src.core import handshake, safety
from src.core.ble_fact_projection import project_addressed
from src.core.broadcast import BroadcastVerb, broadcast_capability
from src.core.command_secrets import lines_without_secrets, password_start, without_secrets
from src.core.qmnode import wire
from src.core.target_ingest import TargetIngestor
from src.models.target import TargetType
from src.protocols import (
    PROTOCOL_DISPLAY_NAMES,
    driver_type_for,
    get_protocol,
    holds_dtr_for,
    quartermaster_node,
)
from src.protocols.dragon_detector import DragonDetectorProtocol
from src.protocols.events import ApSeen, BleSeen, Mac
from src.protocols.quartermaster_node import QuartermasterNodeProtocol
from tests.test_feed_tap import listen, settle
from tests.test_feed_tap import rig as rig


def marked(body: str) -> str:
    return f"@{body}*{reduce(xor, body.encode('ascii'), 0):02X}"


HELLO = marked("H,1,a1b2c3d4e5f6,1.3.0,0.2,8,0,c5-8mb,wifi24+wifi5+ble+espnow,US,4,idle")
NETWORK = marked("W,7,120,AA:BB:CC:DD:EE:FF,-61,6,2437,3,4,4,0002,436f66666565")
DEVICE = marked("B,8,40,11:22:33:44:55:66,1,-70,03,004c,54616721")
STATUS = marked("S,9,60000,12,950,31,18,0,4,151000,run")
RELAYED = marked("R,0a0b0c0d0e0f,@W,2,300,AA:BB:CC:DD:EE:01,-80,36,5180,6,4,4,0000,")
ALERT = "ALERT Flipper: Flipper Zero / -61 dBm / name"
KEY = "00112233445566778899aabbccddeeff"


def test_both_are_registered_and_only_the_node_has_a_public_name():
    assert isinstance(get_protocol("quartermaster-node"), QuartermasterNodeProtocol)
    assert isinstance(get_protocol("dragon-detector"), DragonDetectorProtocol)
    assert PROTOCOL_DISPLAY_NAMES["quartermaster-node"] == "Quartermaster Node"
    assert "dragon-detector" not in PROTOCOL_DISPLAY_NAMES
    assert driver_type_for("quartermaster-node") == "text-cli"
    assert holds_dtr_for("quartermaster-node") is False


def test_a_network_heard_becomes_a_hunt_row_without_a_list_position():
    event = get_protocol("quartermaster-node").parse_line(NETWORK)

    seen = quartermaster_node.record_of(NETWORK)
    assert isinstance(seen, wire.WifiSeen) and (seen.mhz, seen.seq) == (2437, 7)
    assert event == ApSeen(address=Mac(seen.bssid), name=seen.ssid, channel=seen.channel,
                           rssi=seen.rssi, auth="WPA2_PSK", band="", run=None, number=None)
    target = TargetIngestor._event_to_target(event, "COM7")
    assert (target.target_type, target.mac, target.ssid) == (
        TargetType.AP, "AA:BB:CC:DD:EE:FF", "Coffee")
    assert (target.rssi, target.channel, target.encryption) == (-61, 6, "WPA2_PSK")


def test_a_device_heard_becomes_a_hunt_row_the_journal_takes():
    event = get_protocol("quartermaster-node").parse_line(DEVICE)

    seen = quartermaster_node.record_of(DEVICE)
    assert isinstance(seen, wire.BleSeen)
    assert event == BleSeen(address=Mac(seen.address), name=seen.name, address_type="random",
                            rssi=seen.rssi, name_hex=None, label="", company=None,
                            appearance=None, seen_as="")
    target = TargetIngestor._event_to_target(event, "COM7")
    assert (target.target_type, target.mac, target.ssid) == (
        TargetType.BLE, "11:22:33:44:55:66", "Tag!")
    fact = project_addressed(
        event.data, {"port": "COM7", "firmware": "quartermaster-node", "connection_id": "1"})
    assert fact is not None and fact["address_type"] == "random"


def test_a_sighting_a_hub_passed_on_keeps_whose_it_was():
    event = get_protocol("quartermaster-node").parse_line(RELAYED)

    report = quartermaster_node.record_of(RELAYED)
    assert isinstance(report, wire.Relayed) and report.origin == "0a0b0c0d0e0f"
    assert report.record.hidden
    assert event == ApSeen(address=Mac(report.record.bssid), name="", channel=36,
                           rssi=-80, auth="WPA3_PSK", band="", run=None, number=None)


ORIGIN = "0a0b0c0d0e0f"
RELAYED_DEVICE = marked(f"R,{ORIGIN},@B,5,40,11:22:33:44:55:66,0,127,03,004c,")
RELAYED_NOTE = marked(f"R,{ORIGIN},@L,9,boot")
BAD_PAYLOAD = marked(f"R,{ORIGIN},@W,short")


def test_relayed_device_keeps_the_address_type_and_unknown_signal():
    report = quartermaster_node.record_of(RELAYED_DEVICE)
    assert isinstance(report, wire.Relayed) and report.origin == ORIGIN
    assert report.record.rssi == 127 and report.record.address_type == 0
    event = QuartermasterNodeProtocol().parse_line(RELAYED_DEVICE)
    assert event == BleSeen(address=Mac(report.record.address), name="", address_type="public",
                            rssi=None, name_hex=None, label="", company=None,
                            appearance=None, seen_as="")
    assert "rssi" not in event.data


@pytest.mark.parametrize(("line", "kind", "marker"), [
    (HELLO, wire.Hello, "H"),
    (STATUS, wire.Status, "S"),
    (marked("A,7,HELLO,ok,"), wire.Ack, "A"),
    (marked("L,8,boot"), wire.Note, "L"),
    (RELAYED_NOTE, wire.Note, "L"),
    (marked("C,10,1,0,2,idle,0,0"), wire.Cluster, "C"),
    (marked(f"N,11,{ORIGIN},up,15,-30,4,0"), wire.Member, "N"),
    (marked(f"J,12,{ORIGIN},-30,1.3,c5"), wire.Candidate, "J"),
])
def test_other_reports_give_the_inner_type_and_relay_origin(line, kind, marker):
    report = quartermaster_node.record_of(line)
    origin = None
    if isinstance(report, wire.Relayed):
        origin, report = report.origin, report.record
    assert isinstance(report, kind)
    event = QuartermasterNodeProtocol().parse_line(line)
    assert isinstance(event, quartermaster_node.NodeSaid)
    assert (event.what.value, event.origin) == (marker, origin)
    assert TargetIngestor._event_to_target(event, "COM7") is None


def test_a_marked_line_that_cannot_be_used_is_told_apart_from_noise():
    parser = get_protocol("quartermaster-node")
    corrupt = NETWORK[:-2] + "00"
    assert not wire.parse(corrupt).sum_ok
    for line in (corrupt, HELLO.replace("@H,1,", "@H,2,"), BAD_PAYLOAD, "@?" * 121):
        assert quartermaster_node.record_of(line) is None
        assert parser.parse_line(line) == quartermaster_node.NodeDamaged(
            origin=ORIGIN if line == BAD_PAYLOAD else None)
    for noise in ("", "   ", "ESP-ROM:esp32c5-eco2-20250121", "rst:0x1 (POWERON)", marked("Z,1")):
        assert parser.parse_line(noise) is None


@pytest.mark.parametrize("origin", ["0" * 11, "0" * 13, "x" * 12])
def test_an_invalid_origin_is_not_attributed(origin):
    line = marked(f"R,{origin},@L,2,note")
    assert quartermaster_node.record_of(line) is None
    assert QuartermasterNodeProtocol().parse_line(line) == quartermaster_node.NodeDamaged(
        origin=None)


def test_the_maximum_names_and_readings_fit_and_longer_names_are_damage():
    parse = QuartermasterNodeProtocol().parse_line
    network = "W,0,0,AA:BB:CC:DD:EE:FF,-128,255,0,255,0,0,0000,"
    device = "B,1,0,11:22:33:44:55:66,0,126,00,,"
    for prefix, limit in ((network, 32), (device, 64)):
        line = prefix + "41" * limit
        assert parse(marked(line)).name == "A" * limit
        assert isinstance(parse(marked(line + "41")), quartermaster_node.NodeDamaged)
    ap = parse(marked(network + "0000"))
    assert (ap.rssi, ap.channel, ap.auth, ap.name) == (-128, 255, "", "")
    assert parse(marked(network.replace(",255,0,", ",0,0,", 1))).channel is None
    assert parse(marked(device)).rssi == 126


@pytest.mark.parametrize(("line", "sighting", "marker", "origin"), [
    (NETWORK, ApSeen, "W", None), (RELAYED, ApSeen, "W", ORIGIN),
    (DEVICE, BleSeen, "B", None), (RELAYED_DEVICE, BleSeen, "B", ORIGIN),
])
def test_a_refused_sighting_still_counts_as_a_report(monkeypatch, line, sighting, marker, origin):
    assert quartermaster_node.record_of(line) is not None
    monkeypatch.setattr(sighting, "of", lambda *args, **kwargs: None)
    event = QuartermasterNodeProtocol().parse_line(line)
    assert isinstance(event, quartermaster_node.NodeSaid)
    assert (event.what.value, event.origin) == (marker, origin)


def test_one_record_per_marked_line_and_only_the_old_view_gets_the_line(rig):
    ingestor, connection = rig.wire(QuartermasterNodeProtocol())
    old = []
    ingestor.add_event_observer(lambda event, port: old.append(event))
    inbox = listen(ingestor.feed)
    lines = [NETWORK, DEVICE, RELAYED, RELAYED_DEVICE, HELLO, RELAYED_NOTE, BAD_PAYLOAD]
    for line in ["boot", *lines, marked("Z,1")]:
        connection.feed(line)
    settle(ingestor.feed)

    assert [view.raw for view in old] == lines
    assert [view.event_type for view in old] == [
        "ap_found", "ble_found", "ap_found", "ble_found", "qm_record", "qm_record", "qm_damaged"]
    assert old[0].data == dict(bssid="AA:BB:CC:DD:EE:FF", ssid="Coffee", channel=6,
                               rssi=-61, encryption="WPA2_PSK", band="", name_incomplete=False)
    assert old[1].data == dict(mac="11:22:33:44:55:66", name="Tag!", type="random", rssi=-70,
                               name_incomplete=False, label="", label_incomplete=False,
                               kind="", tracker=False)
    assert [view.data for view in old[-3:]] == [{}, {}, {}]
    for event, view in zip(inbox.records, old, strict=True):
        assert view.event is event and not hasattr(event, "raw")
        assert {"frame", "qm"}.isdisjoint(view.data)


def test_only_a_whole_checksummed_line_names_the_node():
    parser = get_protocol("quartermaster-node")

    assert parser.identify(HELLO) and parser.identify(NETWORK)
    assert not parser.identify(HELLO[:-2] + "00") and not parser.identify("@H,1,")
    assert quartermaster_node.is_hello(HELLO) and not quartermaster_node.is_hello(NETWORK)
    assert handshake.detect_firmware([HELLO, STATUS]) == "quartermaster-node"


def test_the_commands_are_labelled_in_words_and_none_is_marked_dangerous():
    parser = get_protocol("quartermaster-node")
    by_name = {info.name: info for info in parser.get_commands()}

    assert {name for name, info in by_name.items() if info.category == "node"} == {
        "#HELLO", "#START", "#STOP", "#IDENT", "#LED", "#REBOOT", "#PLAN"}
    assert {name for name, info in by_name.items() if info.category == "hub"} == {
        "#HUB,<channel>,<psk>", "#PAIR", "#ADMIT", "#FORGET", "#UNPAIR", "#TO", "#AIR", "#USB"}
    assert "#BOOTLOADER" not in by_name
    for name, info in by_name.items():
        assert info.danger == "" and safety.classify(name, info) == safety.SAFE
        if info.category == "hub":
            assert "encrypted radio" in info.description
    assert "probe requests" in by_name["#PLAN"].description
    sent = quartermaster_node.command_line("HUB", "6", KEY)
    assert parser.command_info(sent) == by_name["#HUB,<channel>,<psk>"]
    assert safety.command_danger(sent, "quartermaster-node") == safety.SAFE


@pytest.mark.parametrize("line, kept", [
    (f"#HUB,6,{KEY}*69", "#HUB,6,"),
    (f"#HUB,6,{KEY}", "#HUB,6,"),
    (f"#HUB,6,{KEY.upper()}*69", "#HUB,6,"),
    (f"#hub,11,{KEY}", "#hub,11,"),
    (f"#HUB,,{KEY}*5F", "#HUB,,"),
    (f"#HUB,6 {KEY}", "#HUB,6 "),
], ids=["with its checksum", "without one", "in capital digits", "in a small-letter name",
        "with no channel", "after a space"])
def test_the_key_of_a_hub_line_is_kept_out_of_what_is_recorded(line, kept):
    assert without_secrets(line) == (kept + "[removed]", True)
    assert password_start(f"sent {line} to the board") == len("sent " + kept)
    assert lines_without_secrets([line, f"#TO,a1b2c3d4e5f6,IDENT,{KEY}"]) == (
        [kept + "[removed]", "#TO,a1b2c3d4e5f6,IDENT,[removed]"], True)


def test_the_hub_line_as_the_app_writes_it_is_one_of_those():
    assert quartermaster_node.command_line("HUB", "6", KEY) == f"#HUB,6,{KEY}*69"
    assert quartermaster_node.command_line("HUB", "", KEY) == f"#HUB,,{KEY}*5F"


@pytest.mark.parametrize("command", [
    "#HELLO", "#PLAN,4,US,07fe,0001,30,80,110,1", "#START", "#STOP", "#IDENT,10", "#LED,none",
    "#LED,rgb,8,1", "#REBOOT", "#PAIR", "#PAIR,60", "#ADMIT,a1b2c3d4e5f6",
    "#FORGET,a1b2c3d4e5f6", "#UNPAIR", "#TO,a1b2c3d4e5f6,IDENT,5", "#AIR", "#USB",
])
def test_no_other_command_of_the_board_loses_anything(command):
    sent = get_protocol("quartermaster-node").format_command(command)

    assert without_secrets(command) == (command, False)
    assert without_secrets(sent) == (sent, False)
    assert password_start(f"sent {sent} to the board") is None


def test_a_command_is_written_with_its_checksum_and_no_line_end():
    parser = get_protocol("quartermaster-node")

    assert quartermaster_node.command_line("#IDENT", "10") == "#IDENT,10*7F"
    assert parser.format_command("#IDENT", {"seconds": "10"}) == "#IDENT,10*7F"
    assert parser.format_command("#LED,none") == quartermaster_node.command_line("LED", "none")
    with pytest.raises(ValueError):
        quartermaster_node.command_line("IDENT", "1,2")


def test_stop_all_reaches_a_node_and_no_name_can_write_its_lines():
    module, row = broadcast_capability("quartermaster-node", BroadcastVerb.STOP_ALL)

    assert module is quartermaster_node and row == ((), "#STOP")
    assert QuartermasterNodeProtocol.HEARS.air_writes is False
    assert not QuartermasterNodeProtocol.HEARS.from_air


def test_a_detector_s_lines_are_its_own():
    detector = get_protocol("dragon-detector")

    assert detector.protocol_name == "dragon-detector"
    assert detector.identify(ALERT) and detector.identify("BADGE_INFO 2.4.1")
    assert not detector.identify("ALERT") and not detector.identify("an ALERT Flipper: x")
    assert handshake._own_line(ALERT) == "dragon-detector"
    assert handshake._claims([ALERT]) == {"dragon-detector": 1}
