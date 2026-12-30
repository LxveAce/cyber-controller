"""LxveNode has no stop command and the app can't verify forwarding. STOP ALL sends the node
nothing. Its report must explain this and show the terminal commands when the person selected
the firmware behind the node.
"""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core.broadcast import BroadcastEngine, BroadcastVerb
from tests.test_broadcast import _Bus
from tests.test_target_action_run import Bench
from tests.test_web_broadcast_intents import NONE_READY, send, ws  # noqa: F401
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401

NOT_SENT = ("COM9 is an LxveNode, which has nothing of its own to stop. STOP ALL typed "
            "nothing into COM9 for a board behind it.")
SKIPPED = " STOP ALL sent this board nothing. The board may still be transmitting."
# Typing a stop gives the app no evidence that the board behind the node stopped.
NOT_TAKEN = (" The app does not take its word that it stopped, so what the app shows of it "
             "stays: check the board itself.")
# LxveOS's STOP ALL row (src/protocols/lxveos.py), typed one after another.
TYPE_IT = (" To stop that board, type evilportal stop, then badble stop, then disarm in COM9's "
           "terminal." + NOT_TAKEN)


@pytest.fixture
def bench(monkeypatch):
    return Bench(monkeypatch)


def stop_all(bench, behind="", firmware="lxvenode"):
    node = bench.plug("COM9", firmware)
    bench.dm.get_device("COM9").relayed_firmware = behind
    plan = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.STOP_ALL)
    return node, plan


def test_stop_all_says_it_did_not_reach_the_board_behind_a_node(bench):
    node, plan = stop_all(bench)
    assert (plan.concrete, plan.skipped) == ([], [("COM9", "lxvenode", NOT_SENT + SKIPPED)])
    assert node.wire == []


def test_stop_all_names_the_lines_that_stop_the_firmware_named_behind_a_node(bench):
    _node, plan = stop_all(bench, "lxveos")
    assert plan.skipped == [("COM9", "lxvenode", NOT_SENT + TYPE_IT + SKIPPED)]


def test_a_stop_of_presses_behind_a_node_is_named_by_its_keys(bench):
    # A Flipper's STOP ALL is three presses of Ctrl+C (src/protocols/flipper.py).
    _node, plan = stop_all(bench, "flipper")
    assert plan.skipped == [("COM9", "lxvenode", NOT_SENT + " To stop that board, type "
                             "Ctrl+C Ctrl+C Ctrl+C in COM9's terminal." + NOT_TAKEN + SKIPPED)]


def test_a_firmware_named_behind_a_node_with_no_stop_of_its_own_gets_no_line(bench):
    _node, plan = stop_all(bench, "flock-you")
    assert plan.skipped == [("COM9", "lxvenode", NOT_SENT + SKIPPED)]


def test_a_node_spelled_another_way_is_said_to_be_one(bench):
    _node, plan = stop_all(bench, "lxveos", firmware="LxveNode")
    assert plan.skipped == [("COM9", "LxveNode", NOT_SENT + TYPE_IT + SKIPPED)]


def test_another_intent_finds_a_node_unable_as_before(bench):
    bench.plug("COM9", "lxvenode")
    bench.dm.get_device("COM9").relayed_firmware = "lxveos"
    plan = BroadcastEngine(bench.dm, _Bus()).plan(BroadcastVerb.FIND_APS)
    assert plan.skipped == [("COM9", "lxvenode", "unsupported by this firmware")]


def test_a_board_that_is_no_node_and_cannot_stop_is_said_to_be_unable_as_before(bench):
    _node, plan = stop_all(bench, "lxveos", firmware="flock-you")
    assert plan.skipped == [("COM9", "flock-you", "unsupported by this firmware." + SKIPPED)]


def test_the_workspace_s_stop_all_gives_the_words_for_a_node(ws):  # noqa: F811
    conn = ws.board("COM9", "lxvenode")
    ws.dm.get_device("COM9").relayed_firmware = "lxveos"
    ws.start()
    answer = send(ws, "stop_all")
    assert (answer.status_code, answer.get_json()) == (409, {
        "error": NONE_READY,
        "skipped": [{"port": "COM9", "firmware": "lxvenode",
                     "reason": NOT_SENT + TYPE_IT + SKIPPED, "kind": "behind_node"}]})
    assert conn.wire == []
