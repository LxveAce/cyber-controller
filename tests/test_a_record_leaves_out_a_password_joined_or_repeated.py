"""The board receives the typed command unchanged. Its echo can reach the survey even from
another Console session, and a network name can mimic that echo. Check redaction through the
real reader and ingestor with a fake serial port.
"""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from tests.test_recon_a_name_through_the_reader import Board, Survey, row
from tests.test_web_target_actions import _creds, safety_settings, ws  # noqa: F401


def typed_records(ws, *commands):  # noqa: F811
    """Type each of *commands* to COM7 and give the records of what was typed."""
    for command in commands:
        assert ws.post("/api/command", {"port": "COM7", "command": command,
                                         "confirm": True}).status_code == 200
    return [details for action, details in ws.audit.records if action == "serial_command"]


def test_a_typed_command_s_record_leaves_out_a_password_joined_to_its_flag(ws):  # noqa: F811
    conn = ws.board()
    ws.start()

    [record] = typed_records(ws, "join -a 0 -p=hunter2")

    assert (record["command"], record["secret_removed"]) == ("join -a 0 -p=[removed]", True)
    assert "hunter2" not in str(ws.audit.records)
    assert conn.wire == ["join -a 0 -p=hunter2\n"]


def test_a_typed_command_s_record_leaves_out_a_name_that_is_its_password(ws):  # noqa: F811
    conn = ws.board()
    ws.start()

    joined, repeated = typed_records(ws, "join -a 0 -p=hunter2", "apcred hunter2 hunter2")

    assert (joined["command"], joined["secret_removed"]) == ("join -a 0 -p=[removed]", True)
    assert (repeated["command"], repeated["secret_removed"]) == (
        "apcred [removed] [removed]", True)
    assert "hunter2" not in str(ws.audit.records)
    assert conn.wire == ["join -a 0 -p=hunter2\n", "apcred hunter2 hunter2\n"]


ENDS = {"LF": b"\n", "CRLF": b"\r\n", "CR": b"\r"}
WHERE = {"first": 1, "middle": 3, "last": 6}


@pytest.mark.parametrize("end", ENDS.values(), ids=ENDS.keys())
@pytest.mark.parametrize("look", WHERE.values(), ids=WHERE.keys())
def test_an_echo_a_name_writes_shows_no_password_joined_to_its_flag(monkeypatch, look, end):
    board = Board(monkeypatch)

    ran = Survey(board, {look: row(end + b"#join -a 0 -p=hunter2" + end)})

    assert "#join -a 0 -p=[removed]" in ran.output
    assert "hunter2" not in str(ran.output)


@pytest.mark.parametrize("end", ENDS.values(), ids=ENDS.keys())
@pytest.mark.parametrize("look", WHERE.values(), ids=WHERE.keys())
def test_an_echo_a_name_writes_shows_no_name_that_is_its_password(monkeypatch, look, end):
    board = Board(monkeypatch)

    ran = Survey(board, {look: row(end + b"#apcred hunter2 hunter2" + end)})

    assert "#apcred [removed] [removed]" in ran.output
    assert "hunter2" not in str(ran.output)


@pytest.mark.parametrize("echo", [b"#join -a 0 -p=hunter2", b"#apcred hunter2 hunter2"],
                         ids=["joined", "repeated"])
def test_the_same_words_inside_a_scan_row_are_shown_as_the_board_printed_them(
        monkeypatch, echo):
    board = Board(monkeypatch)

    ran = Survey(board, {2: row(b"Tracker " + echo)})

    assert "-60 Device: Tracker " + echo.decode() in ran.output
