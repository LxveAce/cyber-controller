"""Independent route probes for a doubtful Marauder number over a stand-in connection."""

from __future__ import annotations

from threading import Event, Thread
from types import SimpleNamespace

import pytest

from src.core import action_resolver
from src.core.serial_handler import ConnectionState, SerialConnection
from src.protocols.base import BaseProtocol
from src.protocols.marauder import MarauderProtocol
from tests import test_web_marauder_number_asked as m
from tests.test_bytes_are_heard import _Reads
from tests.test_web_send_gate import HDR

ws = m.ws
safety_settings = m.safety_settings
_creds = m._creds


def feed_reader(conn, printed):
    reader = SerialConnection(conn.port)
    reader.on_line(conn.emit)
    reader._serial = _Reads(reader, [printed.encode("utf-8")])
    reader._set_state(ConnectionState.CONNECTED)
    reader._reader_loop()


def doubt(ws):
    conn, body = m.split_row_action(ws)
    assert ws.post("/api/targets/action", body).status_code == 403
    question = ws.post("/api/targets/action", {**body, "confirm": True})
    assert question.status_code == 403
    assert question.get_json()["number_doubt"] is True
    return conn, body


def test_early_doubt_yes_and_danger_yes_cannot_send(ws):
    conn, body = m.split_row_action(ws)
    early = ws.post("/api/targets/action", {**body, "acknowledge_number_doubt": True})
    danger = ws.post("/api/targets/action", {**body, "confirm": True,
                                             "acknowledge_number_doubt": True})
    assert early.status_code == 403
    assert danger.status_code == 403
    assert danger.get_json()["number_doubt"] is True
    assert conn.wire == ["scanall\n", "info -a 1\n"]


def test_doubt_yes_is_used_once_and_a_new_question_is_required(ws):
    conn, body = doubt(ws)
    accepted = ws.post("/api/targets/action", {**body, "acknowledge_number_doubt": True})
    replay = ws.post("/api/targets/action", {**body, "acknowledge_number_doubt": True})
    assert accepted.status_code == 200
    assert replay.status_code == 403
    assert "number_doubt" not in replay.get_json()
    assert conn.wire.count("attack -t deauth\n") == 1


@pytest.mark.parametrize("changed", [
    {"target": "ap:" + m.A},
    {"port": "NO-SUCH-PORT-FOR-A-TEST"},
    {"action": "Probe Flood"},
    {"lines": ["select -a 1", "attack -t probe"]},
])
def test_doubt_yes_does_not_transfer_to_a_different_request(ws, changed):
    conn, body = doubt(ws)
    attempted = ws.post("/api/targets/action",
                        {**body, **changed, "acknowledge_number_doubt": True})
    assert attempted.status_code != 200
    assert conn.wire == ["scanall\n", "info -a 1\n"]
    accepted = ws.post("/api/targets/action", {**body, "acknowledge_number_doubt": True})
    assert accepted.status_code == 200


def test_doubt_yes_does_not_transfer_to_another_connected_port(ws):
    primary, body = doubt(ws)
    other = ws.board("COM8")
    attempt = ws.post("/api/targets/action", {
        **body, "port": "COM8", "acknowledge_number_doubt": True})
    assert attempt.status_code != 200
    assert not any(line.startswith("select -a") for line in other.wire)
    accepted = ws.post("/api/targets/action", {**body, "acknowledge_number_doubt": True})
    assert accepted.status_code == 200
    assert primary.wire[-2:] == ["select -a 1\n", "attack -t deauth\n"]


def test_doubt_yes_from_a_replaced_reader_cannot_send(ws):
    conn, body = doubt(ws)
    ingestor = ws.hub.ingestor
    old = ingestor.parser_for("COM7")
    ingestor.attach(conn, type(old)())

    result = ws.post("/api/targets/action", {**body, "acknowledge_number_doubt": True})
    assert result.status_code != 200
    assert not any(line.startswith("select -a") for line in conn.wire)


def test_doubt_yes_from_a_prior_connection_cannot_send_on_the_new_one(ws):
    old, body = doubt(ws)
    ws.dm.remove_device("COM7", gone=True)
    current = ws.board()
    m.scanned(ws, current, m.printed(m.A, "Home"), m.printed(m.C, "Lab"),
              m.printed(m.B, "Partial\nmore", kept=False))

    result = ws.post("/api/targets/action", {**body, "acknowledge_number_doubt": True})
    assert result.status_code == 403
    assert result.get_json()["number_doubt"] is True
    assert not any(line.startswith("select -a") for line in current.wire)
    assert not any(line.startswith("select -a") for line in old.wire)


