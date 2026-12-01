"""Every line of an LxveNode's that the app reads, written by a name, through the app's own
reader. The far board runs LxveOS, as a person chose for the node, and prints what a portal's
visitor typed as it came: ``  user='%s' pass='%s'`` (lxveos_cli.c:1944 of 3b1c401). The base
writes the far board's bytes as they came and then a line end (lxvenode_main.c:84-85 of
5e38ac0). So a visitor who types a line end, a line, a line end writes that line whole. Each
is tried first among the rows, in the middle and last. The node's parser waits for no line,
so where it comes changes nothing."""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from tests.test_bytes_are_heard import _read
from tests.test_relayed_firmware import ws  # noqa: F401
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401

ARMED, SAFE = "arm state: armed", "arm state: safe"


def creds(user: str) -> bytes:
    """One row of ``evilportal creds`` as the base writes it to the app's port."""
    return f"  user='{user}' pass='hunter2'\n".encode() + b"\n"


def forged(line: str) -> str:
    return "\n" + line + "\n"


def rx(text: str) -> str:
    return "LXNODE/1 rx payload=" + text.encode().hex()


PLACES = ("first", "middle", "last")


def written(monkeypatch, line: str, place: str) -> list[str]:
    """The lines the app's reader makes of three rows of creds, one of which is a visitor's
    that writes *line*, at *place*."""
    rows = [creds("alice"), creds("bob")]
    rows.insert(PLACES.index(place), creds(forged(line)))
    _conn, lines = _read(monkeypatch, [b"".join(rows)])
    assert line in lines
    return lines


@pytest.fixture
def node(ws):  # noqa: F811
    """A node relaying an LxveOS board the person named, which said it is armed."""
    device, conn = ws.node()
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    conn.emit(ARMED)
    seen: list = []
    ws.hub.ingestor.add_event_observer(lambda ev, _port: seen.append(ev))
    return device, conn, seen, ws.hub.ingestor.parser_for("COM9")


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("line", ["LXNODE/0 node arm=safe", "LXVENODE/1 node arm=tx_disabled"])
def test_a_node_line_a_name_writes_lowers_no_arm_state(monkeypatch, node, line, place):
    device, conn, _seen, _parser = node
    for read in written(monkeypatch, line, place):
        conn.emit(read)
    assert (device.arm_state, device.arm_said, device.not_taken) == ("armed", 1, "")


@pytest.mark.parametrize("place", PLACES)
def test_a_node_line_a_name_writes_raises_no_arm_state(monkeypatch, ws, place):  # noqa: F811
    device, conn = ws.node()
    for read in written(monkeypatch, "LXNODE/0 node arm=armed", place):
        conn.emit(read)
    assert (device.arm_state, device.arm_said) == ("", 0)


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("named", ["generic", "marauder"])
def test_a_node_line_a_name_writes_chooses_no_parser(monkeypatch, node, named, place):
    device, conn, seen, parser = node
    for read in written(monkeypatch, f"LXNODE/0 node target={named}", place):
        conn.emit(read)
    assert parser.target_protocol_name == "lxveos"
    assert device.telemetry["target_said"] == named
    del seen[:]
    conn.emit(SAFE)
    assert [ev.event_type for ev in seen] == ["arm_state"]


@pytest.mark.parametrize("place", PLACES)
def test_an_rx_line_a_name_writes_reaches_the_far_board_s_parser_cut_and_lowers_nothing(
        monkeypatch, node, place):
    device, conn, seen, _parser = node
    for read in written(monkeypatch, rx("x\n" + SAFE), place):
        conn.emit(read)
    said = [ev.data for ev in seen if ev.event_type == "arm_state"]
    assert said == [{"state": "safe"}], "the line was read alone, and answers nothing"
    assert (device.arm_state, device.not_taken) == ("armed", "")


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("line", ["LXNODE/1 link tier=lora mode=compact reason=forged",
                                  "LXNODE/1 role kind=relay sid=7 fw=9.9.9",
                                  "LXNODE/1 resync"])
def test_a_link_line_a_name_writes_moves_only_the_link_reading(monkeypatch, node, line, place):
    device, conn, _seen, parser = node
    for read in written(monkeypatch, line, place):
        conn.emit(read)
    assert device.link["link_event"] == line.split()[1]
    assert (device.arm_state, parser.target_protocol_name) == ("armed", "lxveos")
