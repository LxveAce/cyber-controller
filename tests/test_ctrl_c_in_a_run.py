"""A run of lines that holds presses of Ctrl+C.

A line of a run made only of the key is that many presses, written in one write with nothing
after them, bound to the connection the run began on. Every other line goes as a line. A press
that fails is read as a line that fails.
"""
from __future__ import annotations

import pytest
import serial

from src.core import safety
from src.core.action_resolver import send_held
from src.core.broadcast import BroadcastVerb
from src.core.deadman_auth import GateWatch
from src.core.device_manager import CTRL_C, FLIPPER_NOT_LISTENING, GATE_SETTLE_SECONDS, as_shown
from src.core.serial_handler import (
    IncompleteSerialWrite,
    WriteDisposition,
    WriteErrorCode,
    WriteReceipt,
)
from src.models.action import ActionCategory, TargetAction
from src.protocols import get_protocol_module
from tests.ports import AUTOMATIC, PERSON
from tests.support.sim_gate import Gate
from tests.test_ctrl_c_press import managed, real_connection
from tests.test_target_action_run import Bench, Board, echoed  # noqa: F401
from tests.test_web_command_records import intent_record, told
from tests.test_web_target_actions import (  # noqa: F401
    _creds,
    records,
    safety_settings,
    with_table,
    ws,
)

PRESSES = CTRL_C * 3


@pytest.fixture
def bench(monkeypatch):
    return Bench(monkeypatch)


def held(dm, port, *lines):
    """Run *lines* on *port* as a person's run, bound to the connection it has now."""
    return send_held(dm, port, dm.bind(port), lines, PERSON)


# -- what is written ---------------------------------------------------------------------------

#: What a run to a Flipper says while its DTR line is low, as a connection's opens.
NOT_HEARD = FLIPPER_NOT_LISTENING.format(port="COM-TEST")


def test_a_run_of_three_presses_is_one_write_and_goes():
    conn = real_connection()
    dm = managed(conn)

    assert held(dm, conn.port, PRESSES) == ("sent", 1, NOT_HEARD)
    assert conn._serial.written == [b"\x03\x03\x03"]


def test_a_line_and_then_a_press_go_in_that_order_the_line_with_its_line_end():
    conn = real_connection()
    dm = managed(conn, "flipper")

    assert held(dm, conn.port, "subghz rx", PRESSES) == ("sent", 2, NOT_HEARD)
    assert conn._serial.written == [b"subghz rx\r", b"\x03\x03\x03"]


def test_a_press_after_a_line_is_held_to_the_connection_the_line_went_to(bench):
    board = bench.plug()
    replacement = bench.swap_after_first_line(board)

    outcome = held(bench.dm, "COM3", "stopscan", PRESSES)

    assert outcome == ("partly", 1, (
        "1 of 2 commands went to COM3. The next was not sent: COM3 is not the connection this "
        "was started on. The rest were not sent."))
    assert (board.wire, replacement.wire) == (["stopscan"], [])


def test_the_apps_own_run_presses_nothing_on_a_board_not_identified(bench):
    board = bench.plug(known=False)

    outcome = send_held(bench.dm, "COM3", bench.dm.bind("COM3"), (PRESSES,), AUTOMATIC)

    assert outcome == ("refused", 0, (
        "COM3 has not been identified on this connection, so nothing was sent to it "
        "automatically. Press Identify for that board first."))
    assert board.wire == []


@pytest.mark.parametrize("line", [CTRL_C + "stopscan", "stopscan" + CTRL_C, CTRL_C + "\r\n",
                                  CTRL_C + "\x04", CTRL_C * 4],
                         ids=["before a word", "after a word", "with a line end",
                              "with another control byte", "four presses"])
def test_a_line_that_is_not_one_to_three_presses_alone_writes_nothing(line):
    conn = real_connection()
    dm = managed(conn)

    outcome, written, _words = held(dm, conn.port, line)

    assert (outcome, written, conn._serial.written) == ("refused", 0, [])


# -- a line the app never writes ---------------------------------------------------------------

def test_a_line_of_more_presses_than_one_write_carries_refuses_the_whole_run(bench):
    board = bench.plug()

    outcome = held(bench.dm, "COM3", "stopscan", CTRL_C * 4, "stopscan")

    assert outcome == ("refused", 0, (
        "COM3 is not sent 4 presses of Ctrl+C in one write. One write carries 1 to 3. "
        "Nothing was sent."))
    assert board.wire == []


