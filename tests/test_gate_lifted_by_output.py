"""A Dead Man's Switch prompt lifts once the board goes on printing with nothing typed.

The gate prints its prompt once and then nothing until a line is typed (deadmans-switch
863bf3a, GateInput_serial.cpp:72-99 and :127-132, BootGate.cpp:210-221), and it runs before
the board's radios (SPEC.md:37-39). So a board that prints ordinary output after a prompt is
not waiting at it: a device nearby may have sent the prompt as a name, and the port must not
stay shut to a stop because of it.

Every line here is a line as the app's reader cuts it from what the firmware prints.
"""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core.deadman_auth import LIFTED_UNTYPED, UNLOCKED, GateWatch
from tests.support.sim_gate import CONFIRM, PROMPT, wrong_line
from tests.test_web_arm import (  # noqa: F401
    KEYBOARD_UP,
    _creds,
    safety_settings,
    step,
    waits,
    ws,
)
from tests.test_web_send_gate import rig, settings  # noqa: F401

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
    LOCKED, wrong_line(1), STATUS, LINK, "LXVENODE/1 link tier=lora", "  ", "",
], ids=["locked", "wrong", "status", "node frame", "node frame, long name", "spaces", "empty"])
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


def test_a_person_s_line_goes_once_the_board_printed_on_and_the_next_prompt_says_why(rig):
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


def test_an_armed_board_that_printed_on_after_a_prompt_takes_its_disarm_and_stop_all(ws, waits):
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
