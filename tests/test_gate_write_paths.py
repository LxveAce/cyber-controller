"""Every way a write reaches a board, through its own route, at a gate in doubt, at a gate
the app is sure of, and after a gate lifted with nothing typed.

The board is an LxveOS board the app saw start its evil portal, which prints what a visitor
typed (lxveos_cli.c:1944, 3b1c401). It then prints the Dead Man's Switch prompt, so the gate is
in doubt. Sure, it ran nothing that prints what other devices send. Lifted, it printed a
visitor's pair after the prompt, with nothing typed. At a gate, in doubt or sure, nothing is
written, by any path. After such a lift a person's own act goes, to that board
or to several, the steps of what a person started wait for a line of theirs to that board, and
the app writes nothing on its own.
"""
from __future__ import annotations

import threading

import pytest

pytest.importorskip("flask")

from src.core.broadcast import BroadcastVerb
from src.core.device_manager import NOTHING_ON_ITS_OWN, STEPS_WAIT, Origin, SendRefused
from src.core.mission_runner import device_manager_sender
from src.core.recon.radio import RadioRefused
from tests.support.sim_gate import PROMPT
from tests.test_gate_in_doubt import (
    REFUSED_AT_GATE,
    REFUSED_IN_DOUBT,
    STOP_LINES,
    portal_then_prompt,
)
from tests.test_gate_lifted_by_output import Survey
from tests.test_web_arm import _creds, safety_settings, step, waits, ws  # noqa: F401
from tests.test_web_send_gate import _macros, _steps, socket_handlers  # noqa: F401

# What LxveOS prints of a pair a portal's visitor typed (lxveos_cli.c:1944, 3b1c401).
CREDENTIALS = "  user='alice' pass='hunter2'"

STATES = ["in doubt", "lifted with nothing typed", "sure"]


def board_in(ws, state):  # noqa: F811
    if state == "sure":
        board = ws.lxveos()
        board.silent = True
        board.emit(PROMPT)
        del board.wire[:]
        return board
    board = portal_then_prompt(ws, silent=True)
    if state != STATES[0]:
        board.emit(CREDENTIALS)
    return board


def typed(ws, **_):  # noqa: F811
    ws.start()
    return ws.post("/api/command", {"port": "COM7", "command": "status"}).status_code


def terminal(ws, socket_handlers, monkeypatch, **_):  # noqa: F811
    ws.start()
    said = ws.socket(socket_handlers["send_command"], {"port": "COM7", "command": "status"},
                     monkeypatch)
    return said[0][1]["line"]


def one_command(ws, **_):  # noqa: F811
    ws.start()
    return ws.post("/api/broadcast", {"command": "status", "ports": ["COM7"]}).status_code


def an_intent(ws, **_):  # noqa: F811
    ws.start()
    plan = ws.hub.broadcast.plan(BroadcastVerb.FIND_APS)
    return ws.post("/api/broadcast/intent",
                   {"verb": "find_aps", "signature": plan.signature}).status_code


def stop_all(ws, **_):  # noqa: F811
    ws.start()
    sent = ws.post("/api/broadcast/intent", {"verb": "stop_all"}).get_json()
    if "results" in sent:
        return [result["status"] for result in sent["results"]]
    # A board at a gate the app is sure of is left out of the plan: no board is ready.
    return [board["reason"] for board in sent["skipped"]]


def disarm(ws, **_):  # noqa: F811
    ws.start()
    return step(ws, "disarm").status_code


def identify(ws, **_):  # noqa: F811
    ws.start()
    return ws.post("/api/device/identify", {"port": "COM7"}).status_code


def a_mission_step(ws, **_):  # noqa: F811
    with pytest.raises(SendRefused) as refused:
        device_manager_sender(ws.dm)("COM7", "status")
    return str(refused.value)


def a_survey_line(ws, **_):  # noqa: F811
    survey = Survey()
    ws.start(recon=lambda start_thread: survey)
    with pytest.raises(RadioRefused) as refused:
        survey.boards.send("COM7", "status")
    return str(refused.value)


def a_macro(ws, monkeypatch, tmp_path, **_):  # noqa: F811
    _recorder, done = _macros(ws, tmp_path, monkeypatch, _steps("status"))
    ended, emit = threading.Event(), ws.sio.emit

    def noted(event, data=None, **kwargs):
        said = emit(event, data, **kwargs)
        if event == "macro_done":
            ended.set()
        return said
    monkeypatch.setattr(ws.sio, "emit", noted)
    started = ws.post("/api/macros/run", {"name": "Recorded", "port": "COM7"})
    if started.status_code != 202:
        return started.status_code
    assert ended.wait(60), "playback did not finish"   # a limit only as a way to fail
    return done[0]["message"]


def mesh_bytes(ws, **_):  # noqa: F811
    ws.dm.send_bytes("COM7", ws.dm.get_connection("COM7"), b"\x94\xc3", origin=Origin.PERSON)
    return "sent"


def the_app_s_own(ws, **_):  # noqa: F811
    with pytest.raises(SendRefused) as refused:
        ws.dm.send_text("COM7", "status", origin=Origin.AUTOMATIC)
    return str(refused.value)


STEPS = STEPS_WAIT.format(port="COM7")
OWN = NOTHING_ON_ITS_OWN.format(port="COM7")
AT_GATE = "waiting at its Dead Man's Switch prompt"
# What each path gives, and what reaches the board, in each state. None: the path raised.
PATHS = {
    typed: ((409, []), (200, ["status\n"]), (409, [])),
    terminal: (("[" + REFUSED_IN_DOUBT + "]", []), ("> status", ["status\n"]),
               ("[" + REFUSED_AT_GATE + "]", [])),
    one_command: ((409, []), (200, ["status\n"]), (409, [])),
    an_intent: ((409, []), (200, ["bridge on\n", "scan\n"]), (409, [])),
    stop_all: ((["held"], []), (["sent"], STOP_LINES), ([AT_GATE], [])),
    disarm: ((409, []), (200, ["disarm\n"]), (409, [])),
    identify: ((409, []), (200, ["help\n"]), (409, [])),
    a_mission_step: ((REFUSED_IN_DOUBT, []), (STEPS, []), (REFUSED_AT_GATE, [])),
    a_survey_line: ((REFUSED_IN_DOUBT, []), (STEPS, []), (REFUSED_AT_GATE, [])),
    a_macro: ((409, []), ("Send error at step 1: " + STEPS, []), (409, [])),
    mesh_bytes: ((None, []), ("sent", [b"\x94\xc3"]), (None, [])),
    the_app_s_own: ((REFUSED_IN_DOUBT, []), (OWN, []), (REFUSED_AT_GATE, [])),
}


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("path", list(PATHS), ids=[path.__name__ for path in PATHS])
def test_each_write_path_at_a_gate_in_doubt_or_sure_and_after_a_lift_with_nothing_typed(
        ws, waits, socket_handlers, monkeypatch, tmp_path, path, state):  # noqa: F811
    board = board_in(ws, state)
    gave, wire = PATHS[path][STATES.index(state)]

    try:
        said = path(ws, socket_handlers=socket_handlers, monkeypatch=monkeypatch,
                    tmp_path=tmp_path)
    except SendRefused:
        said = None

    assert (said, board.wire) == (gave, wire)
