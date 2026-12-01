"""A person says that a board whose Dead Man's Switch prompt is in doubt is not at its gate.

A gate in doubt is one whose prompt came while the board ran something that prints what other
devices send: a name may have written it. The app writes nothing into it. One act of a person,
on that port, lifts it, with the price in front of them: at a real gate every line the app then
sends counts as a wrong password, and the gate erases the board after too many. The act answers
the gate as it stands and no other.

Every line here is a line as the app's reader cuts it from what the firmware prints.
"""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core.deadman_auth import GateWatch, NotWaived
from tests.support.sim_gate import CONFIRM, PROMPT
from tests.test_gate_in_doubt import PORTAL, Air, portal_then_prompt, stop_all, typed
from tests.test_gate_lifted_by_output import ROW
from tests.test_web_arm import PORTAL_UP, _creds, safety_settings, ws  # noqa: F401

KARMA = "the karma access point"
# What LxveOS prints of a pair a portal's visitor typed (lxveos_cli.c:1944, 3b1c401).
CREDENTIALS = "  user='alice' pass='hunter2'"


def act_words(port: str, names: str) -> str:
    return (f"{port} printed the Dead Man's Switch prompt while it was running {names}, which "
            "prints what other devices send. A device nearby may have sent that prompt as a "
            f"name. If you say {port} is not at its gate, the app sends it what you and it send "
            f"any board. If it is at its gate after all, every such line counts as a wrong "
            "password, and the gate erases the board after 2 by default, or as few as 1 wrong "
            "ones.")


ACT = act_words("COM7", PORTAL)
SURE = ("COM7 printed the Dead Man's Switch prompt while nothing it runs was known to print what "
        "other devices send, so the app takes it to be at its gate. Unlock it to use it.")
ERASE = ("COM7 is asking for its password to confirm an erase, and a line sent to it there could "
         "erase the board. The app does not take it as not at its gate. Restart the board to "
         "get its unlock prompt back.")
NOT_SHOWN = "COM7 is not waiting at a Dead Man's Switch prompt."


def offered(workspace, port="COM7"):
    """What the body of the gate on *port* offers: the words and their token, or ``None``."""
    gates = workspace.client.get("/api/safety-state").get_json()["gates"]
    return next(gate for gate in gates if gate["port"] == port)["not_at_gate"]


def say(workspace, port="COM7", **fields):
    return workspace.post("/api/device/not-at-gate", {"port": port, **fields})


# -- the watch: a token answers the gate as it stands ------------------------------------------

def in_doubt(air=None) -> GateWatch:
    watch = GateWatch("COM7", air=air or Air(PORTAL))
    watch.feed(PROMPT)
    return watch


def test_a_gate_in_doubt_offers_the_words_and_a_token_and_no_other_gate_does():
    sure = GateWatch("COM7", air=Air())
    sure.feed(PROMPT)
    asking = in_doubt()
    asking.feed(CONFIRM)

    words, token = in_doubt().offer()

    assert words == ACT
    assert isinstance(token, str) and token
    assert (GateWatch("COM7").offer(), sure.offer(), asking.offer()) == (None, None, None)


def test_the_token_of_the_gate_as_it_stands_lifts_it_once_and_writes_go_as_to_any_board():
    watch = in_doubt()
    _words, token = watch.offer()

    watch.waive(token)

    assert (watch.gated, watch.notice, watch.lifted_untyped, watch.doubt) == (
        False, "", False, ())
    with pytest.raises(NotWaived) as again:
        watch.waive(token)
    assert str(again.value) == NOT_SHOWN


def test_a_token_of_a_gate_that_lifted_and_came_back_changes_nothing():
    watch = in_doubt()
    _words, token = watch.offer()
    watch.feed(ROW)
    watch.feed(PROMPT)

    with pytest.raises(NotWaived) as refused:
        watch.waive(token)

    assert str(refused.value) == ACT
    assert watch.gated is True and watch.offer()[1] != token


def test_a_token_of_a_gate_whose_names_changed_changes_nothing():
    air = Air(PORTAL)
    watch = in_doubt(air)
    _words, token = watch.offer()
    air.names = (PORTAL, KARMA)
    watch.feed(PROMPT)

    with pytest.raises(NotWaived) as refused:
        watch.waive(token)

    assert str(refused.value) == act_words("COM7", f"{PORTAL} and {KARMA}")
    assert watch.gated is True


def test_a_token_of_another_connection_of_the_same_port_changes_nothing():
    _words, token = in_doubt().offer()
    other = in_doubt()

    with pytest.raises(NotWaived):
        other.waive(token)

    assert other.gated is True


@pytest.mark.parametrize("token", ["", "0" * 64, "é"], ids=["none", "made up", "not ascii"])
def test_a_token_the_app_did_not_give_changes_nothing(token):
    watch = in_doubt()

    with pytest.raises(NotWaived) as refused:
        watch.waive(token)

    assert (str(refused.value), watch.gated) == (ACT, True)


