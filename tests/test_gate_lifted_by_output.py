"""A Dead Man's Switch prompt lifts once the board goes on printing with nothing typed.

The gate prints its prompt once and then nothing until a line is typed (deadmans-switch
863bf3a, GateInput_serial.cpp:72-99 and :127-132, BootGate.cpp:210-221), and it runs before
the board's radios (SPEC.md:37-39). So a board that prints ordinary output after a prompt is
not waiting at it: a device nearby may have sent the prompt as a name, and the port must not
stay shut to a stop because of it.

Every line here is a line as the app's reader cuts it from what the firmware prints.
"""
from __future__ import annotations

import threading

import pytest

pytest.importorskip("flask")

from src.core.broadcast import BroadcastVerb
from src.core.cross_comm_hub import CrossCommHub
from src.core.deadman_auth import LIFTED_UNTYPED, UNLOCKED, GateWatch
from src.core.device_manager import Origin, PortGated, SendRefused, Stop
from src.core.recon.radio import RadioRefused
from src.models.device import Device
from tests.ports import identified
from tests.support.sim_gate import CONFIRM, PROMPT, wrong_line
from tests.test_web_arm import (  # noqa: F401
    KEYBOARD_UP,
    _creds,
    safety_settings,
    step,
    waits,
    ws,
)
from tests.test_web_send_gate import (  # noqa: F401
    FakeSerial,
    _macros,
    _steps,
    rig,
    settings,
    socket_handlers,
)

# Marauder's row for a beacon it has not seen, with its two bytes of beacon interval, as the
# reader cuts it at the line end of Serial.println() (WiFiScan.cpp:7582-7678, v1.20.0).
ROW = "-50 Ch: 6 aa:bb:cc:11:22:33 ESSID: HomeNet 31 04 "
# What the gate prints for SM_STATUS (GateInput_serial.cpp:152-171).
STATUS = ('SM>{"cmd":"STATUS","provisioned":true,"armed":1,"deadman":1,"max_att":2,'
          '"att_ct":0,"wipe_armed":0,"resume_count":0}')
LOCKED = "suicide-gate: locked for 3s."                     # GateInput_serial.cpp:373-377
# An LxveNode base's own line (lxvenode_main.c:105), which it prints whatever runs behind it.
LINK = "LXNODE/1 link tier=lora"

SAID = ("COM7 printed ordinary output after the Dead Man's Switch prompt, with nothing typed. A "
        "gate prints nothing until it is typed into, so COM7 is not waiting at it. A device "
        "nearby may have sent that prompt as a name.")


def at_prompt() -> GateWatch:
    watch = GateWatch("COM7")
    watch.feed(PROMPT)
    return watch


def test_ordinary_output_after_the_prompt_with_nothing_typed_lifts_the_gate_and_says_why():
    watch = at_prompt()

    watch.feed(ROW)

    assert watch.gated is False
    assert watch.notice == SAID == LIFTED_UNTYPED.format(port="COM7")
    assert (watch.prompt, watch.erase_asked, watch.attempts_left) == ("", False, None)


@pytest.mark.parametrize("line", [
    LOCKED, wrong_line(1), STATUS, LINK, "LXVENODE/1 link tier=lora", "  " + LINK, LINK.lower(),
    "  ", "",
], ids=["locked", "wrong", "status", "node frame", "node frame, long name",
        "node frame after spaces", "node frame in small letters", "spaces", "empty"])
def test_the_gate_s_own_lines_a_node_s_frame_and_blank_lines_keep_it(line):
    watch = at_prompt()

    watch.feed(line)

    assert watch.gated is True


def test_ordinary_output_after_the_erase_question_lifts_it_too():
    watch = GateWatch("COM7")
    watch.feed(CONFIRM)
    assert (watch.gated, watch.erase_asked) == (True, True)

    watch.feed(ROW)

    assert (watch.gated, watch.erase_asked, watch.notice) == (False, False, SAID)


