"""A broken unlock write can remove the gate panel while the attempt may still count. Keep
the warning across reconnects and repeated prompts until that board accepts an unlock,
refuses it with a count or asks about erasure. Silence, node output and forged lines settle
nothing. COM3 and LPT1 use fakes. No port opens.
"""
# ruff: noqa: F811 -- the fixtures are imported by name and taken as arguments
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core import serial_handler
from src.core.deadman_auth import MOST_WRONG
from src.core.device_manager import RELAY_GATE
from src.models.device import Device
from src.ui.web.app import GATE_NOT_KNOWN
from tests.support.sim_gate import CONFIRM
from tests.test_an_unlock_that_may_have_gone_says_so import _prints, _takes_then_fails, _unlock
from tests.test_gate_lines_from_a_name import ERASE, HOME, named
from tests.test_identify_flipper import Recorder
from tests.test_web_send_gate import (  # noqa: F401
    PROMPT_LINE,
    WRONG_LINE,
    _creds,
    _quick,
    rig,
    settings,
)


def _state(rig):
    return rig.client.get("/api/safety-state").get_json()


def _said(port="COM3"):
    return {"port": port, "words": GATE_NOT_KNOWN.format(port=port, most=MOST_WRONG)}


@pytest.fixture
def opened(rig, monkeypatch):
    """Each stand-in port the app's real serial connections open, in order. An unlock waits for
    its answer as long as a test can fail in."""
    made: list[Recorder] = []

    def build(*_args, **_kwargs):
        made.append(Recorder())
        return made[-1]

    monkeypatch.setattr(serial_handler.serial, "Serial", build)
    _quick(rig, monkeypatch, unlock_gate={"timeout": 60, "settle": 0})   # 60: a way to fail
    rig.start()
    yield made
    for device in rig.dm.list_devices():
        rig.dm.close_connection(device.port)


def _connect(rig, opened, port="COM3", firmware=""):
    """Connect *port* and have its board print the gate's prompt. Gives the stand-in port."""
    if all(device.port != port for device in rig.dm.list_devices()):
        rig.dm.add_device(Device(port=port, firmware=firmware))
    rig.dm.open_connection(port, owner="web")
    board = opened[-1]
    _prints(board, PROMPT_LINE + "\r\n")
    assert rig.dm.gate(port) is not None
    return board


def _broke(rig, board, port="COM3"):
    """A person's unlock whose write broke after the port took it."""
    board.write = _takes_then_fails(board, OSError("transport lost after write"))
    assert _unlock(rig, "guess", port).status_code == 502


def _refuses(board):
    board.answer = lambda _payload: board.print(WRONG_LINE + "\r\n" + PROMPT_LINE + "\r\n")


def _prompts_again(board):
    board.answer = lambda _payload: board.print(PROMPT_LINE + "\r\n")


def _takes(board):
    board.answer = lambda _payload: board.print("ESP32 Marauder v1.20.0\r\n")


def _asks_to_erase(board):
    board.answer = lambda _payload: board.print(CONFIRM + "\r\n")


def test_after_an_unlock_that_broke_the_safety_state_says_it_may_have_counted(rig, opened):
    board = _connect(rig, opened)

    _broke(rig, board)

    state = _state(rig)
    assert state.get("unlocks_not_known") == [_said()]
    assert state["gates"] == []


def test_it_stays_while_the_port_is_closed_connected_again_and_at_its_prompt(rig, opened):
    _broke(rig, _connect(rig, opened))

    rig.dm.close_connection("COM3", owner="web")
    assert _state(rig)["unlocks_not_known"] == [_said()]
    assert _state(rig)["unlocks_not_known"] == [_said()]

    _connect(rig, opened)
    state = _state(rig)
    assert [gate["port"] for gate in state["gates"]] == ["COM3"]
    assert state["unlocks_not_known"] == [_said()]


@pytest.mark.parametrize("answers,status", [(_refuses, "refused"), (_takes, "unlocked"),
                                            (_asks_to_erase, "erase-asked")],
                         ids=["refused with its count", "taken", "erase question"])
