"""Each STOP ALL result identifies unverified firmware even if the stop succeeded. The log
records requests that wrote nothing, including those with no boards. The real hub uses fake
ports."""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core import broadcast
from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.deadman_auth import GateWatch
from src.core.device_manager import Origin
from tests.test_broadcast import _Bus
from tests.test_stop_chosen_firmware import ChoiceBoard
from tests.test_target_action_run import Bench, flush_failed, not_written
from tests.test_web_broadcast_intents import (  # noqa: F401
    first_dispatch_waits,
    in_the_background,
    page,
    records,
    send,
    ws,
)
from tests.test_web_send_gate import HDR, PROMPT_LINE
from tests.test_web_target_actions import (  # noqa: F401
    _creds,
    fail_after_first_line,
    fail_every_line,
    safety_settings,
)

NONE_READY = "No connected board can do this. Nothing was sent."
NOT_SENT = "STOP ALL sent this board nothing. The board may still be transmitting."


def not_sent_records(ws):  # noqa: F811
    return [{name: value for name, value in details.items() if name != "ip"}
            for action, details in ws.audit.records if action == "stop_all_not_sent"]


def test_a_stop_says_of_its_firmware_that_it_was_chosen_or_not_proven_whatever_became_of_it(
        ws, monkeypatch):  # noqa: F811
    monkeypatch.setattr(GateWatch, "wait_for_prompt", lambda watch, timeout: watch.gated)
    ws.open("COM7", "marauder")
    ws.board("COM8", "marauder")
    ws.board("COM9", "ghost-esp")
    ws.dm.set_firmware("COM9", "ghost-esp", forced=True)
    fail_after_first_line(ws.open("COM10", "lxveos"), not_written("badble stop"))
    fail_every_line(ws.open("COM11", "marauder"), flush_failed("stopscan"))
    ws.open("COM12", "marauder")
    ws.dm.set_firmware("COM12", "marauder", forced=True)
    ws.start()

    body = send(ws, "stop_all").get_json()

    assert {result["port"]: (result["status"], result["written"],
                             result.get("firmware_chosen", False),
                             result.get("firmware_unproven", False))
            for result in body["results"]} == {
        "COM7": ("sent", 1, False, True),
        "COM8": ("sent", 1, False, False),
        "COM9": ("sent", 1, True, False),
        "COM10": ("failed", 1, False, True),
        "COM11": ("unknown", 0, False, True),
        "COM12": ("sent", 1, True, True),
    }
    proven = next(result for result in body["results"] if result["port"] == "COM8")
    assert not {"firmware_chosen", "firmware_unproven", "kind"} & set(proven)


def test_a_stop_that_picked_no_line_marks_no_firmware(ws, monkeypatch):  # noqa: F811
    conn = ws.open("COM7", "marauder")
    ws.start()

    with ws.dm.hold("COM7", ws.dm.bind("COM7")):
        monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)
        [result] = send(ws, "stop_all").get_json()["results"]

    assert (result["status"], result["kind"]) == ("owed", "owed")
    assert result["detail"] == broadcast.OWED_STOP.format(port="COM7")
    assert not {"firmware_chosen", "firmware_unproven"} & set(result)
    assert conn.wire == ["stopscan\n"]


def test_withdrawal_ends_an_owed_stop_before_the_port_is_released(ws, monkeypatch):  # noqa: F811
    conn = ws.open("COM7", "marauder")
    ws.start()
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)

    with ws.dm.hold("COM7", ws.dm.bind("COM7")):
        answer = send(ws, "stop_all").get_json()
        assert answer["owed"] == 1
        assert answer["owed_stops"][0]["state"] == "owed"
        withdrawn = page(ws).post("/api/broadcast/owed/withdraw", headers=HDR,
                                  json={"port": "COM7"})
        assert withdrawn.status_code == 200
        assert withdrawn.get_json()["stop"]["state"] == "withdrawn"
        again = page(ws).post("/api/broadcast/owed/withdraw", headers=HDR,
                              json={"port": "COM7"})
        assert again.status_code == 409

    assert conn.wire == []
    assert [action for action, _ in ws.audit.records if action.startswith("stop_all_owed")] == [
        "stop_all_owed", "stop_all_owed_withdrawn"]


def test_a_later_press_shows_that_disconnecting_ended_the_owed_stop(ws, monkeypatch):  # noqa: F811
    conn = ws.open("COM7", "marauder")
    ws.start()
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)

    with ws.dm.hold("COM7", ws.dm.bind("COM7")):
        assert send(ws, "stop_all").get_json()["owed"] == 1
        ws.dm.close_connection("COM7")

    answer = send(ws, "stop_all")
    assert answer.status_code == 409
    [ended] = answer.get_json()["owed_stops"]
    assert ended["state"] == "not_sent"
    assert "connection ended" in ended["detail"]
    assert conn.wire == []


def test_each_board_left_out_of_a_stop_says_the_kind_of_its_reason(ws):  # noqa: F811
    sent, gated = ws.board("COM7"), ws.board("COM8")
    ws.board("COM9")
    ws.board("COM10", "bruce")
    ws.board("COM11", "lxvenode")
    ws.open("COM12", "")
    ws.start()
    gated.emit(PROMPT_LINE)

    with ws.engine._port_guard("COM9"):
        body = send(ws, "stop_all").get_json()

    assert [result["port"] for result in body["results"]] == ["COM7"]
    assert {board["port"]: board["kind"] for board in body["skipped_boards"]} == {
        "COM8": "at_gate", "COM9": "flashing", "COM10": "unsupported", "COM11": "behind_node",
        "COM12": "firmware_unknown"}
    assert all(board["reason"].endswith(NOT_SENT) for board in body["skipped_boards"])
    assert body["skipped"] == 5
    assert (sent.wire, gated.wire) == (["stopscan\n"], [])