def test_ordinary_output_after_a_refusal_lifts_it():
    # After a wrong password the gate reads the next line and prints nothing (BootGate.cpp:307
    # to 309, 212-221).
    watch = at_prompt()
    watch.feed(wrong_line(1))

    watch.feed(ROW)

    assert (watch.gated, watch.notice) == (False, SAID)


def test_a_line_after_an_unlock_is_its_answer_as_before():
    watch = at_prompt()

    assert watch.unlock("hunter2", lambda _line: watch.feed(ROW), timeout=1) == UNLOCKED

    assert (watch.gated, watch.notice) == (False, "")


def test_a_person_s_line_goes_once_the_board_printed_on_and_the_next_prompt_says_why(
        rig):  # noqa: F811
    conn = rig.open()
    rig.start()
    conn.emit(PROMPT)
    conn.emit(ROW)

    sent = rig.post("/api/command", {"port": "COM7", "command": "stopscan"})
    conn.emit(PROMPT)
    refused = rig.post("/api/command", {"port": "COM7", "command": "stopscan"})

    assert sent.status_code == 200 and conn.wire == ["stopscan\n"]
    assert refused.status_code == 409
    assert refused.get_json()["gate"]["notice"] == SAID


def test_an_armed_board_that_printed_on_after_a_prompt_takes_its_disarm_and_stop_all(
        ws, waits):  # noqa: F811
    board = ws.lxveos()
    ws.start()
    step(ws, "request")
    step(ws, "confirm", code="4242")
    board.emit(PROMPT)     # a name with a line end each side of the prompt
    board.emit(KEYBOARD_UP)
    del board.wire[:]

    disarmed = step(ws, "disarm")
    stopped = ws.post("/api/broadcast/intent", {"verb": "stop_all"})

    assert (disarmed.status_code, stopped.status_code) == (200, 200)
    assert board.wire == ["disarm\n", "evilportal stop\n", "badble stop\n", "disarm\n"]


# -- after a gate lifted with nothing typed, the app writes nothing there on its own -----------

ON_ITS_OWN = ("COM7 printed ordinary output after its Dead Man's Switch prompt, with nothing "
              "typed. In case it is at its gate after all, the app sends it nothing on its own on "
              "this connection. Nothing was sent.")


def test_ordinary_output_with_no_gate_shown_changes_nothing():
    watch = GateWatch("COM7")

    watch.feed(ROW)

    assert (watch.gated, watch.notice, watch.lifted_untyped, watch.gatings) == (
        False, "", False, 0)


def test_the_watch_says_whether_its_last_lift_came_with_nothing_typed():
    assert GateWatch("COM7").lifted_untyped is False
    untyped = at_prompt()
    untyped.feed(ROW)
    answered = at_prompt()
    answered.unlock("hunter2", lambda _line: answered.feed(ROW), timeout=1)
    told = at_prompt()
    told.feed("SM_AUTH_OK")

    assert (untyped.lifted_untyped, answered.lifted_untyped, told.lifted_untyped) == (
        True, False, True)
    answered.feed(PROMPT)
    answered.feed(ROW)
    assert answered.lifted_untyped is True


def lifted_with_nothing_typed(rig):  # noqa: F811
    """COM7, a Marauder, prints the prompt and then a row. A person then identifies it."""
    conn = rig.open()
    conn.emit(PROMPT)
    conn.emit(ROW)
    identified(rig.dm, "COM7")
    return conn


