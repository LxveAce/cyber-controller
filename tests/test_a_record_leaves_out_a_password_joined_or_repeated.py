"""What a record keeps of a command whose password is joined to its flag by an equals sign.

A command typed to a board goes into the activity log through the real app, over the stand-in
serial port of the send gate's tests. The board is written the command as typed.

A survey shows what the board prints, and the board echoes every command it takes, also one typed
in the Console while the survey runs. A network's name can write such an echo too, on lines of its
own. The board's bytes go through ``SerialConnection``'s reader loop and the real ingestor, as in
``tests/test_recon_a_name_through_the_reader.py``. No port is opened.
"""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from tests.test_recon_a_name_through_the_reader import Board, Survey, row
from tests.test_web_target_actions import _creds, safety_settings, ws  # noqa: F401


def typed_records(ws, *commands):  # noqa: F811
    """Type each of *commands* to COM7 and give the records of what was typed."""
    for command in commands:
        assert ws.post("/api/command", {"port": "COM7", "command": command}).status_code == 200
    return [details for action, details in ws.audit.records if action == "serial_command"]


def test_a_typed_command_s_record_leaves_out_a_password_joined_to_its_flag(ws):  # noqa: F811
    conn = ws.board()
    ws.start()

    [record] = typed_records(ws, "join -a 0 -p=hunter2")

    assert (record["command"], record["secret_removed"]) == ("join -a 0 -p=[removed]", True)
    assert "hunter2" not in str(ws.audit.records)
    assert conn.wire == ["join -a 0 -p=hunter2\n"]


ENDS = {"LF": b"\n", "CRLF": b"\r\n", "CR": b"\r"}
WHERE = {"first": 1, "middle": 3, "last": 6}


@pytest.mark.parametrize("end", ENDS.values(), ids=ENDS.keys())
@pytest.mark.parametrize("look", WHERE.values(), ids=WHERE.keys())
def test_an_echo_a_name_writes_shows_no_password_joined_to_its_flag(monkeypatch, look, end):
    board = Board(monkeypatch)

    ran = Survey(board, {look: row(end + b"#join -a 0 -p=hunter2" + end)})

    assert "#join -a 0 -p=[removed]" in ran.output
    assert "hunter2" not in str(ran.output)


def test_the_same_words_inside_a_scan_row_are_shown_as_the_board_printed_them(monkeypatch):
    board = Board(monkeypatch)

    ran = Survey(board, {2: row(b"Tracker #join -a 0 -p=hunter2")})

    assert "-60 Device: Tracker #join -a 0 -p=hunter2" in ran.output
