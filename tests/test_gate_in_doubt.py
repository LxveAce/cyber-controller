"""A Dead Man's Switch prompt read while the board runs something that prints what other
devices send is in doubt.

A board at its gate runs nothing on the air: the gate runs before the radios (deadmans-switch
863bf3a, SPEC.md:37-39). A running evil portal prints what its visitors typed. So when the
prompt comes from a board the app saw start such a thing, a name may have written it.

Every line here is a line as the app's reader cuts it from what the firmware prints.
"""
from __future__ import annotations

import threading

import pytest

pytest.importorskip("flask")

from src.core.deadman_auth import GateWatch
from tests.support.sim_gate import CONFIRM, PROMPT, wrong_line
from tests.test_gate_lifted_by_output import ROW
from tests.test_web_arm import (  # noqa: F401
    PORTAL_UP,
    _creds,
    safety_settings,
    waits,
    ws,
)

PORTAL = "the evil portal"


class Air:
    """The air rule of a port, handed in: what it names now, and the ports it was asked about."""

    def __init__(self, *names: str) -> None:
        self.names = names
        self.asked: list[str] = []

    def __call__(self, port: str) -> tuple[str, ...]:
        self.asked.append(port)
        return self.names


@pytest.mark.parametrize("line", [PROMPT, wrong_line(1), CONFIRM],
                         ids=["prompt", "refusal", "erase question"])
def test_a_gate_read_while_the_air_rule_names_something_is_not_sure(line):
    air = Air(PORTAL)
    watch = GateWatch("COM7", air=air)

    watch.feed(line)

    assert (watch.gated, watch.sure, watch.doubt) == (True, False, (PORTAL,))
    assert air.asked == ["COM7"]


def test_a_gate_read_while_the_air_rule_names_nothing_is_sure():
    watch = GateWatch("COM7", air=Air())

    watch.feed(PROMPT)

    assert (watch.gated, watch.sure, watch.doubt) == (True, True, ())


def test_with_no_air_rule_ready_the_watch_takes_nothing_known_and_is_sure():
    watch = GateWatch("COM7")

    watch.feed(PROMPT)

    assert (watch.gated, watch.sure, watch.doubt) == (True, True, ())


def test_a_later_prompt_asks_again_and_a_line_that_is_not_the_gate_asks_nothing():
    air = Air(PORTAL)
    watch = GateWatch("COM7", air=air)
    watch.feed(PROMPT)
    air.names = ()

    watch.feed("SM>{}")
    assert watch.doubt == (PORTAL,) and air.asked == ["COM7"]
    watch.feed(PROMPT)
    assert (watch.sure, watch.doubt) == (True, ())
    air.names = (PORTAL,)
    watch.feed(wrong_line(1))
    assert (watch.sure, watch.doubt) == (False, (PORTAL,))


def test_a_lifted_gate_keeps_no_doubt():
    watch = GateWatch("COM7", air=Air(PORTAL))
    watch.feed(PROMPT)

    watch.feed(ROW)

    assert (watch.gated, watch.sure, watch.doubt) == (False, True, ())


def test_a_board_seen_running_its_portal_shows_a_prompt_in_doubt(ws):
    board = ws.lxveos()
    other = ws.lxveos("COM8")
    ws.start()
    board.emit(PORTAL_UP)

    board.emit(PROMPT)
    other.emit(PROMPT)

    assert (ws.dm.gate("COM7").sure, ws.dm.gate("COM7").doubt) == (False, (PORTAL,))
    assert (ws.dm.gate("COM8").sure, ws.dm.gate("COM8").doubt) == (True, ())


def test_the_watch_does_not_wait_for_the_registry_to_ask_the_air_rule(ws):
    board = ws.lxveos()
    ws.start()
    board.emit(PORTAL_UP)
    fed = threading.Thread(target=ws.dm._wires["COM7"].watch.feed, args=(PROMPT,))

    with ws.dm._lock:
        fed.start()
        fed.join(60)   # a limit only as a way to fail: the feed takes no lock of the registry
        assert not fed.is_alive(), "the prompt waited for the registry"

    assert ws.dm.gate("COM7").doubt == (PORTAL,)
