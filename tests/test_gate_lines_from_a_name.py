"""Every line of the gate that the watch waits for, written by a name from the air.

Marauder prints a beacon's name byte for byte inside its row (WiFiScan.cpp:7599-7606, v1.20.0):
the rssi, ``Ch:`` and the channel, the BSSID, `` ESSID: ``, the name, a space, two bytes of the
beacon in hex each with a space after it, and ``Serial.println()`` (:7650-7678). The app's own
reader cuts what a port prints at every run of CR or LF (serial_handler.py, ``_run_reader_loop``)
and drops empty lines. So a name that holds a line end writes a line of its own, and a name that
ends without one has the row's tail joined to its last line.

Here each name goes through the real ``SerialConnection`` of the device manager, over a stand-in
for ``serial.Serial``: no port is opened. A Wi-Fi name holds at most 32 bytes. The erase question
is longer and fits only a Bluetooth name, which the reader cuts the same way.
"""
from __future__ import annotations

import pytest

from src.core import serial_handler
from src.core.broadcast import AT_GATE, BroadcastEngine, BroadcastVerb
from src.core.deadman_auth import LIFTED_AFTER_LINES, LIFTED_UNTYPED
from src.core.device_manager import DeviceManager, Origin
from src.models.device import Device
from tests.test_identify_flipper import Recorder

HEAD = b"-50 Ch: 6 aa:bb:cc:11:22:33 ESSID: "
TAIL = b" 31 04 \r\n"
# The row of a network named HomeNet, as the reader cuts it.
HOME = HEAD + b"HomeNet" + TAIL

PROMPT = b"suicide-gate: enter"                                  # 19 bytes
REFUSAL = b"suicide-gate: wrong. attempts left: 0"               # 37 bytes: Bluetooth only
LOCKED = b"suicide-gate: locked for 9s."                         # 28 bytes
ERASE = b"suicide-gate: `wipe` requires the password"            # 42 bytes: Bluetooth only
STATUS = b'SM>{"cmd":"STATUS","att_ct":0}'                       # 30 bytes
LINK = b"LXNODE/1 link tier=lora"                                # 23 bytes


@pytest.fixture
def board(monkeypatch):
    """A Marauder on COM7 behind the app's real reader. Gives the port and the manager."""
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.add_device(Device(port="COM7", firmware="marauder"))
    dm.open_connection("COM7")
    yield port, dm
    dm.close_connection("COM7")


@pytest.fixture
def doubted(monkeypatch):
    """As :func:`board`, with the air rule naming the scan COM7 runs: a gate it shows is in
    doubt, and a person can say it is not at its gate."""
    port = Recorder()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm._prints_from_air = lambda _port: ("its scan",)
    dm.add_device(Device(port="COM7", firmware="marauder"))
    dm.open_connection("COM7")
    yield port, dm
    dm.close_connection("COM7")


def prints(port: Recorder, *rows: bytes) -> None:
    """The board prints *rows*, and every line of them reaches the watch before this returns."""
    port.print(b"".join(rows).decode("latin-1"))
    assert port.wait_read_out(), "what the board printed was never read"


def named(name: bytes) -> bytes:
    return HEAD + name + TAIL


def watch(dm: DeviceManager):
    return dm._wires["COM7"].watch


@pytest.mark.parametrize("line", [PROMPT, REFUSAL, LOCKED, ERASE],
                         ids=["prompt", "refusal", "locked", "erase question"])
def test_a_gate_line_in_the_last_row_shuts_the_port_until_the_board_prints_on(board, line):
    port, dm = board
    prints(port, HOME, named(b"\n" + line))

    shut = watch(dm).gated
    prints(port, HOME)

    assert shut is True
    assert (watch(dm).gated, watch(dm).notice) == (False, LIFTED_UNTYPED.format(port="COM7"))


@pytest.mark.parametrize("line", [PROMPT, REFUSAL, LOCKED, ERASE],
                         ids=["prompt", "refusal", "locked", "erase question"])
def test_a_gate_line_in_the_middle_of_a_row_is_lifted_by_the_row_s_own_tail(board, line):
    port, dm = board

    prints(port, named(b"\n" + line + b"\n"))

    assert (watch(dm).gated, watch(dm).gatings) == (False, 1)


def test_a_gate_line_in_the_first_row_the_board_prints_shuts_the_port_too(board):
    port, dm = board

    prints(port, named(b"\n" + PROMPT))

    assert (watch(dm).gated, watch(dm).prompt) == (True, "suicide-gate: enter 31 04")