def test_an_unlock_the_board_answers_ends_it(rig, opened, answers, status):
    _broke(rig, _connect(rig, opened))
    board = _connect(rig, opened)
    answers(board)

    assert _unlock(rig, "hunter2").get_json()["status"] == status

    assert _state(rig)["unlocks_not_known"] == []


def test_a_refusal_with_no_count_leaves_it(rig, opened):
    # The prompt again is a refusal, but it does not say how many attempts are left, so a person
    # still cannot tell whether the one before counted.
    _broke(rig, _connect(rig, opened))
    board = _connect(rig, opened)
    _prompts_again(board)

    body = _unlock(rig, "hunter2").get_json()

    assert (body["status"], body["gate"]["attempts_left"]) == ("refused", None)
    assert _state(rig)["unlocks_not_known"] == [_said()]


def test_an_unlock_with_no_answer_leaves_it(rig, opened, monkeypatch):
    _broke(rig, _connect(rig, opened))
    _connect(rig, opened)
    _quick(rig, monkeypatch, unlock_gate={"timeout": 0})

    assert _unlock(rig, "hunter2").get_json()["status"] == "no-answer"

    assert _state(rig)["unlocks_not_known"] == [_said()]


def test_a_node_ports_printed_answer_leaves_it(rig, opened):
    _broke(rig, _connect(rig, opened, firmware="lxvenode"))
    board = _connect(rig, opened)
    _takes(board)

    body = _unlock(rig, "hunter2").get_json()

    assert body["status"] == "not-sure"
    assert body["gate"]["why"] == RELAY_GATE.format(port="COM3")
    assert _state(rig)["unlocks_not_known"] == [_said()]


REFUSAL = b"suicide-gate: wrong. attempts left: 0"
UNLOCK_LINE = b"BOOTGATE: unlocked"


@pytest.mark.parametrize("end", [b"\n", b"\r\n", b"\r"], ids=["LF", "CRLF", "CR"])
@pytest.mark.parametrize("place", [0, 1, 2], ids=["first", "middle", "last"])
@pytest.mark.parametrize("line", [REFUSAL, UNLOCK_LINE, ERASE],
                         ids=["refusal", "unlocked", "erase question"])
def test_a_gate_line_a_name_prints_leaves_it(rig, opened, line, place, end):
    _broke(rig, _connect(rig, opened))
    board = _connect(rig, opened)
    rows = [HOME, HOME, HOME]
    rows[place] = named(end + line)

    _prints(board, b"".join(rows).decode("latin-1"))

    assert _state(rig)["unlocks_not_known"] == [_said()]


def test_one_ports_answer_does_not_end_the_others(rig, opened):
    _broke(rig, _connect(rig, opened, "COM3"), "COM3")
    _broke(rig, _connect(rig, opened, "LPT1"), "LPT1")
    assert _state(rig)["unlocks_not_known"] == [_said("COM3"), _said("LPT1")]

    _refuses(_connect(rig, opened, "COM3"))
    assert _unlock(rig, "hunter2", "COM3").get_json()["status"] == "refused"
    assert _state(rig)["unlocks_not_known"] == [_said("LPT1")]

    _takes(_connect(rig, opened, "LPT1"))
    assert _unlock(rig, "hunter2", "LPT1").get_json()["status"] == "unlocked"
    assert _state(rig)["unlocks_not_known"] == []


def _closed(board, wire):
    board.is_open = False


def _takes_none(board, wire):
    board.write = lambda payload: 0


def _takes_three(board, wire):
    def write(payload):
        wire.extend(payload[:3])
        return 3
    board.write = write


def _flush_fails(board, wire):
    def write(payload):
        wire.extend(payload)
        return len(payload)

    def flush():
        raise OSError("flush broke")
    board.write, board.flush = write, flush


def _raises(kind, taken):
    def breaks(board, wire):
        def write(payload):
            wire.extend(payload[:taken])
            raise kind("transport broke")
        board.write = write
    return breaks


