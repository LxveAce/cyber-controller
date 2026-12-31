"""Uncertain writes under a doubtful network number keep the doubt in both records."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.core import action_resolver
from src.core.serial_handler import ConnectionState, SerialConnection
from tests import test_web_marauder_number_asked as m
from tests.test_bytes_are_heard import _Reads
from tests.test_target_action_run import flush_failed, not_written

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


@pytest.mark.parametrize("line", ["select -a 1", "attack -t deauth"])
def test_a_write_uncertain_under_doubt_says_so_in_result_and_audit(ws, line):
    conn, body = doubt(ws)
    original = conn.write

    def fail_after_handoff(text):
        if text == line:
            conn.wire.append(text + conn.line_ending)
            raise flush_failed(text)
        return original(text)

    conn.write = fail_after_handoff
    result = ws.post("/api/targets/action", {**body, "acknowledge_number_doubt": True})
    assert result.status_code == 502
    marker = "while it could not be sure which network"
    marked = (marker in result.get_json()["error"],
              marker in m.records(ws)[-1].get("note", ""))
    assert marked == (True, True)
    words = ("may have sent network number 1" if line == "select -a 1"
             else "sent network number 1")
    assert words in result.get_json()["error"]
    assert words in m.records(ws)[-1]["note"]


def test_a_partial_action_under_doubt_says_so_in_result_and_audit(ws):
    conn, body = doubt(ws)
    original = conn.write

    def fail_last(text):
        if text == "attack -t deauth":
            raise not_written(text)
        return original(text)

    conn.write = fail_last
    result = ws.post("/api/targets/action", {**body, "acknowledge_number_doubt": True})
    assert result.status_code == 502
    assert result.get_json()["written"] == 1
    assert m.ROW_SENT in result.get_json()["error"]
    assert m.ROW_SENT in m.records(ws)[-1].get("note", "")


def test_an_uncertain_first_write_with_a_bare_line_says_both_doubts(
        ws, safety_settings, monkeypatch):
    conn, body = m.split_row_action(ws)
    safety_settings(confirm=False)
    monkeypatch.setattr(action_resolver, "time", SimpleNamespace(
        sleep=lambda _seconds: feed_reader(conn, f"BSSID: {m.B}\r\n")))
    original = conn.write

    def fail_after_handoff(text):
        if text == "select -a 1":
            conn.wire.append(text + conn.line_ending)
            raise flush_failed(text)
        return original(text)

    conn.write = fail_after_handoff
    result = ws.post("/api/targets/action", body)

    assert result.status_code == 502
    assert all(part in result.get_json()["error"] for part in
               ("may have sent network number 1", m.B, m.C))
    assert all(part in m.records(ws)[-1]["note"] for part in
               ("may have sent network number 1", m.B, m.C))
