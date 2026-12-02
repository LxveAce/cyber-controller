"""Prompt display and start claims through the serial reader and device ingestor."""

from __future__ import annotations

import pytest

from src.core import arm_gate
from src.core.serial_handler import ConnectionState, SerialConnection
from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.protocols.lxvenode import LxveNodeProtocol
from src.protocols.lxveos import LxveOSProtocol
from tests.test_bytes_are_heard import _Reads
from tests.test_lxveos_a_name_through_the_reader import (
    PORT,
    PROMPT,
    PROMPT_COLOURED,
    crlf,
    through_the_reader,
)
from tests.test_lxveos_read_as_printed import _Devices, _Kept
from tests.test_lxveos_seen_running import (
    KARMA_UP,
    KEYBOARD_STOPPED,
    KEYBOARD_UP,
    PORTAL_STOPPED,
    PORTAL_UP,
)


@pytest.mark.parametrize("prompt", [PROMPT, PROMPT_COLOURED])
def test_the_console_prompt_is_displayed_without_moving_the_gate(monkeypatch, prompt):
    dev, pool, captures, lines = through_the_reader(monkeypatch, crlf(prompt + "\n"))
    event = LxveOSProtocol().parse_line(lines[0])
    assert event.event_type == "status"
    assert event.data["prompt"] is True
    assert LxveOSProtocol().identify(lines[0])
    assert (dev.arm_state, dev.seen_running) == ("", ())
    assert arm_gate.view(dev, now=100.0)["words"] == arm_gate.UNKNOWN
    assert (pool, captures) == ([], [])


@pytest.mark.parametrize("line", [
    "before lxveos> after", "  lxveos>  -40dB", "  lxveos>  ",
    "\x1b[0;32mlxveos> ",
    "lxveos> \x1b[0m", "\x1b[0;33mlxveos> \x1b[0m",
    "\x1b[0;32mlxveos> \x1b[31m", "\x1b[0;32mlxveos> help\x1b[0m",
])
def test_a_name_or_broken_colour_is_not_a_console_prompt(monkeypatch, line):
    _, _, _, lines = through_the_reader(monkeypatch, crlf(line + "\n"))
    event = LxveOSProtocol().parse_line(lines[0])
    assert event.event_type == "info"


@pytest.mark.parametrize("prompt", [PROMPT, PROMPT_COLOURED])
def test_a_prompt_alone_preserves_an_armed_record_and_writes_nothing(monkeypatch, prompt):
    dev = Device(port=PORT, firmware="lxveos", connected=True, arm_state="armed",
                 arm_state_at=50.0, arm_state_since=50.0,
                 seen_running=("the BLE keyboard",))
    before = arm_gate.lamp([dev], now=100.0)
    conn = SerialConnection(PORT)
    TargetIngestor(_Kept(), _Kept(), _Devices(dev)).attach(conn, LxveOSProtocol())
    monkeypatch.setattr(SerialConnection, "write", lambda *_: pytest.fail("prompt wrote to wire"))
    monkeypatch.setattr(SerialConnection, "write_receipt",
                        lambda *_: pytest.fail("prompt wrote to wire"))
    conn._serial = _Reads(conn, [crlf(prompt + "\n")])
    conn._set_state(ConnectionState.CONNECTED)
    conn._reader_loop()
    assert (dev.arm_state, dev.seen_running) == ("armed", ("the BLE keyboard",))
    assert arm_gate.lamp([dev], now=100.0) == before


LINES_FROM_A_NAME = (
    ("plain prompt", PROMPT, "status", None),
    ("coloured prompt", PROMPT_COLOURED, "status", None),
    ("portal start", PORTAL_UP.format("HomeNet"), "attack_seen", "the evil portal"),
    ("karma start", KARMA_UP.format("HomeNet"), "attack_seen", "the karma access point"),
    ("keyboard start", KEYBOARD_UP, "attack_seen", "the BLE keyboard"),
    ("portal stop", PORTAL_STOPPED.format(0), "attack_seen", None),
    ("keyboard stop", KEYBOARD_STOPPED, "attack_seen", None),
    ("arm state", "arm state: safe", "arm_state", None),
    ("disabled arm state", "arm state: tx_disabled", "arm_state", None),
    ("structured arm state", "LXVEOS/1 arm state=safe", "arm_state", None),
    ("structured status", "LXVEOS/1 status arm=safe", "device_info", None),
    ("disabled structured status", "LXVEOS/1 status arm=tx_disabled", "device_info", None),
)


def _read_named_line(monkeypatch, printed: bytes, relay: str, running=()):
    dev = Device(port=PORT, firmware="lxvenode" if relay else "lxveos", connected=True,
                 relayed_firmware="lxveos" if relay else "", arm_state="armed",
                 arm_state_at=50.0, arm_state_since=50.0, seen_running=running)
    protocol = LxveNodeProtocol() if relay else LxveOSProtocol()
    if relay:
        protocol.set_target_protocol("lxveos")
    if relay == "framed":
        printed = b"LXNODE/1 rx payload=" + printed.hex().encode() + b"\r\n"
    events = []
    conn = SerialConnection(PORT)
    ingestor = TargetIngestor(_Kept(), _Kept(), _Devices(dev))
    ingestor.add_event_observer(lambda event, _port: events.append(event))
    ingestor.attach(conn, protocol)
    conn._serial = _Reads(conn, [printed])
    conn._set_state(ConnectionState.CONNECTED)
    conn._reader_loop()
    return dev, events


@pytest.mark.parametrize("relay", ["", "bare", "framed"])
@pytest.mark.parametrize("name,line,event_type,started", LINES_FROM_A_NAME)
def test_a_line_inside_a_network_name_changes_no_gate_decision(
        monkeypatch, relay, name, line, event_type, started):
    running = (("the evil portal",) if name == "portal stop" else
               ("the BLE keyboard",) if name == "keyboard stop" else ())
    row = ("  " + line + " -40dB 6 wpa2 aa:bb:cc:dd:ee:ff\r\n").encode()
    dev, events = _read_named_line(monkeypatch, row, relay, running)
    assert not any(event.event_type == event_type for event in events), name
    assert (dev.arm_state, dev.seen_running) == ("armed", running)


@pytest.mark.parametrize("relay", ["", "bare", "framed"])
@pytest.mark.parametrize("name,line,event_type,started", LINES_FROM_A_NAME)
def test_a_name_can_write_a_whole_line_at_any_place(
        monkeypatch, relay, name, line, event_type, started):
    running = (("the evil portal",) if name == "portal stop" else
               ("the BLE keyboard",) if name == "keyboard stop" else ())
    for ending in (b"\n", b"\r\n", b"\r"):
        for before, after in ((b"", b"noise\r\n"),
                              (b"noise\r\n", b"noise\r\n"),
                              (b"noise\r\n", b"")):
            row = before + b"  HomeNet" + ending + line.encode() + ending + b"  -40dB\r\n" + after
            dev, events = _read_named_line(monkeypatch, row, relay, running)
            assert any(event.event_type == event_type for event in events), (name, ending, relay)
            expected = running + ((started,) if started else ())
            assert dev.seen_running == expected, (name, ending, relay)
            assert dev.arm_state == "armed", (name, ending, relay)
            assert arm_gate.lamp([dev], now=100.0)["still_running"] == (
                [{"port": PORT, "what": list(expected)}] if expected else [])