@pytest.mark.parametrize("never", [CTRL_C * 4, "stop" + CTRL_C + "scan"],
                         ids=["four presses", "a control byte in a line"])
def test_a_transmit_does_not_start_when_the_line_meant_to_stop_it_is_never_written(
        bench, never):
    board = bench.plug(known=False)

    outcome, written, _words = held(bench.dm, "COM3", "attack -t beacon -l", never)

    assert (outcome, written, board.wire) == ("refused", 0, [])


def test_a_run_the_app_never_writes_is_refused_even_while_another_run_holds_the_port(bench):
    bench.plug()

    with bench.dm.hold("COM3", bench.dm.bind("COM3")):
        outcome = held(bench.dm, "COM3", "stopscan", CTRL_C * 4)

    assert outcome[:2] == ("refused", 0)


def test_a_line_with_a_control_character_in_it_is_refused_and_nothing_goes(bench):
    board = bench.plug()

    outcome = held(bench.dm, "COM3", "stop" + CTRL_C + "scan", "stopscan")

    assert outcome == ("refused", 0, (
        "COM3 is not sent a command that holds a control character. Nothing was sent."))
    assert board.wire == []


def test_a_line_the_app_never_writes_is_not_handed_to_the_manager(bench, monkeypatch):
    bench.plug()
    asked = []
    for name in ("send_text", "send_interrupt"):
        monkeypatch.setattr(bench.dm, name, lambda *args, **kwargs: asked.append(args))

    for line in ("stop" + CTRL_C + "scan", CTRL_C * 4):
        assert held(bench.dm, "COM3", line)[0] == "refused"

    assert asked == []


def test_a_line_end_at_the_end_of_a_line_is_still_the_serial_layer_s_to_take():
    conn = real_connection()
    dm = managed(conn, "marauder")

    assert held(dm, conn.port, "stopscan\r\n") == ("sent", 1, "")
    assert conn._serial.written == [b"stopscan\n"]


def test_a_write_that_fails_with_the_error_of_a_bad_line_is_still_not_known(bench):
    board = bench.plug()
    board.fails(1, ValueError("the port could not take it"))

    assert held(bench.dm, "COM3", "stopscan") == ("unknown", 0, (
        "The app cannot tell whether command 1 of 1 reached COM3: the port could not take it. "
        "Nothing after it was sent."))


# -- a board the app has not identified is given time to answer --------------------------------

class SilentGate(Board):
    """A board at its Dead Man's Switch gate whose prompt went by before the port opened. It
    takes a press the way it takes a line, as bytes typed at it. What it prints in answer is
    read when the app next waits for the board (``paced``), and not before: no clock runs."""

    def __init__(self, port: str, gate: Gate) -> None:
        super().__init__(port)
        self.gate = gate
        gate.power_on(0.0)
        self.unread: list[str] = []

    def _put(self, written: str | bytes) -> None:
        super()._put(written)
        typed = written if isinstance(written, bytes) else (written + self.line_ending).encode()
        self.unread += [printed.line for printed in self.gate.write(typed, 0.0)]

    def answer(self) -> None:
        unread, self.unread = self.unread, []
        for line in unread:
            self.prints(line)


@pytest.fixture
def paced(monkeypatch) -> list[float]:
    """How long each wait for a gate to show asked for. A wait lets every ``SilentGate`` print
    its answer, and no time passes."""
    asked: list[float] = []
    gates: list[SilentGate] = []
    real = SilentGate.__init__

    def kept(gate, *args) -> None:
        real(gate, *args)
        gates.append(gate)

    def wait_for_prompt(watch, timeout: float) -> bool:
        asked.append(timeout)
        for gate in gates:
            gate.answer()
        return watch.gated

    monkeypatch.setattr(SilentGate, "__init__", kept)
    monkeypatch.setattr(GateWatch, "wait_for_prompt", wait_for_prompt)
    return asked


def test_a_press_after_a_line_waits_for_a_silent_gate_and_is_refused_once_it_answered(
        bench, paced):
    board = bench.plug(board=SilentGate("COM3", Gate("hunter2", attempts_before=3)), known=False)

    outcome = held(bench.dm, "COM3", "stopscan", PRESSES)

    assert outcome == ("partly", 1, (
        "1 of 2 commands went to COM3. The next was not sent: COM3 is waiting at its Dead Man's "
        "Switch prompt. Unlock the board first. The rest were not sent."))
    assert paced == [GATE_SETTLE_SECONDS]
    assert board.wire == ["stopscan"]
    assert (board.gate.attempts_spent, board.gate.erased) == (1, False)


