"""Before a broadcast, the page needs to show which boards will be skipped and why, including
boards held back from STOP ALL by an uncertain gate. The real hub uses fake ports."""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from tests.support.sim_gate import PROMPT
from tests.test_gate_in_doubt import portal_then_prompt
from tests.test_web_arm import _creds, safety_settings, ws  # noqa: F401

AT_GATE = "waiting at its Dead Man's Switch prompt"


def listed(workspace, **query):
    answer = workspace.client.get("/api/broadcast/intents", query_string=query)
    assert answer.status_code == 200, answer.get_json()
    return {intent["verb"]: intent for intent in answer.get_json()}


def test_the_list_names_the_kind_of_reason_each_board_is_left_out_for(ws):  # noqa: F811
    ws.board("COM7", "marauder")
    gated = ws.board("COM8", "marauder")
    ws.board("COM9", "flipper")
    ws.start()
    gated.emit(PROMPT)

    find = listed(ws)["find_aps"]

    assert find["skipped_boards"] == [
        {"port": "COM8", "firmware": "marauder", "reason": AT_GATE, "kind": "at_gate"},
        {"port": "COM9", "firmware": "flipper", "reason": "unsupported by this firmware",
         "kind": "unsupported"}]
    assert find["plan"]["skipped"] == [
        {name: board[name] for name in ("port", "firmware", "reason")}
        for board in find["skipped_boards"]]
    assert (find["ready"], find["held_ports"]) == (1, [])


def test_the_list_leaves_out_the_boards_a_send_leaves_out_for_the_same_kind(ws):  # noqa: F811
    ws.board("COM7", "marauder")
    gated = ws.board("COM8", "marauder")
    ws.start()
    gated.emit(PROMPT)

    shown = listed(ws)["stop_all"]["skipped_boards"]
    sent = ws.post("/api/broadcast/intent", {"verb": "stop_all"}).get_json()

    assert [board["kind"] for board in shown] == ["at_gate"]
    assert sent["skipped_boards"] == shown


def test_the_list_names_the_boards_of_stop_all_that_a_gate_in_doubt_holds_back(ws):  # noqa: F811
    doubted = portal_then_prompt(ws, silent=True)
    ws.board("COM9", "marauder")
    ws.start()

    intents = listed(ws)
    stop = intents["stop_all"]

    assert (stop["ready"], stop["held"], stop["held_ports"]) == (1, 1, ["COM7"])
    assert [board["port"] for board in stop["plan"]["boards"]] == ["COM7", "COM9"]
    assert stop["skipped_boards"] == []
    # Any other intent leaves that board out as one at its gate, and holds none back.
    find = intents["find_aps"]
    assert (find["held_ports"], [(board["port"], board["kind"]) for board in find["skipped_boards"]]) == (
        [], [("COM7", "at_gate")])
    assert doubted.wire == []
