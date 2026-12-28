"""Both confirmed and possible gates refuse all writes. Only a prompt attributable to the
board on the current link confirms a gate. An unreadable line, a link change or a board that
prints outside input leaves doubt. The Dashboard and 409 responses must preserve that
distinction. COM7 and COM8 are fakes.
"""
# ruff: noqa: F811 -- the fixtures are imported by name and taken as arguments
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from tests.support.sim_gate import CONFIRM
from tests.test_web_broadcast_intents import send, shown, ws  # noqa: F401
from tests.test_web_send_gate import PROMPT_LINE, _creds, rig, settings  # noqa: F401
from tests.test_web_target_actions import clock, safety_settings  # noqa: F401

SECRET = "correct-horse-7"
AT_PROMPT = "{port} is waiting at its Dead Man's Switch prompt."
POSSIBLE = ("{port} may be at its Dead Man's Switch gate. The app has not seen a prompt there "
            "that it can be sure of, so it cannot tell.")
MASK_WHY = ("A line from {port} could not be read safely. The app cannot tell whether this board "
            "is at its Dead Man's Switch prompt. Disconnect and connect again to start fresh.")
LINK_WHY = ("{port} has not shown a new Dead Man's Switch prompt since the link changed. Wait for "
            "the board's next output. Disconnect and connect again if it stays silent.")
MASK_REFUSED = (
    "A line from {port} could not be read safely. The app cannot tell whether this board is at "
    "its Dead Man's Switch prompt. Nothing was sent. Disconnect and connect again to start "
    "fresh.")
LINK_REFUSED = (
    "{port} has not shown a new Dead Man's Switch prompt since the link changed. Nothing was "
    "sent. Wait for the board's next output. Disconnect and connect again if it stays silent.")


def _line_not_read(dm, conn, port):
    conn.emit(PROMPT_LINE)
    dm.gate(port).mask_failed()


def _link_changed(dm, conn, port):
    conn.emit(PROMPT_LINE)
    dm.gate(port).link_changed()


def _prints_what_others_send(dm, conn, port):
    dm.set_air_rule(lambda asked: ("a scan that prints names",) if asked == port else ())
    conn.emit(PROMPT_LINE)


#: Each way a gate is only possible, and what the gate's card is told of it, where that is fixed.
POSSIBLE_GATES = {"a line not read": (_line_not_read, MASK_WHY),
                  "the link changed": (_link_changed, LINK_WHY),
                  "prints what others send": (_prints_what_others_send, None)}
#: Fields a request might carry to get a line past a gate. None does.
PAST = [{}, {"confirm": True}, {"consent": True},
        {"confirm": True, "force": True, "override": True, "bypass": True, "send_anyway": True}]


def _device_words(known, to_do):
    return f"{known} Nothing was sent to any device. {to_do}"


def _broadcast(rig, ports, **fields):
    return rig.post("/api/broadcast", {"ports": ports, "command": "scanap", **fields})


def test_a_broadcast_stopped_at_a_prompt_says_a_prompt(rig):
    conn = rig.open("COM7")
    rig.start()
    conn.emit(PROMPT_LINE)

    answer = _broadcast(rig, ["COM7"])

    assert answer.status_code == 409
    body = answer.get_json()
    assert body["error"] == _device_words(AT_PROMPT.format(port="COM7"),
                                          "Unlock it or leave it out.")
    assert (body["gates"][0]["sure"], body["gates"][0]["why"]) == (True, "")
    assert conn.wire == []


@pytest.mark.parametrize("how", list(POSSIBLE_GATES))
def test_a_broadcast_stopped_at_a_possible_gate_says_so_and_never_a_prompt(rig, how):
    make, why = POSSIBLE_GATES[how]
    conn = rig.open("COM7")
    rig.start()
    make(rig.dm, conn, "COM7")

    answer = _broadcast(rig, ["COM7"])

    assert answer.status_code == 409
    body = answer.get_json()
    assert body["error"] == _device_words(POSSIBLE.format(port="COM7"),
                                          "Leave it out, or check the board itself.")
    assert "waiting at its Dead Man's Switch prompt" not in body["error"]
    assert (body["gated"], body["ports"]) == (True, ["COM7"])
    assert body["gates"][0]["sure"] is False and body["gates"][0]["why"]
    assert why is None or body["gates"][0]["why"] == why.format(port="COM7")
    assert conn.wire == []


def test_a_broadcast_stopped_at_a_board_asking_before_an_erase_says_that(rig):
    # An unlock is refused there too: the password would erase the board.
    conn = rig.open("COM7")
    rig.start()
    conn.emit(PROMPT_LINE)
    conn.emit(CONFIRM)

    body = _broadcast(rig, ["COM7"]).get_json()

    assert body["error"] == _device_words(
        "COM7 is asking for its password to confirm an erase.",
        "Restart the board to get its unlock prompt back, or leave it out.")
    assert (body["gates"][0]["erase_asked"], body["gates"][0]["sure"]) == (True, True)
    assert conn.wire == []


def test_a_broadcast_names_each_board_for_what_the_app_knows_of_its_gate(rig):
    com7, com8 = rig.open("COM7"), rig.open("COM8")
    rig.start()
    com7.emit(PROMPT_LINE)
    _link_changed(rig.dm, com8, "COM8")

    body = _broadcast(rig, ["COM7", "COM8"]).get_json()

    assert body["error"] == (
        AT_PROMPT.format(port="COM7") + " " + POSSIBLE.format(port="COM8")
        + " Nothing was sent to any device. Unlock COM7 or leave it out. Leave COM8 out, or "
        "check the board itself.")
    assert [gate["sure"] for gate in body["gates"]] == [True, False]
    assert (com7.wire, com8.wire) == ([], [])


