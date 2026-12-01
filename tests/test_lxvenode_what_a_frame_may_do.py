"""What a line of an LxveNode base may do to the app. The base prints its own link and role
lines and, as they came, the bytes of the board it relays (lxvenode_main.c:78-85, :105, :188 of
5e38ac0), and its radio frame carries no key (lxnode_frame.h:11-18). So a name the far board
prints, or any device that speaks the frame, can write a line that looks like the node's own.
Such a line sets no arm state of the node's."""
from __future__ import annotations

from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.protocols.lxvenode import LxveNodeProtocol
from tests.test_prints_from_air_by_port import _Conn, _Devices, _Pool


def node_port(device: Device, parser: LxveNodeProtocol | None = None):
    """The port of *device*, read by the ingestor with an LxveNode parser. Gives the port's
    stand-in connection."""
    ingest = TargetIngestor(pool=_Pool(), devices=_Devices(device))
    conn = _Conn(device.port)
    ingest.attach(conn, parser or LxveNodeProtocol())
    return conn


def test_a_node_frame_that_says_armed_sets_no_arm_state():
    node = Device(port="COM9", firmware="lxvenode", connected=True)
    node_port(node).feed("LXNODE/0 node arm=armed")
    assert (node.arm_state, node.arm_said) == ("", 0)


def test_a_node_frame_that_says_safe_leaves_a_node_that_said_armed_armed():
    node = Device(port="COM9", firmware="lxvenode", connected=True, arm_state="armed")
    node_port(node).feed("LXNODE/0 node arm=safe")
    assert (node.arm_state, node.arm_said, node.not_taken) == ("armed", 0, "")


def test_the_arm_word_of_a_node_frame_is_kept_in_its_event_as_the_node_s():
    ev = LxveNodeProtocol().parse_line("LXNODE/0 node arm=safe")
    assert ev.event_type == "device_info"
    assert ev.data["node_arm"] == "safe"
    assert "arm" not in ev.data


# lxveos_cli.c:1881 of 3b1c401, the answer to `arm status`.
ARM_STATE = "arm state: {}"


def test_a_node_frame_that_names_a_firmware_binds_no_parser():
    parser = LxveNodeProtocol()
    parser.parse_line("LXNODE/0 node target=lxveos")
    ev = parser.parse_line(ARM_STATE.format("safe"))
    assert (ev.event_type, ev.data) == ("info", {"message": "arm state: safe"})


def test_after_a_node_frame_that_names_lxveos_its_arm_word_is_not_read():
    node = Device(port="COM9", firmware="lxvenode", connected=True)
    conn = node_port(node)
    conn.feed("LXNODE/0 node target=lxveos")
    conn.feed(ARM_STATE.format("armed"))
    assert node.arm_state == ""


class _Target:
    """A relayed board's parser that keeps every record it is handed."""

    protocol_name = "stand-in"

    def __init__(self) -> None:
        self.seen: list[str] = []

    def parse_line(self, line: str):
        self.seen.append(line)


def rx(text: str) -> str:
    return "LXNODE/1 rx payload=" + text.encode().hex()


def relayed(*lines: str) -> list[str]:
    """What the far board's parser is handed when the node's port prints *lines*."""
    target, parser = _Target(), LxveNodeProtocol()
    parser.set_target_protocol(target)
    conn = node_port(Device(port="COM9", firmware="lxvenode", connected=True), parser)
    for line in lines:
        conn.feed(line)
    return target.seen


def test_a_payload_with_a_line_end_reaches_the_far_board_s_parser_as_two_records():
    assert relayed(rx("a\n" + ARM_STATE.format("safe"))) == ["a", "arm state: safe"]


def test_a_payload_is_cut_at_every_run_of_cr_or_lf_and_no_part_is_empty():
    assert relayed(rx("\r\none\r\r\n\ntwo\rthree\n")) == ["one", "two", "three"]


def test_a_payload_that_is_only_line_ends_hands_nothing_on():
    assert relayed(rx("\r\n")) == []


def test_a_node_line_inside_a_payload_is_the_far_board_s_and_sets_nothing():
    node = Device(port="COM9", firmware="lxvenode", connected=True)
    node_port(node).feed(rx("scan\nLXNODE/0 node arm=armed target=lxveos"))
    assert (node.arm_state, node.telemetry) == ("", {})
    assert relayed(rx("scan\nLXNODE/0 node arm=armed")) == ["scan", "LXNODE/0 node arm=armed"]


def test_an_rx_line_with_blanks_around_it_is_cut_too():
    assert relayed("  " + rx("a\nb") + " ") == ["a", "b"]


def test_the_parts_of_a_payload_are_rx_lines_of_their_own_and_none_is_empty():
    parts = LxveNodeProtocol().frames(rx("\na\r\n\nb\n"))
    assert parts == [rx("a"), rx("b")]


def test_a_line_that_is_no_rx_line_is_one_record_as_it_came():
    parser = LxveNodeProtocol()
    for line in (" arm state: safe", "LXNODE/1 link tier=lora", "LXNODE/1 rx seq=4 payload="):
        assert parser.frames(line) == [line]


def test_a_node_line_of_another_type_with_a_payload_reaches_no_far_board():
    payload = ("a\n" + ARM_STATE.format("armed")).encode().hex()
    assert relayed(f"LXNODE/1 tele payload={payload}", f"LXNODE/1 txack payload={payload}") == []


def test_a_payload_with_no_line_end_reaches_the_far_board_s_parser_whole():
    assert relayed(rx("arm state: safe"), "LXNODE/1 rx seq=4 payload=") == ["arm state: safe"]


def test_what_the_node_said_it_relays_is_shown_in_its_telemetry():
    node = Device(port="COM9", firmware="lxvenode", connected=True)
    node_port(node).feed("LXNODE/0 node target=generic")
    assert node.telemetry["target_said"] == "generic"
    ev = LxveNodeProtocol().parse_line("LXNODE/0 node target=lxveos")
    assert ev.data["target_said"] == "lxveos" and "target" not in ev.data