def test_two_simultaneous_doubt_yes_requests_use_one_question(ws, monkeypatch):
    conn, body = doubt(ws)
    entered = Event()
    release = Event()
    first_result = []

    def wait_for_second(_seconds):
        entered.set()
        release.wait()

    monkeypatch.setattr(action_resolver, "time", SimpleNamespace(sleep=wait_for_second))

    def client():
        other = ws.app.test_client()
        with ws.client.session_transaction() as original:
            saved = dict(original)
        with other.session_transaction() as session:
            session.update(saved)
        return other

    first_client, second_client = client(), client()

    def send_first():
        first_result.append(first_client.post(
            "/api/targets/action", json={**body, "acknowledge_number_doubt": True},
            headers=HDR))

    worker = Thread(target=send_first)
    worker.start()
    entered.wait()
    try:
        second = second_client.post(
            "/api/targets/action", json={**body, "acknowledge_number_doubt": True},
            headers=HDR)
        assert second.status_code != 200
    finally:
        release.set()
        worker.join()
    assert first_result[0].status_code == 200
    assert conn.wire.count("attack -t deauth\n") == 1


def test_question_store_discards_the_oldest_without_accepting_its_yes():
    asked = action_resolver.AskedWords()
    for number in range(action_resolver.MOST_ASKED + 1):
        asked.ask(("target", number), "question")
    assert len(asked._words) == action_resolver.MOST_ASKED
    assert not asked.kept(("target", 0))
    assert asked.kept(("target", 1))
    assert asked.kept(("target", action_resolver.MOST_ASKED))
    assert asked.take(("target", 0), "question") is False
    assert asked.take(("target", 1), "question") is True
    assert asked.take(("target", 1), "question") is False


def test_evicted_doubt_question_asks_again_and_can_be_answered(ws, monkeypatch):
    monkeypatch.setattr(action_resolver, "MOST_ASKED", 1)
    conn, body = doubt(ws)
    [board] = ws.actions("ap:" + m.A).get_json()["boards"]
    deauth = next(action for action in board["actions"] if action["name"] == "Deauth AP")
    other = {"target": "ap:" + m.A, "port": "COM7", "action": "Deauth AP",
             "lines": deauth["lines"]}
    assert ws.post("/api/targets/action", other).status_code == 403

    stale = ws.post("/api/targets/action", {**body, "acknowledge_number_doubt": True})
    assert stale.status_code == 403
    assert "number_doubt" not in stale.get_json()
    renewed = ws.post("/api/targets/action", {**body, "confirm": True})
    assert renewed.status_code == 403
    assert renewed.get_json()["number_doubt"] is True
    sent = ws.post("/api/targets/action", {**body, "acknowledge_number_doubt": True})
    assert sent.status_code == 200
    assert conn.wire[-2:] == ["select -a 1\n", "attack -t deauth\n"]


def test_complete_names_keep_their_rows_and_numbers_through_reader_and_route(ws):
    ws.start()
    conn = ws.board()
    m.scanned(ws, conn)
    names = ["x" * n for n in range(1, 33)]
    names.extend([" " + "x" * 30, "x" * 30 + " ", "é" * 16,
                  "7", "-50 Ch: 6 02:00:00:00:00:01 ESSID: Lab"])
    names.extend(chr(value) for value in range(32, 127))
    for number, name in enumerate(names):
        address = f"02:10:00:00:{number // 256:02x}:{number % 256:02x}"
        feed_reader(conn, m.printed(address, name))
        row = ws.pool.get("ap:" + address)
        assert row is not None, (number, name)
        assert row.extra.get("index") == number, (number, name, row.extra)
        assert row.extra.get("name_incomplete") is not True, (number, name)
        listed = ws.actions(row.key)
        assert listed.status_code == 200
        assert listed.get_json()["boards"], (number, name)


def test_a_checked_protocol_with_the_base_no_doubt_answer_can_send(
        ws, safety_settings, monkeypatch):
    monkeypatch.setattr(MarauderProtocol, "number_check_doubt", BaseProtocol.number_check_doubt)
    ws.start()
    conn = ws.board()
    ws.holds = {0: m.A, 1: m.C}
    m.scanned(ws, conn, m.printed(m.A, "Home"), m.printed(m.C, "Lab"))
    safety_settings(confirm=False)
    key = "ap:" + m.C
    [board] = ws.actions(key).get_json()["boards"]
    action = next(item for item in board["actions"] if item["name"] == "Deauth AP")
    body = {"target": key, "port": "COM7", "action": "Deauth AP", "lines": action["lines"]}

    sent = ws.post("/api/targets/action", body)
    assert sent.status_code == 200
    assert conn.wire[-3:] == ["info -a 1\n", "select -a 1\n", "attack -t deauth\n"]