def test_the_app_s_own_line_goes_nowhere_and_a_person_s_line_and_a_stop_go(rig):  # noqa: F811
    conn = lifted_with_nothing_typed(rig)
    hub = CrossCommHub(rig.dm, rig.bus, rig.pool)

    with pytest.raises(SendRefused) as refused:
        rig.dm.send_text("COM7", "scanap", origin=Origin.AUTOMATIC)
    routed = hub._route("COM7", "scanap")
    with pytest.raises(SendRefused) as framed:
        rig.dm.send_bytes("COM7", conn, b"\x94\xc3", origin=Origin.AUTOMATIC)
    hub.close()
    assert str(refused.value) == routed == str(framed.value) == ON_ITS_OWN
    assert conn.wire == []

    rig.dm.send_text("COM7", "stopscan", origin=Origin.AUTOMATIC, stop=Stop())
    rig.dm.send_text("COM7", "scanap", origin=Origin.PERSON)
    assert conn.wire == ["stopscan\n", "scanap\n"]


# -- a step of a run a person started waits there until a person sends a line ------------------

STEPS_WAIT = ("COM7 printed ordinary output after its Dead Man's Switch prompt, with nothing "
              "typed. In case it is at its gate after all, the steps of a macro, a mission or a "
              "survey are not sent to it until you send it a line yourself. Nothing was sent.")


def test_a_step_of_a_run_waits_after_such_a_lift_until_a_person_sends_a_line(rig):  # noqa: F811
    conn = lifted_with_nothing_typed(rig)

    with pytest.raises(SendRefused) as refused:
        rig.dm.send_text("COM7", "scanap", origin=Origin.STEP)
    rig.dm.send_text("COM7", "stopscan", origin=Origin.PERSON)
    rig.dm.send_text("COM7", "scanap", origin=Origin.STEP)

    assert str(refused.value) == STEPS_WAIT
    assert conn.wire == ["stopscan\n", "scanap\n"]


def test_a_person_s_line_before_the_next_such_lift_does_not_count_after_it(rig):  # noqa: F811
    conn = lifted_with_nothing_typed(rig)
    rig.dm.send_text("COM7", "stopscan", origin=Origin.PERSON)

    conn.emit(PROMPT)
    conn.emit(ROW)

    with pytest.raises(SendRefused, match="steps of a macro"):
        rig.dm.send_text("COM7", "scanap", origin=Origin.STEP)
    assert conn.wire == ["stopscan\n"]


def test_a_stop_the_app_sent_on_its_own_is_not_a_person_s_line(rig):  # noqa: F811
    conn = lifted_with_nothing_typed(rig)
    rig.dm.send_text("COM7", "stopscan", origin=Origin.AUTOMATIC, stop=Stop())

    with pytest.raises(SendRefused, match="steps of a macro"):
        rig.dm.send_text("COM7", "scanap", origin=Origin.STEP)
    assert conn.wire == ["stopscan\n"]


def test_a_person_s_line_does_not_let_the_app_s_own_line_go(rig):  # noqa: F811
    conn = lifted_with_nothing_typed(rig)
    rig.dm.send_text("COM7", "stopscan", origin=Origin.PERSON)

    with pytest.raises(SendRefused) as refused:
        rig.dm.send_text("COM7", "scanap", origin=Origin.AUTOMATIC)

    assert str(refused.value) == ON_ITS_OWN
    assert conn.wire == ["stopscan\n"]


def test_a_step_goes_where_a_person_s_line_goes_everywhere_else(rig):  # noqa: F811
    conn = rig.open()

    rig.dm.send_text("COM7", "scanap", origin=Origin.STEP)    # a board not identified
    conn.emit(PROMPT)
    with pytest.raises(PortGated):
        rig.dm.send_text("COM7", "stopscan", origin=Origin.STEP)

    assert conn.wire == ["scanap\n"]


def test_a_macro_s_steps_wait_after_such_a_lift(rig, tmp_path, monkeypatch):  # noqa: F811
    conn = rig.open()
    conn.emit(PROMPT)
    conn.emit(ROW)
    _recorder, done = _macros(rig, tmp_path, monkeypatch, _steps("scanap", "stopscan"))
    emit, ended = rig.sio.emit, threading.Event()

    def noted(event, data=None, **kwargs):
        said = emit(event, data, **kwargs)
        if event == "macro_done":
            ended.set()
        return said
    monkeypatch.setattr(rig.sio, "emit", noted)

    assert rig.post("/api/macros/run", {"name": "Recorded", "port": "COM7"}).status_code == 202
    assert ended.wait(60), "playback did not finish"   # a limit only as a way to fail

    assert done[0]["success"] is False and STEPS_WAIT in done[0]["message"]
    assert conn.wire == []


