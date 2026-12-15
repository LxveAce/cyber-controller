"""When a connection ends, its gate card disappears. Keep an unanswered unlock in the port's
safety state across reloads and reconnects without claiming success or refusal. A firmware
reply, a fresh prompt or dismissal after inspection settles it. COM7 and COM3 use fakes. No
port opens.
"""
# ruff: noqa: F811 -- the fixtures are imported by name and taken as arguments
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("flask")

from src.core import device_manager as dm_module
from src.core.deadman_auth import MOST_WRONG
from src.models.device import Device
from tests.test_an_unlock_that_may_have_counted_stays_said import (  # noqa: F401
    _broke,
    _connect,
    _said,
    opened,
)
from tests.test_an_unlock_that_may_have_gone_says_so import _unlock
from tests.test_web_send_gate import (  # noqa: F401
    HDR,
    MARAUDER_REPLY,
    PROMPT_LINE,
    WRONG_LINE,
    FakeSerial,
    _creds,
    _quick,
    rig,
    settings,
)

PORT = "COM7"
SECRET = "correct-horse-7"
DISMISS = "/api/device/gate-unlock/dismiss"
NO_ANSWER = (
    "The password went to the Dead Man's Switch gate on {port}, and the connection ended before "
    "the board answered. The board may have taken it and started, or counted it as a wrong "
    "attempt: the app cannot tell. The gate erases the board after " + MOST_WRONG + " wrong "
    "ones. Do not type the password again yet. Connect {port} again and read what the board "
    "prints first. Its prompt again means it is still locked. If it prints nothing, check the "
    "board itself. This stays until {port} shows its prompt again, until Identify finds what "
    "the board runs, or until you dismiss it.")


def _kept(port=PORT):
    return {"port": port, "words": NO_ANSWER.format(port=port), "can_dismiss": True}


def _state(client):
    return client.get("/api/safety-state").get_json()


@pytest.fixture
def boards(rig, monkeypatch):
    """The stand-in connections COM7 gets, in order. A board prints ``reply`` in answer to every
    line, as it stood when its connection was made. No unlock waits for an answer."""
    made = SimpleNamespace(built=[], reply=[])

    def build(port, baud=115200, line_ending="\n", dtr=False):
        made.built.append(FakeSerial(port, line_ending, made.reply))
        return made.built[-1]

    monkeypatch.setattr(dm_module, "SerialConnection", build)
    rig.dm.add_device(Device(port=PORT))
    rig.start()
    _quick(rig, monkeypatch, unlock_gate={"timeout": 0, "settle": 0},
           identify={"settle": 0.05, "timeout": 0.05})
    return made


def _connects(rig, *prints):
    conn = rig.dm.open_connection(PORT, owner="web")
    for line in prints:
        conn.emit(line)
    return conn


def _unanswered(rig):
    """A person's unlock of the board at its prompt, which the board does not answer."""
    conn = _connects(rig, PROMPT_LINE)
    answer = rig.post("/api/device/gate-unlock", {"port": PORT, "password": SECRET})
    assert (answer.status_code, answer.get_json()["status"]) == (200, "no-answer")
    assert conn.wire == [f"unlock {SECRET}\n"]
    return conn


def _ended(rig):
    """Such an unlock, and then the port is closed."""
    conn = _unanswered(rig)
    rig.dm.close_connection(PORT, owner="web")
    return conn


def _loaded_again(rig):
    """A page loaded again: another signed-in client, which holds nothing of the first."""
    client = rig.app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = rig.app.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
    return client


def test_while_the_port_stays_connected_the_gate_card_says_it_and_nothing_is_kept(rig, boards):
    _unanswered(rig)

    state = _state(rig.client)

    assert state["unlocks_not_known"] == []
    assert [gate["port"] for gate in state["gates"]] == [PORT]


def test_it_stays_said_through_the_disconnect_a_page_loaded_again_and_a_reconnect(rig, boards):
    _ended(rig)

    state = _state(rig.client)
    assert state["unlocks_not_known"] == [_kept()]
    assert state["gates"] == []
    assert _state(_loaded_again(rig))["unlocks_not_known"] == [_kept()]

    _connects(rig)                                   # the board prints nothing
    assert _state(rig.client)["unlocks_not_known"] == [_kept()]
    assert _state(_loaded_again(rig))["unlocks_not_known"] == [_kept()]


def test_it_is_said_as_neither_an_unlock_that_worked_nor_one_that_was_refused(rig, boards):
    _ended(rig)

    state = _state(rig.client)

    assert [details for action, details in rig.audit.records if action == "gate_unlock"] == [
        {"ip": "127.0.0.1", "user": None, "port": PORT, "unlocked": False}]
    words = state["unlocks_not_known"][0]["words"]
    assert "may have taken it" in words and "the app cannot tell" in words
    assert "refused" not in words and "unlocked" not in words
    assert SECRET not in json.dumps(state) and SECRET not in str(rig.audit.records)


@pytest.mark.parametrize("answer", [WRONG_LINE, "ESP32 Marauder v1.9.1"],
                         ids=["refused late", "started late"])
