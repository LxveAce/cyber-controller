from __future__ import annotations

import pytest

from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.device_manager import NotIdentified, Origin, SendRefused
from src.ui.web.broadcast_api import _sent, reached, recorded
from tests.ports import identified
from tests.support.sim_gate import PROMPT
from tests.test_broadcast import _Bus
from tests.test_target_action_run import Bench, Board


class ChoiceBoard(Board):
    def set_dtr(self, value):
        self.dtr = value


@pytest.fixture
def bench(monkeypatch):
    return Bench(monkeypatch)


def test_stop_uses_choice_at_dispatch_not_the_older_plan(bench):
    board = bench.plug("TEST_PORT", "marauder", board=ChoiceBoard("TEST_PORT"), known=False)
    engine = BroadcastEngine(bench.dm, _Bus())
    plan = engine.plan(BroadcastVerb.STOP_ALL)
    bench.dm.set_firmware("TEST_PORT", "ghost-esp", forced=True)

    result, = engine.dispatch(plan, origin=Origin.BROADCAST)

    assert result.status == "sent"
    assert result.firmware == "ghost-esp" and result.command == "stop"
    assert "unverified" in result.detail
    assert "cannot tell whether" in result.detail
    assert board.wire == ["stop"]
    assert _sent(plan, [result])["results"][0]["lines"] == ["stop"]
    assert reached(plan.concrete[0], result) == ("stop",)
    assert recorded(plan.concrete[0], result)["command"] == ("stop",)


def test_stop_of_a_proved_name_chosen_by_hand_does_not_call_it_unverified(bench):
    board = bench.plug("TEST_PORT", "marauder", board=ChoiceBoard("TEST_PORT"), known=True)
    bench.dm.set_firmware("TEST_PORT", "marauder", forced=True)
    engine = BroadcastEngine(bench.dm, _Bus())

    result, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.BROADCAST)

    assert result.status == "sent" and board.wire == ["stopscan"]
    assert "chosen by you" in result.detail
    assert "unverified" not in result.detail


def test_stop_reports_a_name_the_app_gave_between_lines(bench, monkeypatch):
    board = bench.plug("TEST_PORT", "lxveos", board=ChoiceBoard("TEST_PORT"), known=False)
    bench.dm.set_firmware("TEST_PORT", "lxveos", forced=True)
    engine = BroadcastEngine(bench.dm, _Bus())
    plan = engine.plan(BroadcastVerb.STOP_ALL)
    original = bench.dm.wait_for_answer

    def change_after_first(binding):
        assert bench.dm.set_firmware("TEST_PORT", "ghost-esp", forced=False)
        return original(binding)

    monkeypatch.setattr(bench.dm, "wait_for_answer", change_after_first)
    result, = engine.dispatch(plan, origin=Origin.BROADCAST)

    assert board.wire == ["evilportal stop"]
    assert result.status == "failed" and result.written == 1 and result.of == 3
    assert "choice changed" in result.detail
    assert "may still be transmitting" in result.detail


def test_stop_cuts_later_lines_when_choice_flag_changes_but_name_stays(bench, monkeypatch):
    board = bench.plug("TEST_PORT", "lxveos", board=ChoiceBoard("TEST_PORT"), known=False)
    bench.dm.set_firmware("TEST_PORT", "lxveos", forced=True)
    engine = BroadcastEngine(bench.dm, _Bus())
    original = bench.dm.wait_for_answer

    def release_choice_after_first(binding):
        bench.dm.set_firmware("TEST_PORT", "lxveos", forced=False)
        return original(binding)

    monkeypatch.setattr(bench.dm, "wait_for_answer", release_choice_after_first)
    result, = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.BROADCAST)

    assert board.wire == ["evilportal stop"]
    assert result.status == "failed" and result.written == 1 and result.of == 3
    assert "may still be transmitting" in result.detail


def test_clear_before_dispatch_skips_with_continuing_transmission_warning(bench):
    board = bench.plug("TEST_PORT", "marauder", board=ChoiceBoard("TEST_PORT"), known=False)
    engine = BroadcastEngine(bench.dm, _Bus())
    plan = engine.plan(BroadcastVerb.STOP_ALL)
    bench.dm.set_firmware("TEST_PORT", "", forced=False)

    result, = engine.dispatch(plan, origin=Origin.BROADCAST)

    assert result.status == "skipped"
    assert "STOP ALL sent this board nothing" in result.detail
    assert "may still be transmitting" in result.detail
    assert board.wire == []


def test_removed_record_before_stop_selection_reports_nothing_sent(bench, monkeypatch):
    board = bench.plug("TEST_PORT", "marauder", board=ChoiceBoard("TEST_PORT"), known=False)
    engine = BroadcastEngine(bench.dm, _Bus())
    plan = engine.plan(BroadcastVerb.STOP_ALL)
    original = bench.dm.stop_selection

    def removed_first(port):
        bench.dm.remove_device(port, gone=True)
        return original(port)

    monkeypatch.setattr(bench.dm, "stop_selection", removed_first)
    result, = engine.dispatch(plan, origin=Origin.BROADCAST)

    assert result.status == "skipped"
    assert "STOP ALL sent this board nothing" in result.detail
    assert "may still be transmitting" in result.detail
    assert result.written == 0 and result.of == 0 and result.lines == ()
    assert "Nothing was sent" in result.detail
    assert board.wire == []


@pytest.mark.parametrize("forced", [False, True])
@pytest.mark.parametrize("proven", [False, True])
def test_choice_and_banner_have_equal_write_admission(bench, forced, proven):
    board = bench.plug("TEST_PORT", "marauder", board=ChoiceBoard("TEST_PORT"), known=False)
    if forced:
        bench.dm.set_firmware("TEST_PORT", "marauder", forced=True)
    if proven:
        identified(bench.dm, "TEST_PORT")

    results = {}
    for origin in Origin:
        try:
            bench.dm.send_text("TEST_PORT", "help", origin=origin)
        except (NotIdentified, SendRefused) as refusal:
            results[origin] = type(refusal).__name__
        else:
            results[origin] = "sent"

    assert results == {
        Origin.PERSON: "sent",
        Origin.STEP: "sent",
        Origin.BROADCAST: "sent",
        Origin.AUTOMATIC: "sent" if proven else "NotIdentified",
        Origin.IDENTIFY_ON_CONNECT: "SendRefused",
    }
    assert len(board.wire) == (4 if proven else 3)


def test_chosen_board_at_a_gate_gets_no_stop_and_a_warning(bench):
    board = bench.plug("TEST_PORT", "marauder", board=ChoiceBoard("TEST_PORT"), known=False)
    bench.dm.set_firmware("TEST_PORT", "marauder", forced=True)
    board.prints(PROMPT)
    plan = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.STOP_ALL)

    assert plan.concrete == [] and board.wire == []
    assert "waiting at its Dead Man's Switch prompt" in plan.skipped[0][2]
    assert "unverified" in plan.skipped[0][2]
    assert "may still be transmitting" in plan.skipped[0][2]
