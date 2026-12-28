"""The manager owns unlock state per port so a result from any caller reaches the web route.
Only the same board's acceptance, refusal with a count or erase question can settle an
uncertain write. Silence, a repeated prompt, another port, node output or a forged line
cannot. COM3 and COM9 are fake ports.
"""
# ruff: noqa: F811 -- the fixtures are imported by name and taken as arguments
from __future__ import annotations

import threading

import pytest

pytest.importorskip("flask")

from src.core.device_manager import UnlockMayHaveCounted, UnlockNotKnown
from tests.test_an_unlock_that_may_have_counted_stays_said import (  # noqa: F401
    _asks_to_erase,
    _broke,
    _connect,
    _prompts_again,
    _refuses,
    _said,
    _state,
    _takes,
    opened,
)
from tests.test_an_unlock_that_may_have_gone_says_so import (
    _interrupted,
    _prints,
    _takes_then_fails,
    _unlock,
)
from tests.test_gate_lines_from_a_name import ERASE, HOME, named
from tests.test_web_send_gate import (  # noqa: F401
    PROMPT_LINE,
    WRONG_LINE,
    _creds,
    _quick,
    rig,
    settings,
)


def _broke_here(rig, board, port="COM3"):
    """An unlock made through the manager, not the web route, whose write broke after the port
    took it."""
    board.write = _takes_then_fails(board, OSError("transport lost after write"))
    with pytest.raises(UnlockMayHaveCounted):
        rig.dm.unlock_gate(port, "guess")


def test_an_unlock_made_outside_the_web_route_that_broke_is_said(rig, opened):
    _broke_here(rig, _connect(rig, opened))

    assert _state(rig)["unlocks_not_known"] == [_said()]


def test_an_unlock_made_outside_the_web_route_that_the_board_answers_ends_the_words(rig, opened):
    _broke(rig, _connect(rig, opened))
    _takes(_connect(rig, opened))

    assert rig.dm.unlock_gate("COM3", "hunter2") == "unlocked"

    assert _state(rig)["unlocks_not_known"] == []


def _answered(answers, status):
    """A later unlock of COM3, on a new connection at its prompt, that the board answers so."""
    def event(rig, opened):
        board = _connect(rig, opened)
        answers(board)
        assert rig.dm.unlock_gate("COM3", "hunter2") == status
    return event


def _no_answer(rig, opened):
    _connect(rig, opened)
    assert rig.dm.unlock_gate("COM3", "hunter2", timeout=0) is None


def _broke_again(rig, opened):
    _broke_here(rig, _connect(rig, opened))


def _closed_and_connected_again(rig, opened):
    rig.dm.close_connection("COM3", owner="web")
    assert rig.dm.unlocks_not_known() == {"COM3": UnlockNotKnown.WRITE_BROKE}
    _connect(rig, opened)


def _another_ports_answer(rig, opened):
    _takes(_connect(rig, opened, "COM9"))
    assert rig.dm.unlock_gate("COM9", "hunter2") == "unlocked"


def _lines_in_a_name(rig, opened):
    board = _connect(rig, opened)
    for line in (b"suicide-gate: wrong. attempts left: 0", b"BOOTGATE: unlocked", ERASE):
        for place in range(3):
            rows = [HOME, HOME, HOME]
            rows[place] = named(b"\r\n" + line)
            _prints(board, b"".join(rows).decode("latin-1"))


# Each event after an unlock of COM3 that broke, the firmware the port was named with, and
# whether the event ends what is kept for COM3.
EVENTS = {
    "the board takes a later unlock": (_answered(_takes, "unlocked"), "", True),
    "the board asks to confirm an erase": (_answered(_asks_to_erase, "erase-asked"), "", True),
    "the board refuses with its count": (_answered(_refuses, "refused"), "", True),
    "the prompt again with no count": (_answered(_prompts_again, "refused"), "", False),
    "no answer": (_no_answer, "", False),
    "a node port's printed answer": (_answered(_takes, "not-sure"), "lxvenode", False),
    "a second unlock that broke after a new connection": (_broke_again, "", False),
    "the port closed, then connected again at its prompt": (
        _closed_and_connected_again, "", False),
    "another port's answer": (_another_ports_answer, "", False),
    "gate lines in a nearby name": (_lines_in_a_name, "", False),
}


@pytest.mark.parametrize("event", list(EVENTS))
def test_what_ends_what_the_manager_keeps_for_a_port(rig, opened, event):
    happens, firmware, ends = EVENTS[event]
    _broke_here(rig, _connect(rig, opened, firmware=firmware))
    assert rig.dm.unlocks_not_known() == {"COM3": UnlockNotKnown.WRITE_BROKE}

    happens(rig, opened)

    assert rig.dm.unlocks_not_known() == ({} if ends else {"COM3": UnlockNotKnown.WRITE_BROKE})


def test_the_manager_says_how_an_unlock_broke(rig, opened):
    board = _connect(rig, opened)
    failure = OSError("transport lost after write")
    board.write = _takes_then_fails(board, failure)

    with pytest.raises(UnlockMayHaveCounted) as raised:
        rig.dm.unlock_gate("COM3", "guess")

    assert raised.value.how is UnlockNotKnown.WRITE_BROKE
    assert raised.value.__cause__ is failure
    assert "guess" not in str(raised.value)