LINE = b"unlock guess\n"
# A reader can notice a closed port first and put the connection in its error state. Leave that
# state unspecified for this case.
FAILED_WRITES = {
    "port closed before the write": (_closed, b"", 500, None),
    "the port takes none": (_takes_none, b"", 500, True),
    "the port takes three bytes": (_takes_three, LINE[:3], 502, True),
    "flush fails after all": (_flush_fails, LINE, 502, True),
    "OSError after none": (_raises(OSError, 0), b"", 502, True),
    "OSError after three bytes": (_raises(OSError, 3), LINE[:3], 502, True),
    "OSError after all": (_raises(OSError, len(LINE)), LINE, 502, True),
    "ValueError after none": (_raises(ValueError, 0), b"", 502, True),
    "ValueError after three bytes": (_raises(ValueError, 3), LINE[:3], 502, True),
    "ValueError after all": (_raises(ValueError, len(LINE)), LINE, 502, True),
}
MAY_HAVE_COUNTED = (
    "The password may have reached the Dead Man's Switch gate on COM3, and the gate may have "
    "counted it as a wrong attempt. The write began and then failed, so the app cannot tell. "
    "The gate erases the board after " + MOST_WRONG + " wrong ones. Do not type the password "
    "again yet. The connection to COM3 failed with the write, and the app shows no gate for "
    "COM3 until it is connected again. Connect COM3 again and read what the board prints first: "
    "its prompt again, or the attempts it has left. If it prints nothing, check the board "
    "itself before you try again.")


@pytest.mark.parametrize("failure", list(FAILED_WRITES))
def test_each_failed_write_leaves_the_connection_its_words_describe(rig, opened, failure):
    breaks, wire_held, status, broken = FAILED_WRITES[failure]
    board = _connect(rig, opened)
    wire = bytearray()
    breaks(board, wire)

    response = _unlock(rig, "guess")

    assert (response.status_code, bytes(wire)) == (status, wire_held)
    conn = rig.dm.get_connection("COM3")
    if broken:
        assert (conn.state.name, conn.is_connected) == ("ERROR", False)
        assert _state(rig)["gates"] == []
    if status == 502:
        assert response.get_json() == {"status": "unknown", "error": MAY_HAVE_COUNTED}
        assert _state(rig)["unlocks_not_known"] == [{"port": "COM3", "words": MAY_HAVE_COUNTED}]


@pytest.mark.parametrize("kind", [OSError, ValueError])
def test_a_transport_that_raises_before_it_took_a_byte_is_still_said_to_have_maybe_counted(
        rig, opened, kind):
    # The fake took no bytes, but the exception gives the serial layer no count. The attempt may
    # have counted.
    board = _connect(rig, opened)
    _raises(kind, 0)(board, bytearray())

    response = _unlock(rig, "guess")

    assert board.written() == b""
    assert (response.status_code, response.get_json()) == (
        502, {"status": "unknown", "error": MAY_HAVE_COUNTED})
    assert [details["not_known"] for action, details in rig.audit.records
            if action == "gate_unlock"] == [True]


ANSWER_NOT_READ = (
    "The password went to the Dead Man's Switch gate on COM3, and the gate counted it if it was "
    "wrong. The app failed before it read the gate's answer, so it cannot tell whether the gate "
    "took the password. The gate erases the board after " + MOST_WRONG + " wrong ones. Do not "
    "type the password again yet. Read what the board on COM3 printed after it first: its prompt "
    "again, or the attempts it has left. If it printed nothing, check the board itself before "
    "you try again.")


@pytest.mark.parametrize("kind", [RuntimeError, ValueError])
def test_a_line_that_went_whole_and_an_answer_the_app_failed_to_read_are_said_so(
        rig, opened, monkeypatch, kind):
    # Waiting for a reply can fail on a live connection. Only the later refusal with a count
    # resolves the warning.
    board = _connect(rig, opened)
    changed = rig.dm.gate("COM3")._changed
    wait_for, broke = changed.wait_for, []

    def breaks_once(*args, **kwargs):
        if not broke:
            broke.append(True)
            raise kind("the wait for the answer broke")
        return wait_for(*args, **kwargs)

    monkeypatch.setattr(changed, "wait_for", breaks_once)

    response = _unlock(rig, "guess")

    assert (response.status_code, response.get_json()) == (
        502, {"status": "unknown", "error": ANSWER_NOT_READ})
    assert board.written() == b"unlock guess\n"
    conn = rig.dm.get_connection("COM3")
    assert (conn.state.name, conn.is_connected) == ("CONNECTED", True)
    state = _state(rig)
    assert [gate["port"] for gate in state["gates"]] == ["COM3"]
    assert state["unlocks_not_known"] == [{"port": "COM3", "words": ANSWER_NOT_READ}]
    assert [details for action, details in rig.audit.records if action == "gate_unlock"] == [
        {"ip": "127.0.0.1", "user": None, "port": "COM3", "not_known": True}]

    _refuses(board)
    assert _unlock(rig, "hunter2").get_json()["status"] == "refused"
    assert _state(rig)["unlocks_not_known"] == []