def test_a_line_after_a_press_waits_as_after_a_line(bench, paced):
    board = bench.plug(known=False)

    assert held(bench.dm, "COM3", PRESSES, "stopscan") == ("sent", 2, "")
    assert paced == [GATE_SETTLE_SECONDS]
    assert board.wire == [b"\x03\x03\x03", "stopscan"]


def test_a_persons_press_alone_goes_to_a_board_not_identified_as_their_line_does(bench, paced):
    board = bench.plug(known=False)

    assert held(bench.dm, "COM3", "stopscan") == ("sent", 1, "")
    assert held(bench.dm, "COM3", PRESSES) == ("sent", 1, "")
    assert board.wire == ["stopscan", b"\x03\x03\x03"]
    assert paced == []


def test_nothing_is_written_after_a_press_that_is_refused(bench):
    board = bench.plug()
    replacement = bench.swap_after_first_line(board)

    outcome = held(bench.dm, "COM3", "stopscan", PRESSES, "stopscan")

    assert outcome == ("partly", 1, (
        "1 of 3 commands went to COM3. The next was not sent: COM3 is not the connection this "
        "was started on. The rest were not sent."))
    assert (board.wire, replacement.wire) == (["stopscan"], [])


# -- what a failed press is read as ------------------------------------------------------------

def not_written() -> IncompleteSerialWrite:
    """How the serial layer fails a write of three presses when the port took none of them."""
    return IncompleteSerialWrite(WriteReceipt(
        WriteDisposition.DEFINITELY_NOT_WRITTEN, 3, 0, WriteErrorCode.ZERO_WRITE))


def flush_failed() -> IncompleteSerialWrite:
    """The port took the three presses and only the flush after them failed."""
    return IncompleteSerialWrite(WriteReceipt(
        WriteDisposition.DELIVERY_UNCERTAIN, 3, 3, WriteErrorCode.FLUSH_ERROR))


def timed_out() -> serial.SerialTimeoutException:
    """pyserial's own write timed out."""
    error = serial.SerialTimeoutException("Write timeout")
    error.receipt = WriteReceipt(WriteDisposition.DELIVERY_UNCERTAIN, 3,
                                 safe_error_code=WriteErrorCode.WRITE_ERROR)
    return error


FAILURES = {
    "nothing written": (not_written, (
        "refused", 0, "Serial write did not complete (serial_zero_write)")),
    "the flush failed": (flush_failed, (
        "unknown", 0, "The app cannot tell whether command 1 of 1 reached COM3: Serial write "
        "did not complete (serial_flush_error). Nothing after it was sent.")),
    "the write timed out": (timed_out, (
        "unknown", 0, "The app cannot tell whether command 1 of 1 reached COM3: Write timeout. "
        "Nothing after it was sent.")),
}


@pytest.mark.parametrize("case", FAILURES)
def test_a_press_whose_write_fails_is_read_as_a_line_that_fails(bench, case):
    failure, expected = FAILURES[case]
    board = bench.plug()
    board.fails(1, failure())

    assert held(bench.dm, "COM3", PRESSES) == expected
    board.fails(2, failure())
    assert held(bench.dm, "COM3", "stopscan") == expected


# -- what a record and an event of the run hold ------------------------------------------------

def test_a_target_action_of_presses_is_recorded_as_it_is_sent_and_told_by_the_key_s_name(
        ws, monkeypatch):  # noqa: F811
    with_table(monkeypatch, TargetAction("Stop", PRESSES, "Stop what runs",
                                         ActionCategory.UTILITY, pre_commands=["stopscan"]))
    conn = ws.board()
    conn.write_bytes = conn.wire.append
    ws.start()
    heard = told(ws.bus)

    answer = ws.post("/api/targets/action", {"target": ws.found(), "port": "COM7",
                                             "action": "Stop", "lines": ["stopscan", PRESSES]})

    assert answer.status_code == 200
    assert conn.wire == ["stopscan\n", b"\x03\x03\x03"]
    [record] = records(ws)
    [executed] = [payload for topic, payload in heard if topic == "action.executed"]
    assert (record["command"], "secret_removed" in record) == (f"stopscan ; {PRESSES}", False)
    assert executed["detail"] == "stopscan ; Ctrl+C Ctrl+C Ctrl+C"