class Survey:
    """Stands in for the Recon service: it keeps the boards the app hands it, and has nothing
    to end when the app closes."""

    def attach_boards(self, boards):
        self.boards = boards

    def cancel_all(self):
        pass

    def close(self):
        pass


def test_a_survey_s_line_waits_after_such_a_lift(rig):  # noqa: F811
    conn = lifted_with_nothing_typed(rig)
    survey = Survey()
    rig.start(recon=lambda start_thread: survey)

    with pytest.raises(RadioRefused) as refused:
        survey.boards.send("COM7", "scanap")
    rig.dm.send_text("COM7", "stopscan", origin=Origin.PERSON)
    survey.boards.send("COM7", "scanap")

    assert str(refused.value) == STEPS_WAIT
    assert conn.wire == ["stopscan\n", "scanap\n"]


def test_a_link_with_no_port_of_its_own_still_takes_the_app_s_line(rig):  # noqa: F811
    # A connection handed in that rides no serial port the app opened has no gate watch.
    link = FakeSerial("LINK1")
    link.authenticated_at = 1.0
    rig.dm.attach_connection(Device(port="LINK1", firmware="marauder"), link)
    link.connect()

    rig.dm.send_text("LINK1", "scanap", origin=Origin.AUTOMATIC)

    assert link.wire == ["scanap\n"]


def test_the_probe_on_connect_is_refused_after_such_a_lift(rig, settings):  # noqa: F811
    settings(identify=True)
    conn = rig.open()
    conn.emit(PROMPT)
    conn.emit(ROW)

    with pytest.raises(SendRefused, match="^COM7 printed ordinary output after its Dead"):
        rig.dm.identify("COM7", origin=Origin.IDENTIFY_ON_CONNECT, settle=0)

    assert conn.wire == []


def test_a_new_connection_or_an_unlock_answered_ends_it_and_a_prompt_shuts_the_port(
        rig):  # noqa: F811
    conn = lifted_with_nothing_typed(rig)
    conn.emit(PROMPT)
    with pytest.raises(PortGated):
        rig.dm.send_text("COM7", "scanap", origin=Origin.PERSON)

    rig.dm.unlock_gate("COM7", "hunter2", timeout=0, settle=0)
    conn.emit(ROW)
    identified(rig.dm, "COM7")
    rig.dm.send_text("COM7", "scanap", origin=Origin.AUTOMATIC)

    rig.dm.close_connection("COM7", owner="web")
    again = rig.open()
    identified(rig.dm, "COM7")
    rig.dm.send_text("COM7", "scanap", origin=Origin.AUTOMATIC)
    assert (conn.wire, again.wire) == (["unlock hunter2\n", "scanap\n"], ["scanap\n"])


# -- the gate's own lines are known by how they begin ------------------------------------------

@pytest.mark.parametrize("line", [
    "x suicide-gate: enter", "ESSID: suicide-gate: wrong", "xSM>{}", "x LXNODE/1 link tier=lora",
], ids=["the prompt's words", "a refusal's words", "a status answer's head", "a node frame"])
def test_a_line_that_holds_a_gate_s_words_after_its_start_is_ordinary_output_and_lifts_it(line):
    watch = at_prompt()

    watch.feed(line)

    assert (watch.gated, watch.notice) == (False, SAID)


@pytest.mark.parametrize("line", ["suicide-gate: x", "  SUICIDE-GATE : x", "SM>x", "  sm>x"],
                         ids=["the gate's head", "after blanks, in capitals", "status",
                              "status after blanks, in small letters"])