def test_a_stop_skipped_at_the_send_names_its_kind(monkeypatch):
    bench = Bench(monkeypatch)
    board = bench.plug("TEST_PORT", "marauder", board=ChoiceBoard("TEST_PORT"), known=False)
    engine = BroadcastEngine(bench.dm, _Bus())
    plan = engine.plan(BroadcastVerb.STOP_ALL)
    bench.dm.set_firmware("TEST_PORT", "", forced=False)

    result, = engine.dispatch(plan, origin=Origin.BROADCAST)

    assert (result.status, result.kind) == ("skipped", "firmware_unknown")
    assert (result.chosen, result.unidentified, plan.kinds) == (False, False, {})
    assert board.wire == []


def test_a_stop_that_left_every_board_out_is_recorded_and_said_in_the_event_history(
        ws):  # noqa: F811
    com7, com8 = ws.board("COM7"), ws.board("COM8", "bruce")
    ws.start()
    com7.emit(PROMPT_LINE)
    events: list = []
    ws.bus.subscribe("action.executed", lambda _topic, payload: events.append(payload))

    answer = send(ws, "stop_all")

    assert (answer.status_code, answer.get_json()) == (409, {"error": NONE_READY, "skipped": [
        {"port": "COM7", "firmware": "marauder", "kind": "at_gate",
         "reason": "waiting at its Dead Man's Switch prompt. " + NOT_SENT},
        {"port": "COM8", "firmware": "bruce", "kind": "unsupported",
         "reason": "unsupported by this firmware. " + NOT_SENT}]})
    assert not_sent_records(ws) == [
        {"command": "", "user": "admin", "boards": 2, "ports": "COM7, COM8"}]
    assert records(ws) == []
    assert [(event["port"], event["status"], event["source"], event["detail"])
            for event in events] == [
        ("COM7", "skipped", "broadcast", "waiting at its Dead Man's Switch prompt. " + NOT_SENT),
        ("COM8", "skipped", "broadcast", "unsupported by this firmware. " + NOT_SENT)]
    shown = ws.client.get("/api/event-log?actions=1").get_json()["actions"]["records"]
    assert [(row["action"], row["port"], row["status"]) for row in shown] == [
        ("Broadcast", "COM7", "skipped"), ("Broadcast", "COM8", "skipped")]
    assert (com7.wire, com8.wire) == ([], [])


def test_a_stop_with_no_board_connected_is_recorded_as_sending_nothing(ws):  # noqa: F811
    ws.start()

    answer = send(ws, "stop_all")

    assert (answer.status_code, answer.get_json()) == (409, {"error": NONE_READY, "skipped": []})
    assert not_sent_records(ws) == [{"command": "", "user": "admin", "boards": 0, "ports": ""}]


def test_a_stop_whose_port_stayed_held_is_recorded_as_sending_nothing(
        ws, monkeypatch):  # noqa: F811
    conn = ws.board()
    ws.start()

    with ws.dm.hold("COM7", ws.dm.bind("COM7")):
        monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)
        body = send(ws, "stop_all").get_json()

    assert (body["owed"], body["results"][0]["kind"]) == (1, "owed")
    assert not_sent_records(ws) == [
        {"command": "", "user": "admin", "boards": 1, "ports": "COM7"}]
    assert conn.wire == ["stopscan\n"]
    assert [action for action, _ in ws.audit.records if action.startswith("stop_all_owed")] == [
        "stop_all_owed", "stop_all_owed_sent"]
    assert len(records(ws)) == 1


def test_a_second_stop_that_found_its_board_being_stopped_is_recorded_as_sending_nothing(
        ws, monkeypatch):  # noqa: F811
    conn = ws.board()
    ws.start()
    waiting, go, _plans = first_dispatch_waits(ws, monkeypatch)
    first, _answer = in_the_background(lambda: page(ws).post(
        "/api/broadcast/intent", headers=HDR, json={"verb": "stop_all"}), waiting)
    waiting.wait()

    try:
        body = send(ws, "stop_all").get_json()
        while_sending = not_sent_records(ws)
    finally:
        go.set()
        first.join()

    assert (body["sent"], body["already_stopping"]) == (0, 1)
    assert while_sending == [{"command": "", "user": "admin", "boards": 1, "ports": "COM7",
                              "already_stopping": 1}]
    assert [record["port"] for record in records(ws)] == ["COM7"]
    assert (not_sent_records(ws), conn.wire) == (while_sending, ["stopscan\n"])


def test_a_stop_that_wrote_to_a_board_and_another_intent_are_not_recorded_as_sending_nothing(
        ws):  # noqa: F811
    ws.board("COM7")
    ws.board("COM8", "bruce")
    ws.start()

    assert send(ws, "stop_all").status_code == 200
    assert send(ws, "ble_scan", signature="any").status_code == 409

    assert [record["port"] for record in records(ws)] == ["COM7"]
    assert not_sent_records(ws) == []