@pytest.mark.parametrize("past", PAST, ids=[", ".join(fields) or "nothing" for fields in PAST])
@pytest.mark.parametrize("how", ["a prompt", *POSSIBLE_GATES])
def test_no_field_gets_a_broadcast_past_a_gate(rig, how, past):
    com7, com8 = rig.open("COM7"), rig.open("COM8")
    rig.start()
    if how == "a prompt":
        com8.emit(PROMPT_LINE)
    else:
        POSSIBLE_GATES[how][0](rig.dm, com8, "COM8")

    answer = _broadcast(rig, ["COM7", "COM8"], **past)

    assert (answer.status_code, answer.get_json()["gated"]) == (409, True)
    assert (com7.wire, com8.wire) == ([], [])


def _board_words(known, to_do):
    return f"{known} Nothing was sent to any board. {to_do}"


@pytest.mark.parametrize("how", list(POSSIBLE_GATES))
def test_an_intent_stopped_at_a_possible_gate_says_so_and_never_a_prompt(ws, how):
    com7, com8 = ws.board("COM7"), ws.board("COM8")
    ws.start()
    POSSIBLE_GATES[how][0](ws.dm, com8, "COM8")

    answer = send(ws, "find_aps", signature=shown(ws, "find_aps"))

    assert answer.status_code == 409
    body = answer.get_json()
    assert body["error"] == _board_words(POSSIBLE.format(port="COM8"),
                                         "Leave it out, or check the board itself.")
    assert (body["gated"], body["ports"]) == (True, ["COM8"])
    assert [gate["sure"] for gate in body["gates"]] == [False]
    assert (com7.wire, com8.wire) == ([], [])


def test_an_intent_names_each_board_for_what_the_app_knows_of_its_gate(ws):
    com7, com8 = ws.board("COM7"), ws.board("COM8")
    ws.start()
    com7.emit(PROMPT_LINE)
    _line_not_read(ws.dm, com8, "COM8")

    body = send(ws, "find_aps", signature=shown(ws, "find_aps")).get_json()

    assert body["error"] == (
        AT_PROMPT.format(port="COM7") + " " + POSSIBLE.format(port="COM8")
        + " Nothing was sent to any board. Unlock COM7 or leave it out. Leave COM8 out, or "
        "check the board itself.")
    assert [gate["sure"] for gate in body["gates"]] == [True, False]
    assert (com7.wire, com8.wire) == ([], [])


@pytest.mark.parametrize("past", PAST, ids=[", ".join(fields) or "nothing" for fields in PAST])
@pytest.mark.parametrize("how", ["a prompt", *POSSIBLE_GATES])
def test_no_field_gets_an_intent_past_a_gate(ws, how, past):
    com7, com8 = ws.board("COM7"), ws.board("COM8")
    ws.start()
    if how == "a prompt":
        com8.emit(PROMPT_LINE)
    else:
        POSSIBLE_GATES[how][0](ws.dm, com8, "COM8")

    answer = send(ws, "find_aps", signature=shown(ws, "find_aps"), **past)

    assert (answer.status_code, answer.get_json()["gated"]) == (409, True)
    assert (com7.wire, com8.wire) == ([], [])


@pytest.mark.parametrize("make, refused, why", [(_line_not_read, MASK_REFUSED, MASK_WHY),
                                                (_link_changed, LINK_REFUSED, LINK_WHY)],
                         ids=["a line not read", "the link changed"])
def test_a_typed_command_and_the_dashboard_say_what_the_app_knows_of_a_possible_gate(
        rig, make, refused, why):
    conn = rig.open("COM7")
    rig.start()
    make(rig.dm, conn, "COM7")

    typed = rig.post("/api/command", {"port": "COM7", "command": "scanap", "confirm": True})
    shown_gate = rig.client.get("/api/safety-state").get_json()["gates"][0]

    assert (typed.status_code, typed.get_json()["error"]) == (409, refused.format(port="COM7"))
    assert (shown_gate["port"], shown_gate["sure"], shown_gate["why"]) == (
        "COM7", False, why.format(port="COM7"))
    assert typed.get_json()["gate"] == shown_gate
    assert conn.wire == []


def test_a_typed_command_and_the_dashboard_say_a_prompt_for_a_prompt(rig):
    conn = rig.open("COM7")
    rig.start()
    conn.emit(PROMPT_LINE)

    typed = rig.post("/api/command", {"port": "COM7", "command": "scanap"})
    shown_gate = rig.client.get("/api/safety-state").get_json()["gates"][0]

    assert (typed.status_code, typed.get_json()["error"]) == (
        409, "COM7 is waiting at its Dead Man's Switch prompt. Nothing was sent. Unlock the "
             "board first.")
    assert (shown_gate["sure"], shown_gate["why"]) == (True, "")
    assert conn.wire == []


@pytest.mark.parametrize("make, refused", [(_line_not_read, MASK_REFUSED),
                                           (_link_changed, LINK_REFUSED)],
                         ids=["a line not read", "the link changed"])
def test_an_unlock_goes_to_no_gate_the_app_has_read_no_prompt_of(rig, make, refused):
    conn = rig.open("COM7")
    rig.start()
    make(rig.dm, conn, "COM7")

    answer = rig.post("/api/device/gate-unlock",
                      {"port": "COM7", "password": SECRET, "confirm": True, "force": True,
                       "reviewed": rig.dm.gate_standing("COM7")})

    assert (answer.status_code, answer.get_json()) == (409, {"error": refused.format(port="COM7")})
    assert conn.wire == []
    assert SECRET not in answer.get_data(as_text=True) and SECRET not in str(rig.audit.records)
