"""The workspace and activity log must distinguish an uncertain write from a confirmed
zero-byte failure. The fake connection records the bytes received without opening a port.
"""
# ruff: noqa: F811 -- the fixtures are imported by name and taken as arguments
from __future__ import annotations

from src.core.serial_handler import nothing_written
from tests.test_web_send_gate import _creds, rig, settings, socket_handlers  # noqa: F401

MAY_HAVE_REACHED = ("The command may have reached COM7. The write began and then failed, so the "
                    "app cannot tell. Check the board before you send it again.")


def _interrupted(conn):
    """The connection takes the line, then the transport fails."""
    def write(text):
        conn.wire.append(text + conn.line_ending)
        raise OSError("transport lost after write")
    return write


def _refused_before_a_byte(conn):
    """The port is gone before any byte of the line was handed to it."""
    def write(text):
        raise nothing_written(OSError("port gone"), len(text) + len(conn.line_ending))
    return write


def _records(rig, action):
    return [details for name, details in rig.audit.records if name == action]


def test_an_ordinary_command_from_the_page_reaches_the_wire_and_is_recorded_as_sent(rig):
    conn = rig.open()
    rig.start()

    response = rig.post("/api/command", {"port": "COM7", "command": "help"})

    assert response.status_code == 200
    assert response.get_json()["status"] == "sent"
    assert conn.wire == ["help\n"]
    assert [(d["command"], "not_known" in d) for d in _records(rig, "serial_command")] == [
        ("help", False)]


def test_a_command_whose_write_failed_after_it_began_may_have_reached_the_board_and_is_recorded(
        rig, monkeypatch):
    conn = rig.open()
    rig.start()
    monkeypatch.setattr(conn, "write", _interrupted(conn))

    response = rig.post("/api/command", {"port": "COM7", "command": "help"})

    assert response.status_code == 502
    assert response.get_json() == {"status": "unknown", "port": "COM7",
                                   "error": MAY_HAVE_REACHED}
    assert conn.wire == ["help\n"]
    (record,) = _records(rig, "serial_command")
    assert (record["port"], record["command"], record["not_known"]) == ("COM7", "", "help")


def test_a_password_in_a_command_that_may_have_gone_is_left_out_of_its_record(
        rig, monkeypatch):
    conn = rig.open()
    rig.start()
    monkeypatch.setattr(conn, "write", _interrupted(conn))

    response = rig.post("/api/command", {"port": "COM7", "command": "join -a 3 -p hunter2"})

    assert response.status_code == 502
    (record,) = _records(rig, "serial_command")
    assert (record["command"], record["not_known"]) == ("", "join -a 3 -p [removed]")
    assert record["secret_removed"] is True
    assert "hunter2" not in str(rig.audit.records)


def test_a_terminal_line_that_may_have_gone_says_so_and_is_recorded(
        rig, socket_handlers, monkeypatch):
    conn = rig.open()
    rig.start()
    monkeypatch.setattr(conn, "write", _interrupted(conn))

    emitted = rig.socket(socket_handlers["send_command"], {"port": "COM7", "command": "help"},
                         monkeypatch)

    assert conn.wire == ["help\n"]
    assert emitted == [("serial_output", {"port": "COM7", "line": f"[{MAY_HAVE_REACHED}]"})]
    (record,) = _records(rig, "serial_command_ws")
    assert (record["port"], record["command"], record["not_known"]) == ("COM7", "", "help")


def test_an_ordinary_terminal_line_is_echoed_and_recorded_as_sent(
        rig, socket_handlers, monkeypatch):
    conn = rig.open()
    rig.start()

    emitted = rig.socket(socket_handlers["send_command"], {"port": "COM7", "command": "help"},
                         monkeypatch)

    assert conn.wire == ["help\n"]
    assert emitted == [("serial_output", {"port": "COM7", "line": "> help"})]
    assert [(d["command"], "not_known" in d) for d in _records(rig, "serial_command_ws")] == [
        ("help", False)]


def test_a_terminal_line_the_port_took_none_of_is_an_error_with_no_record(
        rig, socket_handlers, monkeypatch):
    conn = rig.open()
    rig.start()
    monkeypatch.setattr(conn, "write", _refused_before_a_byte(conn))

    emitted = rig.socket(socket_handlers["send_command"], {"port": "COM7", "command": "help"},
                         monkeypatch)

    assert conn.wire == []
    assert emitted == [("serial_output", {"port": "COM7", "line": "[Error sending command]"})]
    assert _records(rig, "serial_command_ws") == []


def test_a_command_the_port_took_none_of_is_still_an_error_with_no_record(rig, monkeypatch):
    conn = rig.open()
    rig.start()
    monkeypatch.setattr(conn, "write", _refused_before_a_byte(conn))

    response = rig.post("/api/command", {"port": "COM7", "command": "help"})

    assert response.status_code == 500
    assert response.get_json() == {"error": "internal error sending command"}
    assert conn.wire == []
    assert _records(rig, "serial_command") == []
