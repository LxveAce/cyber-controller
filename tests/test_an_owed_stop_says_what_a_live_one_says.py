"""A STOP ALL that waited for its port says the same of the board's answer as one that went at
once, and a broadcast's status is one of a closed set that includes ``owed``."""
from __future__ import annotations

import pytest

from src.core import broadcast
from src.core.broadcast import BroadcastEngine, BroadcastStatus, BroadcastVerb
from src.core.device_manager import Origin
from src.protocols import flipper
from tests.test_broadcast import _Bus, joined_to_the_end  # noqa: F401
from tests.test_stop_all_flipper import a_flipper
from tests.test_target_action_run import Bench

ANSWERED = flipper.STOP_ALL_PRINTED.format(
    port="COM4", meaning=flipper.stop_answer(">: ^C"),
    air=flipper.NOTHING_SENT_THAT_PRINTS_FROM_THE_AIR)


@pytest.fixture
def bench(monkeypatch):
    return Bench(monkeypatch)


def _engine(bench) -> BroadcastEngine:
    return BroadcastEngine(bench.dm, _Bus(), answer_seconds=0, prints_from_air=lambda port: ())


def test_a_live_stop_on_a_board_with_nothing_printing_from_the_air_says_so(bench):
    board = a_flipper(bench)
    board.on_write = lambda: board.prints(">: ^C")
    engine = _engine(bench)

    [result] = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)

    assert result.status is BroadcastStatus.SENT
    assert result.detail.startswith(ANSWERED)


def test_an_owed_stop_says_the_same_as_the_live_one(bench, monkeypatch, joined_to_the_end):  # noqa: F811
    board = a_flipper(bench)
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)
    engine = _engine(bench)

    with bench.dm.hold("COM4", bench.dm.bind("COM4")):
        [owed] = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)
        assert owed.status is BroadcastStatus.OWED
        board.on_write = lambda: board.prints(">: ^C")

    [stop] = bench.dm.owed_stops()
    assert (stop["state"], stop["detail"]) == ("sent", ANSWERED)


def test_every_status_a_broadcast_gives_is_one_of_the_set():
    assert {status.value for status in BroadcastStatus} == {
        "sent", "failed", "held", "unknown", "skipped", "needs-confirm", "owed",
        "already_stopping"}
