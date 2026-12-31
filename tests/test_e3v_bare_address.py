"""A bare address line beside a numbered board answer is an acknowledged doubt."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from src.core import action_resolver
from src.core.serial_handler import ConnectionState, SerialConnection
from tests import test_web_marauder_number_asked as m
from tests.marauder_answers import answer
from tests.test_bytes_are_heard import _Reads

ws = m.ws
safety_settings = m.safety_settings
_creds = m._creds

def feed_reader(conn, printed):
    reader = SerialConnection(conn.port)
    reader.on_line(conn.emit)
    reader._serial = _Reads(reader, [printed.encode("utf-8")])
    reader._set_state(ConnectionState.CONNECTED)
    reader._reader_loop()


def test_airborne_bssid_line_asks_until_the_scan_stops_then_yes_sends(ws, monkeypatch):
    conn, body = m.split_row_action(ws)
    forged = m.printed(m.B, f"cut\nBSSID: {m.B}\n", kept=False)
    fed = []

    def hand_over(_seconds):
        fed.append(True)
        feed_reader(conn, forged)

    monkeypatch.setattr(action_resolver, "time", SimpleNamespace(sleep=hand_over))
    unrelated = threading.Thread(target=lambda: time.sleep(0))
    unrelated.start()
    unrelated.join()

    assert ws.post("/api/targets/action", body).status_code == 403
    question = ws.post("/api/targets/action", {**body, "confirm": True})
    assert question.status_code == 403
    assert fed == [True]
    assert question.get_json().get("number_doubt") is True
    assert all(part in question.get_json()["label"] for part in (m.B, m.C, "stopscan"))
    assert not any(line.startswith("select -a") for line in conn.wire)

    m.scanned(ws, conn, m.printed(m.A, "Home"), m.printed(m.C, "Lab"),
              m.printed(m.B, "Partial\nmore", kept=False))
    changed = ws.post("/api/targets/action", {**body, "acknowledge_number_doubt": True})
    assert changed.status_code == 403
    assert changed.get_json().get("number_doubt") is True
    assert not any(line.startswith("select -a") for line in conn.wire)

    assert ws.post("/api/command", {"port": "COM7", "command": "stopscan"}).status_code == 200
    monkeypatch.setattr(action_resolver, "time", SimpleNamespace(sleep=lambda _seconds: None))
    sent = ws.post("/api/targets/action", {**body, "acknowledge_number_doubt": True})
    assert sent.status_code == 200
    assert m.ROW_SENT in sent.get_json()["note"]
    assert conn.wire[-2:] == ["select -a 1\n", "attack -t deauth\n"]


def test_a_whole_other_address_answer_still_refuses_after_bare_line_yes(ws, monkeypatch):
    conn, body = m.split_row_action(ws)
    bare = f"BSSID: {m.B}\r\n"
    monkeypatch.setattr(action_resolver, "time", SimpleNamespace(
        sleep=lambda _seconds: feed_reader(conn, bare)))
    assert ws.post("/api/targets/action", body).status_code == 403
    question = ws.post("/api/targets/action", {**body, "confirm": True})
    assert question.status_code == 403
    assert m.B in question.get_json()["label"]
    ws.holds[1] = m.B

    refused = ws.post("/api/targets/action", {**body, "acknowledge_number_doubt": True})

    assert refused.status_code == 409
    assert f"answered {m.B}" in refused.get_json()["error"]
    assert not any(line.startswith("select -a") for line in conn.wire)


@pytest.mark.parametrize("place", ["start", "middle", "end", "whole"])
@pytest.mark.parametrize("ending", ["\n", "\r", "\r\n"], ids=["LF", "CR", "CRLF"])
@pytest.mark.parametrize("questions", [True, False], ids=["questions-on", "questions-off"])
def test_bare_address_line_in_a_name_is_a_question_or_a_told_send(
        ws, safety_settings, monkeypatch, place, ending, questions):
    conn, body = m.split_row_action(ws)
    line = f"BSSID: {m.B}"
    name = {"start": ending + line + ending + "tail",
            "middle": "head" + ending + line + ending + "tail",
            "end": "head" + ending + line + ending,
            "whole": ending + line + ending}[place]
    air = m.printed(m.B, name, kept=False)
    monkeypatch.setattr(action_resolver, "time", SimpleNamespace(
        sleep=lambda _seconds: feed_reader(conn, air)))
    if questions:
        assert ws.post("/api/targets/action", body).status_code == 403
        question = ws.post("/api/targets/action", {**body, "confirm": True})
        assert question.status_code == 403
        assert question.get_json().get("number_doubt") is True
        assert all(part in question.get_json()["label"] for part in (m.B, m.C, "stopscan"))
        assert not any(line.startswith("select -a") for line in conn.wire)
    else:
        safety_settings(confirm=False)
        sent = ws.post("/api/targets/action", body)
        assert sent.status_code == 200
        assert all(part in sent.get_json()["note"] for part in (m.B, m.C))
        assert m.B in m.records(ws)[-1]["note"]


def test_a_bare_address_without_a_cut_row_is_still_a_doubt(ws, monkeypatch):
    ws.start()
    conn = ws.board()
    ws.holds = {0: m.A, 1: m.C}
    m.scanned(ws, conn, m.printed(m.A, "Home"), m.printed(m.C, "Lab"))
    key = "ap:" + m.C
    [board] = ws.actions(key).get_json()["boards"]
    action = next(item for item in board["actions"] if item["name"] == "Deauth AP")
    body = {"target": key, "port": "COM7", "action": "Deauth AP", "lines": action["lines"]}
    monkeypatch.setattr(action_resolver, "time", SimpleNamespace(
        sleep=lambda _seconds: feed_reader(conn, f"BSSID: {m.B}\r\n")))

    assert ws.post("/api/targets/action", body).status_code == 403
    question = ws.post("/api/targets/action", {**body, "confirm": True})
    assert question.status_code == 403
    assert all(part in question.get_json()["label"] for part in (m.B, m.C, "stopscan"))
    sent = ws.post("/api/targets/action", {**body, "acknowledge_number_doubt": True})
    assert sent.status_code == 200
    assert m.B in sent.get_json()["note"]


def test_a_new_bare_address_after_yes_asks_again(ws, monkeypatch):
    conn, body = m.split_row_action(ws)
    hand_on = conn.emit

    def emit_beside_a_sleeping_thread(line):
        hand_on(line)
        if line.startswith("   BSSID:"):
            # A worker of another part of the app may sleep in the middle of the board's answer.
            worker = threading.Thread(target=lambda: time.sleep(0))
            worker.start()
            worker.join()

    conn.emit = emit_beside_a_sleeping_thread
    other = [m.B]
    monkeypatch.setattr(action_resolver, "time", SimpleNamespace(
        sleep=lambda _seconds: feed_reader(conn, f"BSSID: {other[0]}\r\n")))
    assert ws.post("/api/targets/action", body).status_code == 403
    first = ws.post("/api/targets/action", {**body, "confirm": True})
    assert first.status_code == 403
    assert m.B in first.get_json()["label"]
    other[0] = m.A
    next_question = ws.post("/api/targets/action",
                            {**body, "acknowledge_number_doubt": True})
    assert next_question.status_code == 403
    assert m.A in next_question.get_json()["label"]
    assert not any(line.startswith("select -a") for line in conn.wire)


@pytest.mark.parametrize("place", ["first", "middle", "last"])
@pytest.mark.parametrize("ending", ["\n", "\r", "\r\n"], ids=["LF", "CR", "CRLF"])
def test_whole_forged_answer_in_a_name_never_sends_against_the_true_address(
        ws, safety_settings, place, ending):
    conn, body = m.split_row_action(ws)
    safety_settings(confirm=False)
    true = answer(1, m.B)
    forged = ending.join(answer(1, m.C))
    air = m.printed(m.B, ending + forged + ending, kept=False)
    at = {"first": 0, "middle": 5, "last": len(true)}[place]
    printed = "".join(line + "\r\n" for line in true[:at])
    printed += air
    printed += "".join(line + "\r\n" for line in true[at:])
    original = conn.write

    def reply(text):
        if text != "info -a 1":
            return original(text)
        conn.wire.append(text + conn.line_ending)
        feed_reader(conn, printed)

    conn.write = reply
    result = ws.post("/api/targets/action", body)
    assert result.status_code == 409
    assert "no whole answer" in result.get_json()["error"]
    assert not any(line.startswith("select -a") for line in conn.wire)