def test_a_line_that_begins_as_the_gate_s_own_keeps_it(line):
    watch = at_prompt()

    watch.feed(line)

    assert watch.gated is True


# -- only a gate that was up can be lifted -----------------------------------------------------

@pytest.mark.parametrize("line", ["SM_AUTH_OK", "BOOTGATE: unlocked", "DMS: authenticated"])
def test_a_line_that_says_unlocked_on_a_board_that_showed_no_gate_marks_nothing(line):
    watch = GateWatch("COM7")

    watch.feed(line)

    assert (watch.gated, watch.notice, watch.lifted_untyped, watch.lifted_at) == (
        False, "", False, 0.0)


def test_a_name_that_says_unlocked_does_not_make_the_app_refuse_its_own_writes(rig):  # noqa: F811
    conn = rig.open()
    conn.emit("SM_AUTH_OK")
    identified(rig.dm, "COM7")

    rig.dm.send_text("COM7", "scanap", origin=Origin.AUTOMATIC)
    rig.dm.send_text("COM7", "stopscan", origin=Origin.STEP)

    assert conn.wire == ["scanap\n", "stopscan\n"]


# -- only a person's own line to that board lets its steps go on --------------------------------

def lifted_in_the_workspace(ws):  # noqa: F811
    """COM7, a Marauder, and COM8 beside it. COM7 prints the prompt, then a row."""
    board = ws.board("COM7", "marauder")
    ws.board("COM8", "marauder")
    ws.start()
    board.emit(PROMPT)
    board.emit(ROW)
    identified(ws.dm, "COM7")
    return board


def stop_all(ws):  # noqa: F811
    return ws.post("/api/broadcast/intent", {"verb": "stop_all"})


def one_command(ws):  # noqa: F811
    return ws.post("/api/broadcast", {"command": "stopscan", "ports": ["COM7", "COM8"]})


def an_intent(ws):  # noqa: F811
    return ws.post("/api/broadcast/intent", {
        "verb": "find_aps", "signature": ws.hub.broadcast.plan(BroadcastVerb.FIND_APS).signature})


@pytest.mark.parametrize("among_others", [stop_all, one_command, an_intent],
                         ids=["STOP ALL", "a broadcast", "an intent"])
def test_a_line_that_reached_the_board_among_others_does_not_let_its_steps_go(
        ws, among_others):  # noqa: F811
    board = lifted_in_the_workspace(ws)

    assert among_others(ws).status_code == 200
    went = list(board.wire)

    with pytest.raises(SendRefused) as refused:
        ws.dm.send_text("COM7", "scanap", origin=Origin.STEP)
    assert went and board.wire == went
    assert str(refused.value) == STEPS_WAIT


def test_a_line_the_person_typed_to_that_board_lets_its_steps_go(ws):  # noqa: F811
    board = lifted_in_the_workspace(ws)

    assert ws.post("/api/command", {"port": "COM7", "command": "stopscan"}).status_code == 200
    ws.dm.send_text("COM7", "scanap", origin=Origin.STEP)

    assert board.wire == ["stopscan\n", "scanap\n"]


def test_a_line_typed_in_the_terminal_lets_its_steps_go(
        ws, socket_handlers, monkeypatch):  # noqa: F811
    board = lifted_in_the_workspace(ws)

    ws.socket(socket_handlers["send_command"], {"port": "COM7", "command": "stopscan"},
              monkeypatch)
    ws.dm.send_text("COM7", "scanap", origin=Origin.STEP)

    assert board.wire == ["stopscan\n", "scanap\n"]


def test_a_person_s_line_to_a_link_with_no_port_of_its_own_goes(rig):  # noqa: F811
    link = FakeSerial("LINK1")
    rig.dm.attach_connection(Device(port="LINK1", firmware="marauder"), link)
    link.connect()

    rig.dm.send_text("LINK1", "scanap", origin=Origin.PERSON)

    assert link.wire == ["scanap\n"]