@pytest.mark.parametrize("last, outcome, detail", [
    (None, "sent", "stopscan ; Ctrl+C Ctrl+C Ctrl+C ; stopscan"),
    (not_written, "partly", "stopscan ; Ctrl+C Ctrl+C Ctrl+C"),
    (flush_failed, "unknown", "stopscan ; Ctrl+C Ctrl+C Ctrl+C")],
    ids=["every line went", "the last was not written", "the last may have gone"])
def test_the_event_of_a_run_names_each_press_it_sent_as_the_key(bench, monkeypatch, last,
                                                                outcome, detail):
    bench.with_table(monkeypatch, TargetAction(
        "Stop", "stopscan", "Stop what runs", ActionCategory.UTILITY,
        pre_commands=["stopscan", PRESSES]))
    board = bench.plug()
    if last:
        board.fails(3, last())
    executed = bench.told("action.executed")

    run = bench.run("Stop", ("stopscan", PRESSES, "stopscan"))

    assert run.outcome == outcome
    assert [event["detail"] for event in executed] == [detail]


def test_an_intent_of_presses_is_recorded_and_told_with_the_key_as_it_is_sent(
        ws, monkeypatch):  # noqa: F811
    monkeypatch.setitem(get_protocol_module("marauder").BROADCAST_CAPABILITIES,
                        BroadcastVerb.FIND_APS, ((), PRESSES))
    conn = ws.board()
    conn.write_bytes = conn.wire.append
    ws.start()
    heard = told(ws.bus)

    answer, record = intent_record(ws, "find_aps")

    assert answer.status_code == 200
    assert conn.wire == [b"\x03\x03\x03"]
    [executed] = [payload for topic, payload in heard if topic == "action.executed"]
    assert (record["command"], "secret_removed" in record) == (as_shown(PRESSES), False)
    assert executed["command"] == as_shown(PRESSES) == "Ctrl+C Ctrl+C Ctrl+C"


# -- what a person is asked ---------------------------------------------------------------------

STOP = TargetAction("Stop", PRESSES, "Stop what runs", ActionCategory.ATTACK,
                    pre_commands=["stopscan"])
SHOWN = "stopscan ; Ctrl+C Ctrl+C Ctrl+C"


def test_a_person_consents_to_a_press_named_as_the_key(bench, monkeypatch):
    bench.with_table(monkeypatch, STOP)
    board = bench.plug()

    run = bench.run("Stop", ("stopscan", PRESSES), confirmed=False)

    assert (run.outcome, run.danger, run.lines) == ("needs_confirm", "lab-only",
                                                    ("stopscan", PRESSES))
    assert run.reason == safety.lab_only_warning_text(SHOWN, "lab-only")
    assert board.wire == []


def test_the_list_and_the_question_of_the_workspace_name_a_press_as_the_key(
        ws, monkeypatch):  # noqa: F811
    with_table(monkeypatch, STOP)
    conn = ws.board()
    ws.start()
    key = ws.found()
    words = safety.lab_only_warning_text(SHOWN, "lab-only")

    [board] = ws.actions(key).get_json()["boards"]
    asked = ws.post("/api/targets/action", {"target": key, "port": "COM7", "action": "Stop",
                                            "lines": ["stopscan", PRESSES]})

    [action] = board["actions"]
    assert (action["danger"], action["label"], action["lines"]) == (
        "lab-only", words, ["stopscan", PRESSES])
    assert asked.status_code == 403
    assert asked.get_json() == {"needs_confirm": True, "danger": "lab-only", "label": words,
                                "error": "This action transmits. Confirm authorized use to "
                                         "run it."}
    assert conn.wire == []


# -- what the activity log shows ---------------------------------------------------------------

@pytest.mark.parametrize("line, shown", [
    (CTRL_C, "Ctrl+C"), (PRESSES, "Ctrl+C Ctrl+C Ctrl+C"), ("stopscan", "stopscan"),
    ("", ""), (CTRL_C + "stopscan", CTRL_C + "stopscan")])
def test_a_line_of_presses_is_shown_as_the_key_once_a_press(line, shown):
    assert as_shown(line) == shown


def test_the_activity_log_shows_the_key_of_a_run_not_the_byte(bench, echoed):  # noqa: F811
    bench.plug("COM8")

    assert held(bench.dm, "COM8", "stopscan", PRESSES) == ("sent", 2, "")

    assert echoed == [("route", "[COM8] > stopscan"),
                      ("route", "[COM8] > Ctrl+C Ctrl+C Ctrl+C")]