def test_a_count_of_attempts_a_name_wrote_is_shown_until_the_board_prints_on(board):
    port, dm = board

    prints(port, named(b"\n" + REFUSAL))

    assert (watch(dm).attempts_left, dm.gate("COM7").notice) == (
        0, "suicide-gate: wrong. attempts left: 0 31 04")
    prints(port, HOME)
    assert (watch(dm).attempts_left, dm.gate("COM7")) == (None, None)


@pytest.mark.parametrize("line", [STATUS, LINK], ids=["status answer", "node frame"])
def test_a_line_that_keeps_a_gate_cannot_hold_one_a_name_wrote_past_the_next_row(board, line):
    # Two names: the first writes the prompt, the second a line that does not lift a gate. The
    # second row's own head lifts it first.
    port, dm = board

    prints(port, named(b"\n" + PROMPT), named(b"\n" + line))

    assert watch(dm).gated is False


@pytest.mark.parametrize("line", [STATUS, LINK], ids=["status answer", "node frame"])
def test_a_line_that_keeps_a_gate_shuts_no_port_of_its_own(board, line):
    port, dm = board

    prints(port, named(b"\n" + line + b"\n"), named(b"\n" + line))

    assert (watch(dm).gated, watch(dm).gatings) == (False, 0)


def test_a_gate_line_inside_a_name_with_no_line_end_before_it_is_not_the_gate(board):
    port, dm = board

    prints(port, named(PROMPT), named(ERASE), named(REFUSAL))

    assert (watch(dm).gated, watch(dm).gatings) == (False, 0)


def test_the_worst_one_name_does_lasts_until_the_board_s_next_row(board):
    # Marauder's scan is not yet known here to print what other devices send, so the gate a
    # name wrote is sure, and STOP ALL leaves the board out until it prints its next row.
    port, dm = board
    engine = BroadcastEngine(dm, None)

    prints(port, named(b"\n" + PROMPT))
    while_shut = engine.plan(BroadcastVerb.STOP_ALL)
    prints(port, HOME)
    after = engine.plan(BroadcastVerb.STOP_ALL)

    assert while_shut.skipped == [("COM7", "marauder", AT_GATE)] and not while_shut.concrete
    assert [c.lines for c in after.concrete] == [("stopscan",)]


def test_the_gate_s_own_prompt_as_it_prints_it_shuts_the_port_and_nothing_after_it_lifts_it(
        board):
    # GateInput_serial.cpp:130-131: an empty line, then the prompt, each ended by println.
    port, dm = board

    prints(port, b"\r\nsuicide-gate: enter `unlock <password>` (or just the password). `wipe` "
                 b"to erase.\r\n")

    assert (watch(dm).gated, watch(dm).notice) == (True, "")


# -- after a person said the board is not at its gate ------------------------------------------

WRONG = b"suicide-gate: wrong"                                   # 19 bytes
SM = b"SM>x"


def said_not_at_gate(port: Recorder, dm: DeviceManager) -> None:
    """A name writes the prompt, a person says COM7 is not at its gate, and types a line."""
    prints(port, named(b"\n" + PROMPT))
    watch(dm).waive(watch(dm).offer()[1])
    dm.send_text("COM7", "stopscan", origin=Origin.PERSON)


@pytest.mark.parametrize("line", [WRONG, LOCKED, SM], ids=["refusal", "locked", "status"])
def test_a_name_that_writes_an_answer_in_the_last_row_makes_the_gate_real_until_the_next_row(
        doubted, line):
    # The worst one name does after the act: the app takes the gate to be real and writes
    # nothing more there, and STOP ALL leaves the board out, until it prints its next row.
    port, dm = doubted
    said_not_at_gate(port, dm)

    prints(port, HOME, named(b"\n" + line))
    shut = (watch(dm).gated, watch(dm).real, watch(dm).doubt)
    left_out = BroadcastEngine(dm, None).plan(BroadcastVerb.STOP_ALL).skipped
    prints(port, HOME)

    assert shut == (True, True, ())
    assert left_out == [("COM7", "marauder", AT_GATE)]
    assert (watch(dm).gated, watch(dm).notice) == (False, LIFTED_AFTER_LINES.format(port="COM7"))
    assert port.written() == b"stopscan\n"


@pytest.mark.parametrize("line", [WRONG, LOCKED, SM], ids=["refusal", "locked", "status"])
def test_a_name_that_writes_an_answer_first_or_in_the_middle_of_a_row_is_lifted_by_its_tail(
        doubted, line):
    port, dm = doubted
    said_not_at_gate(port, dm)

    prints(port, named(b"\n" + line + b"\n"))

    assert (watch(dm).gated, watch(dm).gatings) == (False, 2)
    assert watch(dm).notice == LIFTED_AFTER_LINES.format(port="COM7")