def _at_its_prompt(rig, monkeypatch):
    """A board at its prompt on COM3 behind a stand-in connection, which refuses every line it is
    sent with its count of attempts left, and prints its prompt again."""
    conn = rig.open("COM3", firmware="", reply=[WRONG_LINE, PROMPT_LINE])
    rig.start()
    conn.emit(PROMPT_LINE)
    _quick(rig, monkeypatch, unlock_gate={"timeout": 60, "settle": 0})   # 60: a way to fail
    return conn


def _in_a_thread(work):
    """Run *work* on a thread of its own. Gives the thread and what *work* came to."""
    came_to: dict = {}

    def run():
        try:
            came_to["told"] = work()
        except UnlockMayHaveCounted as broke:
            came_to["broke"] = broke.how
    return threading.Thread(target=run), came_to


def test_an_earlier_unlocks_answer_never_ends_what_a_later_one_came_to(rig, monkeypatch):
    # Pause the earlier request after its reply but before it records the outcome. The later
    # write fails in that gap.
    conn = _at_its_prompt(rig, monkeypatch)
    answered, release = threading.Event(), threading.Event()
    gate = rig.dm.gate

    def held_after_the_answer(port):
        if threading.current_thread() is earlier:
            answered.set()
            assert release.wait(60)
        return gate(port)

    monkeypatch.setattr(rig.dm, "gate", held_after_the_answer)
    earlier, came_to = _in_a_thread(lambda: rig.dm.unlock_gate("COM3", "first"))
    earlier.start()
    try:
        assert answered.wait(60)
        monkeypatch.setattr(conn, "write", _interrupted(conn))
        with pytest.raises(UnlockMayHaveCounted):
            rig.dm.unlock_gate("COM3", "second")
    finally:
        release.set()
        earlier.join(60)

    assert came_to == {"told": "refused"}
    assert conn.wire == ["unlock first\n", "unlock second\n"]
    assert rig.dm.unlocks_not_known() == {"COM3": UnlockNotKnown.WRITE_BROKE}


def test_an_unlock_takes_its_place_where_its_line_is_written_not_where_it_is_asked_for(
        rig, monkeypatch):
    # Request order differs from write order. The earlier request writes last and fails.
    conn = _at_its_prompt(rig, monkeypatch)
    watch = rig.dm.gate("COM3")
    asked, release = threading.Event(), threading.Event()
    unlock = watch.unlock

    def held_before_its_turn(*args):
        if threading.current_thread() is earlier:
            asked.set()
            assert release.wait(60)
        return unlock(*args)

    monkeypatch.setattr(watch, "unlock", held_before_its_turn)
    earlier, came_to = _in_a_thread(lambda: rig.dm.unlock_gate("COM3", "first"))
    earlier.start()
    try:
        assert asked.wait(60)
        assert rig.dm.unlock_gate("COM3", "second") == "refused"
        monkeypatch.setattr(conn, "write", _interrupted(conn))
    finally:
        release.set()
        earlier.join(60)

    assert came_to == {"broke": UnlockNotKnown.WRITE_BROKE}
    assert conn.wire == ["unlock second\n", "unlock first\n"]
    assert rig.dm.unlocks_not_known() == {"COM3": UnlockNotKnown.WRITE_BROKE}


def test_the_order_holds_across_a_new_connection_of_the_port(rig, opened):
    board = _connect(rig, opened)
    assert rig.dm.unlock_gate("COM3", "first", timeout=0) is None
    _broke_here(rig, board)
    _takes(_connect(rig, opened))

    assert rig.dm.unlock_gate("COM3", "third") == "unlocked"

    assert rig.dm.unlocks_not_known() == {}


def test_a_request_held_after_its_write_broke_does_not_bring_back_words_a_later_unlock_ended(
        rig, opened, monkeypatch):
    _connect(rig, opened)
    opened[-1].write = _takes_then_fails(opened[-1], OSError("transport lost after write"))
    recorded, release = threading.Event(), threading.Event()
    record = rig.audit.record

    def held_at_its_record(action, details):
        if details.get("not_known") is True:
            recorded.set()
            assert release.wait(60)
        record(action, details)

    monkeypatch.setattr(rig.audit, "record", held_at_its_record)

    def broken_request():
        with rig.app.test_client() as client:
            with client.session_transaction() as session:
                session.update(authenticated=True, csrf="tok",
                               cred_gen=rig.app.extensions["cc_web_credentials"].generation)
            return client.post("/api/device/gate-unlock",
                               json={"port": "COM3", "password": "first",
                                     "reviewed": rig.dm.gate_standing("COM3")},
                               headers={"X-CSRF-Token": "tok"}).status_code

    earlier, came_to = _in_a_thread(broken_request)
    earlier.start()
    try:
        assert recorded.wait(60)
        _takes(_connect(rig, opened))
        assert _unlock(rig, "second").get_json()["status"] == "unlocked"
    finally:
        release.set()
        earlier.join(60)

    assert came_to == {"told": 502}
    assert _state(rig)["unlocks_not_known"] == []
