"""A tool that finds its board itself is held by its own name, so that two of its jobs never run at
once, and by the port that a person named, so that other work stays off it. The engine holds both
as one work: one row, one key, one stop, and one end. No port is opened here.
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
from types import SimpleNamespace

import pytest

from src.core import flash_engine, tool_process
from src.core.flash_engine import FlashEngine
from src.core.port_arbitration import PortArbiter, PortUnavailable

PORT, TOOL = "COM7", "dfu (no port)"
EITHER = pytest.mark.parametrize("name", [PORT, TOOL])


class Tree:
    """A tool that the app ended and did not see gone, until *is_gone*."""

    def __init__(self) -> None:
        self.is_gone, self.closed = False, 0

    def gone(self) -> bool:
        return self.is_gone

    def close(self) -> None:
        self.closed += 1


@pytest.fixture
def engine() -> FlashEngine:
    return FlashEngine(arbiter=PortArbiter())


def both(engine: FlashEngine, work_id="w1", same_board=None):
    return engine._port_guard(PORT, "flash", work_id, same_board, also=TOOL)


def nothing_is_held(engine: FlashEngine) -> bool:
    """Whether neither the engine nor the arbiter has anything of any name, with nobody asked."""
    return not engine._busy_ports and not engine._arbiter._states


def left(engine: FlashEngine) -> Tree:
    tree = Tree()
    with both(engine):
        tool_process._work.held.append(tree)
    return tree


def test_a_job_that_runs_is_one_row_under_the_port_that_was_named(engine):
    with both(engine):
        (row,) = engine.close_work()
        assert (row["port"], row["kind"], row["id"], row["over"]) == (PORT, "flash", "w1", False)
        assert engine.active_ports() == [PORT] and not engine.held_ports()
        assert engine.stoppable_jobs() == {PORT: "w1"}
        assert engine._writing()
        assert [each["writing"] for each in engine.close_work()] == [True]
        assert engine._arbiter.is_reserved(PORT) and engine._arbiter.is_reserved(TOOL)
    assert nothing_is_held(engine)


def test_a_job_whose_tool_was_not_seen_gone_is_the_same_row(engine):
    with both(engine):
        (ran,) = engine.close_work()
        tool_process._work.held.append(Tree())
    (row,) = engine.close_work()
    assert row == ran | {"over": True}
    assert engine.held_ports() == [PORT] and not engine.active_ports()


def test_the_words_of_the_work_name_the_port_that_a_person_knows(engine):
    with both(engine):
        tool_process._work.held.append(Tree())
        assert f"ended on {PORT} has not gone yet" in engine._left_on_the_port()


ASKS: dict[str, Callable[[FlashEngine, str], object]] = {
    "is it busy": lambda engine, name: engine.is_port_busy(name),
    "its words": lambda engine, name: engine.busy_words(name, ""),
    "the running": lambda engine, name: engine.active_ports(),
    "the held": lambda engine, name: engine.held_ports(),
    "the close": lambda engine, name: engine.close_work(),
    "a stop": lambda engine, name: engine.cancel(name) != flash_engine.NOT_RUNNING,
}


@EITHER
@pytest.mark.parametrize("ask", ASKS.values(), ids=ASKS)
def test_whoever_asks_first_lets_go_of_both_names_once(engine, ask, name):
    tree = left(engine)
    ask(engine, name)
    assert tree.closed == 0 and engine._arbiter.is_reserved(PORT)
    tree.is_gone = True

    assert not ask(engine, name)

    assert tree.closed == 1 and nothing_is_held(engine)
    for each in ASKS.values():
        assert not each(engine, PORT) and not each(engine, TOOL)
    assert tree.closed == 1


@EITHER
@pytest.mark.parametrize("also", [False, True], ids=["one name", "both"])
def test_the_next_job_finds_both_names_free_once_the_tool_is_gone(engine, name, also):
    tree = left(engine)
    with pytest.raises(engine.Busy, match="has not gone yet") as taken, engine._port_guard(name):
        pytest.fail("the port was given while the tool may still write")
    assert taken.value.name == name
    tree.is_gone = True

    with both(engine) if also else engine._port_guard(name):
        assert tree.closed == 1 and len(engine.close_work()) == 1

    assert nothing_is_held(engine)


def a_link(engine, name, others):
    others.callback(engine._arbiter.reserve(name).close)


def other_work(engine, name, others):
    others.enter_context(engine._port_guard(name, "flash", "w2"))


@EITHER
@pytest.mark.parametrize("by", [a_link, other_work])
def test_a_name_that_is_taken_leaves_nothing_of_the_other(engine, name, by):
    other, asked = {PORT: TOOL, TOOL: PORT}[name], []
    with ExitStack() as others:
        by(engine, name, others)
        with pytest.raises(engine.Busy) as taken:
            with both(engine, same_board=lambda: asked.append(True)):
                pytest.fail("a taken name was given")
        assert taken.value.name == name and not asked
        assert not engine.is_port_busy(other) and not engine._arbiter.is_reserved(other)
        assert engine.is_port_busy(name)
    assert nothing_is_held(engine)


def test_the_port_is_told_first_where_both_are_taken(engine):
    with engine._port_guard(TOOL), engine._port_guard(PORT):
        with pytest.raises(engine.Busy) as taken, both(engine):
            pytest.fail("a taken name was given")
    assert taken.value.name == PORT


def test_a_second_job_of_the_tool_is_told_the_name_of_the_tool(engine):
    with both(engine):
        with pytest.raises(engine.Busy) as taken:
            with engine._port_guard("COM8", "flash", "w2", also=TOOL):
                pytest.fail("a taken name was given")
        assert taken.value.name == TOOL and not engine.is_port_busy("COM8")


def test_the_port_is_let_go_where_the_name_of_the_tool_cannot_be_reserved(engine, monkeypatch):
    reserve = engine._arbiter.reserve

    def refused(name, **how):
        if name == TOOL:
            raise PortUnavailable("No room for another port.")
        return reserve(name, **how)

    monkeypatch.setattr(engine._arbiter, "reserve", refused)
    with pytest.raises(engine.Busy, match="No room") as taken, both(engine):
        pytest.fail("a name that was refused was given")
    assert taken.value.name == TOOL and nothing_is_held(engine)


def test_a_name_is_told_as_it_was_asked_for(engine):
    with engine._port_guard(PORT):
        with pytest.raises(engine.Busy) as taken, engine._port_guard("com7"):
            pytest.fail("a taken name was given")
    assert taken.value.name == "com7"
    link = engine._arbiter.reserve(PORT)
    with pytest.raises(engine.Busy) as taken, engine._port_guard("com7"):
        pytest.fail("a taken name was given")
    assert taken.value.name == "com7"
    link.close()
    with pytest.raises(engine.Busy) as taken, engine._port_guard("COM8", also="\0"):
        pytest.fail("a name that is none was given")
    assert taken.value.name == "\0" and nothing_is_held(engine)


def test_the_board_is_looked_at_under_both_holds(engine):
    seen = []

    def same_board():
        seen.append((engine._arbiter.is_reserved(PORT), engine._arbiter.is_reserved(TOOL),
                     engine.is_port_busy(PORT), engine.is_port_busy(TOOL)))
        return False

    with pytest.raises(tool_process.PortChanged), both(engine, same_board=same_board):
        pytest.fail("the work began on another board")

    assert seen == [(True,) * 4] and nothing_is_held(engine)


@EITHER
def test_a_stop_by_either_name_reaches_the_one_work(engine, name):
    with both(engine):
        assert engine.cancel(name, "w2") == flash_engine.NOT_RUNNING
        assert not tool_process.stop_asked()
        assert engine.cancel(name, "w1") == flash_engine.ASKED and tool_process.stop_asked()
        assert engine._writing() is None
    with both(engine):
        engine._writing()
        assert engine.cancel(name) == flash_engine.NOT_MEANT
        assert not tool_process.stop_asked()


def test_the_close_asks_the_one_work_once_by_its_key(engine, caplog):
    caplog.set_level("INFO", logger=flash_engine.__name__)
    with both(engine):
        engine._writing()
        engine.stop_for_close(())
        assert not tool_process.stop_asked()
        engine.stop_for_close([row["key"] for row in engine.close_work()])
        assert tool_process.stop_asked()
    asked = [record.getMessage() for record in caplog.records if "asked to stop" in record.message]
    assert asked == [f"the flash on {PORT} was asked to stop"]


def test_the_close_stops_work_that_does_not_write_and_work_that_comes_in_after(engine):
    with both(engine):
        engine.cancel_all()
        assert tool_process.stop_asked()
    with both(engine):
        assert tool_process.stop_asked() and engine._writing() is None
    engine.let_work_in()
    with both(engine):
        engine._writing()
        engine.cancel_all()
        assert not tool_process.stop_asked()


@pytest.mark.parametrize("ask", [
    lambda engine: engine.cancel_all(),
    lambda engine: engine.stop_for_close([row["key"] for row in engine.close_work()]),
], ids=["all work", "the reviewed work"])
def test_the_one_work_is_asked_to_stop_once(engine, ask):
    asked = []
    with both(engine):
        engine._here.work.stop = SimpleNamespace(set=lambda: asked.append(True))
        ask(engine)
    assert asked == [True]


def test_a_work_that_is_told_no_names_has_the_one_of_its_port(engine):
    tree = Tree()
    tree.is_gone = True
    engine._busy_ports[PORT] = flash_engine._Work(PORT, "flash", "w1", 0, held=[tree], over=True)

    assert not engine.is_port_busy(PORT) and tree.closed == 1 and nothing_is_held(engine)


def test_a_job_that_raises_lets_go_of_both(engine):
    with pytest.raises(ZeroDivisionError), both(engine):
        raise ZeroDivisionError
    assert nothing_is_held(engine)


def test_a_job_with_one_name_is_held_as_before(engine):
    with engine._port_guard("com7", "backup", "w1"):
        (row,) = engine.close_work()
        assert row["port"] == PORT and engine.active_ports() == [PORT]
        assert not engine.is_port_busy(TOOL)
    assert nothing_is_held(engine)