def test_a_sure_gate_and_an_erase_question_refuse_it_and_say_why():
    sure = GateWatch("COM7", air=Air())
    sure.feed(PROMPT)
    asking = in_doubt()
    asking.feed(CONFIRM)

    for watch, why in ((sure, SURE), (asking, ERASE), (GateWatch("COM7"), NOT_SHOWN)):
        with pytest.raises(NotWaived) as refused:
            watch.waive("")
        assert str(refused.value) == why
    assert (sure.gated, asking.gated, asking.erase_asked) == (True, True, True)


# -- the route ---------------------------------------------------------------------------------

def test_the_body_of_a_gate_in_doubt_carries_the_words_and_a_token(ws):  # noqa: F811
    portal_then_prompt(ws)
    sure = ws.lxveos("COM8")
    ws.start()
    sure.emit(PROMPT)

    act = offered(ws)
    refused = typed(ws, "evilportal stop").get_json()

    assert act["words"] == ACT and act["token"]
    assert refused["gate"]["not_at_gate"] == act
    assert offered(ws, "COM8") is None


def test_a_person_says_it_with_the_token_and_every_write_goes_to_the_board_again(
        ws):  # noqa: F811
    board = portal_then_prompt(ws, silent=True)
    ws.start()

    said = say(ws, token=offered(ws)["token"])
    sent = typed(ws, "evilportal stop")
    stopped = stop_all(ws)["results"][0]

    assert (said.status_code, said.get_json()) == (200, {"status": "not-at-gate", "port": "COM7"})
    assert ws.dm.gate("COM7") is None
    assert sent.status_code == 200
    assert (stopped["status"], stopped["written"]) == ("sent", 3)
    assert board.wire == ["evilportal stop\n", "evilportal stop\n", "badble stop\n", "disarm\n"]
    assert [(details["user"], details["port"], set(details))
            for action, details in ws.audit.records if action == "gate_not_at_gate"] == [
        ("admin", "COM7", {"ip", "user", "port"})]


@pytest.mark.parametrize("fields", [{}, {"token": 7}, {"token": "0" * 64}],
                         ids=["no token", "a number", "a token the app did not give"])
def test_a_request_without_the_token_gets_the_words_again_and_changes_nothing(
        ws, fields):  # noqa: F811
    board = portal_then_prompt(ws, silent=True)
    ws.start()

    answer = say(ws, **fields)

    assert answer.status_code == 409
    assert (answer.get_json()["error"], answer.get_json()["gate"]["not_at_gate"]) == (
        ACT, offered(ws))
    assert ws.dm.gate("COM7") is not None and board.wire == []
    assert stop_all(ws)["results"][0]["status"] == "held"
    assert not [action for action, _details in ws.audit.records if action == "gate_not_at_gate"]


def test_a_token_from_before_the_gate_lifted_and_came_back_changes_nothing(ws):  # noqa: F811
    board = portal_then_prompt(ws, silent=True)
    ws.start()
    token = offered(ws)["token"]
    board.emit(CREDENTIALS)
    board.emit(PROMPT)

    answer = say(ws, token=token)

    assert (answer.status_code, answer.get_json()["error"]) == (409, ACT)
    assert ws.dm.gate("COM7") is not None and board.wire == []


def test_a_token_from_an_earlier_connection_changes_nothing(ws):  # noqa: F811
    portal_then_prompt(ws, silent=True)
    ws.start()
    token = offered(ws)["token"]
    ws.dm.close_connection("COM7", owner="web")
    again = ws.connect("COM7")
    again.emit(PORTAL_UP)
    again.silent = True
    again.emit(PROMPT)
    del again.wire[:]

    answer = say(ws, token=token)

    assert (answer.status_code, answer.get_json()["error"]) == (409, ACT)
    assert ws.dm.gate("COM7") is not None and again.wire == []


def test_a_sure_gate_an_erase_question_and_no_gate_refuse_it_with_why(ws):  # noqa: F811
    sure = ws.lxveos()
    asking = portal_then_prompt(ws, "COM8", silent=True)
    ws.lxveos("COM9")
    ws.start()
    sure.emit(PROMPT)
    asking.emit(CONFIRM)

    answers = [say(ws, port, token="x") for port in ("COM7", "COM8", "COM9")]

    assert [(a.status_code, a.get_json()["error"]) for a in answers] == [
        (409, SURE), (409, ERASE.replace("COM7", "COM8")), (409, NOT_SHOWN.replace("COM7", "COM9"))]
    assert (ws.dm.gate("COM7").gated, ws.dm.gate("COM8").erase_asked) == (True, True)


def test_a_port_the_app_does_not_know_is_refused(ws):  # noqa: F811
    ws.start()

    answer = say(ws, "COM99", token="x")

    assert (answer.status_code, answer.get_json()["error"]) == (
        400, "Unknown/unregistered port: COM99")