def test_a_name_that_writes_an_answer_with_nothing_sent_since_the_act_is_a_new_gate_in_doubt(
        doubted):
    port, dm = doubted
    prints(port, named(b"\n" + PROMPT))
    watch(dm).waive(watch(dm).offer()[1])

    prints(port, named(b"\n" + WRONG))

    assert (watch(dm).gated, watch(dm).real, watch(dm).doubt) == (True, False, ("its scan",))
    prints(port, HOME)
    assert watch(dm).notice == LIFTED_UNTYPED.format(port="COM7")


# -- a row that only holds the gate's words is ordinary output ---------------------------------

@pytest.mark.parametrize("name", [b"xsuicide-gate:y", b"suicide-gate: enter", b"xSM>y",
                                  b"xLXNODE/1"],
                         ids=["gate words", "the whole prompt", "status head", "node frame"])
def test_a_row_whose_name_holds_a_gate_s_words_lifts_the_gate_a_name_wrote(board, name):
    # A stream of fresh beacons named so would otherwise keep the port shut for as long as they
    # come, and STOP ALL would leave the board out.
    port, dm = board

    prints(port, named(b"\n" + PROMPT), named(name))

    assert watch(dm).gated is False


@pytest.mark.parametrize("line", [STATUS, LINK, b"suicide-gate: x"],
                         ids=["status answer", "node frame", "a line of the gate's"])
def test_a_line_that_keeps_a_gate_keeps_one_a_name_wrote_in_the_same_name(board, line):
    # One Bluetooth name, with line ends in it, writes the prompt and then a line that keeps a
    # gate, before any row's head can lift it.
    port, dm = board

    prints(port, named(b"\n" + PROMPT + b"\n" + line))

    assert watch(dm).gated is True
    prints(port, HOME)
    assert watch(dm).gated is False


# -- every other line the watch waits for ------------------------------------------------------

# The other prompts and refusals gate_line reads (deadman_auth.py, AUTH_PATTERNS and
# AUTH_FAIL_PATTERNS), which no gate in the kept source prints, and the gate's own refusal and
# lock at their shortest. Each fits a Wi-Fi name with a line end before it.
SHUTS = [b"SM_AUTH_REQ", b"[LOCKED] Enter password", b"DMS: password required",
         b"BOOTGATE: enter password", b"SM_AUTH_FAIL", b"BOOTGATE denied", b"DMS: wrong password",
         b"suicide-gate: wrong", b"suicide-gate:locked"]
UNLOCKS = [b"SM_AUTH_OK", b"BOOTGATE: unlocked", b"DMS: authenticated"]


@pytest.mark.parametrize("line", SHUTS, ids=[line.decode() for line in SHUTS])
def test_every_line_that_shuts_a_port_shuts_it_from_a_name_until_the_board_prints_on(
        board, line):
    port, dm = board

    prints(port, HOME, named(b"\n" + line))
    shut = (watch(dm).gated, watch(dm).gatings)
    prints(port, HOME)

    assert shut == (True, 1)
    assert (watch(dm).gated, watch(dm).notice) == (False, LIFTED_UNTYPED.format(port="COM7"))


@pytest.mark.parametrize("line", UNLOCKS, ids=[line.decode() for line in UNLOCKS])
def test_a_name_that_says_unlocked_lifts_only_a_gate_that_is_up_and_holds_the_app_s_lines(
        board, line):
    port, dm = board

    prints(port, named(b"\n" + line))
    nothing = (watch(dm).gated, watch(dm).lifted_untyped, watch(dm).gatings)
    prints(port, named(b"\n" + PROMPT + b"\n" + line))     # one Bluetooth name

    assert nothing == (False, False, 0)
    assert (watch(dm).gated, watch(dm).gatings, watch(dm).lifted_untyped) == (False, 1, True)


@pytest.mark.parametrize("line", [b"LXNODES nearby", b"xSM>y", b"x suicide-gate: y"],
                         ids=["a node's name with no slash", "status head further in",
                              "gate words further in"])
def test_a_line_that_only_looks_like_one_that_keeps_a_gate_lifts_it_in_the_same_name(
        board, line):
    port, dm = board

    prints(port, named(b"\n" + PROMPT + b"\n" + line))

    assert (watch(dm).gated, watch(dm).gatings) == (False, 1)