def test_a_board_that_answered_before_the_connection_ended_leaves_nothing_said(
        rig, boards, answer):
    conn = _unanswered(rig)
    conn.emit(answer)

    rig.dm.close_connection(PORT, owner="web")

    assert _state(rig.client)["unlocks_not_known"] == []


def test_a_port_that_goes_away_under_the_connection_leaves_it_said(rig, opened, monkeypatch):
    board = _connect(rig, opened)
    _quick(rig, monkeypatch, unlock_gate={"timeout": 0})
    assert _unlock(rig, SECRET).get_json()["status"] == "no-answer"

    board.is_open = False
    until = time.monotonic() + 60                    # 60: a way to fail
    while not rig.dm.unlocks_not_known() and time.monotonic() < until:
        time.sleep(0.01)

    assert _state(rig.client)["unlocks_not_known"] == [_kept("COM3")]
    _connect(rig, opened)                            # it prints its prompt again
    assert _state(rig.client)["unlocks_not_known"] == []


def test_it_does_not_take_the_place_of_an_unlock_that_may_have_counted(rig, opened, monkeypatch):
    # Those words say more, and only the gate's own count ends them.
    _broke(rig, _connect(rig, opened))
    _connect(rig, opened)
    _quick(rig, monkeypatch, unlock_gate={"timeout": 0})
    assert _unlock(rig, SECRET).get_json()["status"] == "no-answer"

    rig.dm.close_connection("COM3", owner="web")

    assert _state(rig.client)["unlocks_not_known"] == [_said()]


def test_the_prompt_seen_again_settles_it_and_the_board_is_shown_at_its_prompt(rig, boards):
    _ended(rig)

    _connects(rig, PROMPT_LINE)

    state = _state(rig.client)
    assert state["unlocks_not_known"] == []
    assert [(gate["port"], gate["prompt"], gate["sure"]) for gate in state["gates"]] == [
        (PORT, PROMPT_LINE, True)]


def test_a_prompt_the_app_is_not_sure_of_does_not_settle_it(rig, boards):
    _ended(rig)
    rig.dm.set_air_rule(lambda port: ("a scan that prints names",))

    _connects(rig, PROMPT_LINE)

    state = _state(rig.client)
    assert [gate["sure"] for gate in state["gates"]] == [False]
    assert state["unlocks_not_known"] == [_kept()]


def test_a_board_that_answers_as_its_firmware_settles_it(rig, boards):
    _ended(rig)
    boards.reply[:] = MARAUDER_REPLY
    _connects(rig)
    assert _state(rig.client)["unlocks_not_known"] == [_kept()]

    answer = rig.post("/api/device/identify", {"port": PORT}).get_json()

    assert (answer["identified"], answer["firmware"]) == (True, "marauder")
    assert _state(rig.client)["unlocks_not_known"] == []


def test_a_person_dismisses_it_and_nothing_is_written_to_a_board(rig, boards):
    _ended(rig)
    again = _connects(rig)

    answer = rig.post(DISMISS, {"port": PORT})

    assert (answer.status_code, answer.get_json()) == (200, {"port": PORT, "dismissed": True})
    assert _state(rig.client)["unlocks_not_known"] == []
    assert again.wire == [] and boards.built[0].wire == [f"unlock {SECRET}\n"]
    assert rig.post(DISMISS, {"port": PORT}).get_json() == {"port": PORT, "dismissed": False}


def test_it_can_be_dismissed_for_a_port_that_is_no_longer_listed(rig, boards):
    _ended(rig)
    rig.dm.remove_device(PORT)

    assert rig.post(DISMISS, {"port": PORT}).get_json() == {"port": PORT, "dismissed": True}
    assert _state(rig.client)["unlocks_not_known"] == []


@pytest.mark.parametrize("body, status", [({}, 400), ({"port": 7}, 400), ({"port": "a\nb"}, 400)],
                         ids=["no port", "a number", "two lines"])
def test_a_dismissal_that_names_no_port_is_refused(rig, boards, body, status):
    _ended(rig)

    assert rig.post(DISMISS, body).status_code == status
    assert _state(rig.client)["unlocks_not_known"] == [_kept()]


def test_a_dismissal_needs_the_page_s_token_and_a_signed_in_session(rig, boards):
    _ended(rig)

    assert rig.client.post(DISMISS, json={"port": PORT}).status_code == 403
    assert rig.app.test_client().post(DISMISS, json={"port": PORT}, headers=HDR).status_code in (
        401, 403)
    assert _state(rig.client)["unlocks_not_known"] == [_kept()]


def test_an_unlock_that_may_have_counted_is_not_dismissed(rig, opened):
    # Only the gate's own count answers whether a broken write counted toward its erase.
    _broke(rig, _connect(rig, opened))

    answer = rig.post(DISMISS, {"port": "COM3"})

    assert answer.get_json() == {"port": "COM3", "dismissed": False}
    assert _state(rig.client)["unlocks_not_known"] == [_said()]