NO_BYTE_SENT = ("No byte of the password was sent to COM3. Check the connection, then try "
                "again.")


@pytest.mark.parametrize("failure", ["port closed before the write", "the port takes none"])
def test_a_password_of_which_no_byte_went_is_said_so(rig, opened, failure):
    board = _connect(rig, opened)
    FAILED_WRITES[failure][0](board, bytearray())

    response = _unlock(rig, "guess")

    assert (response.status_code, response.get_json()) == (500, {"error": NO_BYTE_SENT})
    assert board.written() == b""
    assert [action for action, _details in rig.audit.records] == []
    assert _state(rig)["unlocks_not_known"] == []


GATE = {"port": "COM3", "prompt": PROMPT_LINE, "notice": "", "attempts_left": None,
        "erase_asked": False, "sure": True, "why": ""}
NOT_SHOWING = "COM3 is not waiting at a Dead Man's Switch prompt."
ORDINARY = {
    "right": (["ESP32 Marauder v1.9.1"], True,
              200, {"status": "unlocked", "unlocked": True, "gate": None}, True),
    "wrong": ([WRONG_LINE, PROMPT_LINE], True,
              200, {"status": "refused", "unlocked": False,
                    "gate": {**GATE, "notice": WRONG_LINE, "attempts_left": 1}}, False),
    "no answer": ([], True, 200, {"status": "no-answer", "unlocked": False, "gate": GATE}, False),
    "erase question": ([CONFIRM], True,
                       200, {"status": "erase-asked", "unlocked": False,
                             "gate": {**GATE, "notice": CONFIRM, "erase_asked": True}}, False),
    "gate not showing": ([], False, 409, {"error": NOT_SHOWING}, None),
}


@pytest.mark.parametrize("case", list(ORDINARY))
def test_an_ordinary_unlock_is_as_before_and_leaves_nothing_said(rig, monkeypatch, case):
    reply, at_prompt, status, body, unlocked = ORDINARY[case]
    conn = rig.open("COM3", firmware="", reply=reply)
    rig.start()
    if at_prompt:
        conn.emit(PROMPT_LINE)
    _quick(rig, monkeypatch, unlock_gate={"timeout": 0, "settle": 0})

    response = _unlock(rig, "probe")

    assert (response.status_code, response.get_json()) == (status, body)
    records = [details for action, details in rig.audit.records if action == "gate_unlock"]
    assert records == ([] if unlocked is None else
                       [{"ip": "127.0.0.1", "user": None, "port": "COM3", "unlocked": unlocked}])
    assert conn.wire == ([] if unlocked is None else ["unlock probe\n"])
    assert _state(rig)["unlocks_not_known"] == []


def test_a_node_ports_ordinary_answer_is_as_before_and_leaves_nothing_said(rig, opened):
    board = _connect(rig, opened, firmware="lxvenode")
    _takes(board)

    response = _unlock(rig, "probe")

    assert (response.status_code, response.get_json()) == (200, {
        "status": "not-sure", "unlocked": False,
        "gate": {"port": "COM3", "prompt": PROMPT_LINE, "notice": "ESP32 Marauder v1.20.0",
                 "attempts_left": None, "erase_asked": False, "sure": False,
                 "why": RELAY_GATE.format(port="COM3"), "relay": True}})
    assert [details for action, details in rig.audit.records if action == "gate_unlock"] == [
        {"ip": "127.0.0.1", "user": None, "port": "COM3", "unlocked": False}]
    assert board.written() == b"unlock probe\n"
    assert _state(rig)["unlocks_not_known"] == []
