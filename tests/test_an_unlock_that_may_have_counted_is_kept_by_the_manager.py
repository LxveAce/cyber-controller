"""The manager owns unlock state per port so a result from any caller reaches the web route.
Only the same board's acceptance, refusal with a count or erase question can settle an
uncertain write. Silence, a repeated prompt, another port, node output or a forged line
cannot. COM3 and COM9 are fake ports.
"""
# ruff: noqa: F811 -- the fixtures are imported by name and taken as arguments
from __future__ import annotations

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
from tests.test_an_unlock_that_may_have_gone_says_so import _prints, _takes_then_fails
from tests.test_gate_lines_from_a_name import ERASE, HOME, named
from tests.test_web_send_gate import _creds, rig, settings  # noqa: F401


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

