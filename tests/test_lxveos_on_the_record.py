"""The LxveOS parser keeps its rule in the record of its connection (src/core/hearing.py).

A word that would make the app less careful counts only as the answer to a question the app
sent, on a line that was quiet before it, with nothing known to run that prints what other
devices send. What changes with the move is one thing: bytes with no line end count as the
board having printed. Lines are as lxveos_cli.c of 3b1c401 prints them (kept source).
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.protocols import lxveos
from src.protocols.lxveos import LxveOSProtocol

ROOT = Path(__file__).resolve().parents[1]
# lxveos_cli.c:1891 and :1934
ARMED = "ARMED — offensive-TX ops permitted until 'disarm' or inactivity timeout."
DISARMED = "disarmed — state SAFE. Offensive TX not permitted."
PORTAL, KARMA, KEYBOARD = "the evil portal", "the karma access point", "the BLE keyboard"


class _Still:
    """The clock the board's parser reads, handed in. It moves only when a test moves it."""

    def __init__(self) -> None:
        self.now = 100.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def board_time(monkeypatch):
    clock = _Still()
    monkeypatch.setattr(lxveos, "time", clock)
    return clock


class _Conn:
    """A connection as the ingestor sees it: its lines, and the stamp of its last bytes."""

    def __init__(self, port: str) -> None:
        self.port = port
        self._callbacks: list = []

    def on_line(self, callback) -> None:
        self._callbacks.append(callback)

    def feed(self, line: str) -> None:
        for callback in list(self._callbacks):
            callback(line)


class _Devices:
    def __init__(self, *devices: Device) -> None:
        self._devices = {device.port: device for device in devices}

    def get_device(self, port: str):
        return self._devices.get(port)


class _Pool:
    def add(self, _target) -> None:
        pass


def _connected(dev: Device):
    """*dev*'s board on a connection of its own, with the ingestor and the parser on it."""
    ingest, conn, parser = TargetIngestor(pool=_Pool(), devices=_Devices(dev)), \
        _Conn(dev.port), LxveOSProtocol()
    ingest.attach(conn, parser)
    return ingest, conn, parser


@pytest.mark.parametrize("bytes_before, state, not_taken", [
    (0.2, "armed", "printing"), (0.99, "armed", "printing"), (1.1, "safe", "")])
def test_bytes_with_no_line_end_before_a_disarm_are_the_board_printing(board_time, bytes_before,
                                                                       state, not_taken):
    dev = Device(port="COM23", firmware="lxveos")
    ingest, conn, _parser = _connected(dev)
    board_time.now += 5.0
    conn.feed(ARMED)
    board_time.now += 5.0
    conn.heard_at = board_time.now - bytes_before
    ingest.note_command_writing("COM23", "disarm")
    conn.feed(DISARMED)
    assert (dev.arm_state, dev.not_taken) == (state, not_taken)


def test_a_new_connection_gets_a_new_record_seeded_with_what_the_device_saw_run():
    dev = Device(port="COM23", firmware="lxveos", seen_running=(KARMA, KEYBOARD),
                 running_when_ended=(PORTAL, KEYBOARD))
    _ingest, _conn, first = _connected(dev)
    assert first.hearing.prints_from_air() == (KARMA, PORTAL)
    _ingest, _conn, second = _connected(Device(port="COM23", firmware="lxveos"))
    assert second.hearing is not first.hearing and second.hearing.prints_from_air() == ()


def test_a_disarm_beside_a_portal_from_before_carries_what_prints_from_the_air(board_time):
    dev = Device(port="COM23", firmware="lxveos", running_when_ended=(PORTAL,))
    ingest, conn, parser = _connected(dev)
    board_time.now += 5.0
    ingest.note_command_writing("COM23", "disarm")
    ev = parser.parse_line(DISARMED)
    assert (ev.data["answer"], ev.data["air"]) == ({}, [PORTAL])


# Verbatim COM23 captures of `info` (LxveOS 0.1.0-m0), as in the protocol tests, and the status
# line (lxveos_cli.c:200-212).
INFO = ["fw    : LxveOS 0.1.0-m0", "board : bare_esp32_headless", "chip  : esp32",
        "ui    : headless"]
STATUS = ("LXVEOS/1 status board=bare_esp32_headless chip=esp32 ui=headless fw=0.1.0-m0 "
          "panel=none caps=0x007 ops=12/3/6 heap=184988 arm={} tx=1")


def test_what_the_board_says_of_itself_without_its_gate_answers_no_question(board_time):
    dev = Device(port="COM23", firmware="lxveos")
    ingest, conn, _parser = _connected(dev)
    board_time.now += 5.0
    conn.feed(ARMED)
    board_time.now += 5.0
    ingest.note_command_writing("COM23", "arm status")
    for line in INFO:
        conn.feed(line)
    conn.feed("arm state: safe")
    assert (dev.arm_state, dev.telemetry["fw"]) == ("safe", "0.1.0-m0")


def test_the_status_line_beside_a_portal_is_not_taken(board_time):
    dev = Device(port="COM23", firmware="lxveos", running_when_ended=(PORTAL,))
    ingest, conn, _parser = _connected(dev)
    board_time.now += 5.0
    ingest.note_command_writing("COM23", "status")
    conn.feed(STATUS.format("safe"))
    assert (dev.arm_state, dev.not_taken) == ("", "air")


def test_a_disarm_sent_twice_in_one_wait_has_no_answer_the_app_takes(board_time):
    dev = Device(port="COM23", firmware="lxveos")
    ingest, conn, _parser = _connected(dev)
    board_time.now += 5.0
    conn.feed(ARMED)
    board_time.now += 5.0
    for _ in range(2):
        ingest.note_command_writing("COM23", "disarm")
    conn.feed(DISARMED)
    conn.feed(DISARMED)
    assert (dev.arm_state, dev.not_taken) == ("armed", "")


def test_a_question_written_while_a_line_is_read_finds_the_line_heard(board_time):
    parser = LxveOSProtocol()
    read = parser.hearing.doubt

    def read_then_ask(kind, now):
        """The app writes its question while the board's line is being read."""
        fields = read(kind, now)
        del parser.hearing.doubt
        parser.note_command("status")
        return fields

    parser.hearing.doubt = read_then_ask
    board_time.now += 5.0
    parser.parse_line(ARMED)
    board_time.now += 0.1
    assert parser.parse_line(DISARMED).data["answer"] == {"printing": True}


def test_the_device_imports_no_parser():
    tree = ast.parse((ROOT / "src/models/device.py").read_text(encoding="utf-8"))
    modules = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert not [name for name in modules if name.startswith("src.protocols.")]
