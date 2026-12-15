"""Terminal notices use a channel that board text cannot enter."""

from src.core import serial_handler


def test_withheld_line_notice_has_a_type_a_board_line_cannot_carry():
    conn = serial_handler.SerialConnection("INERT_A")
    events = []
    fail = True

    def first(line):
        if fail:
            raise RuntimeError("reader failed")
        return line

    conn.on_line(first)
    conn.on_terminal_line(events.append)
    conn._emit_line("made-up-value")
    assert (len(events) == 1) is True
    assert isinstance(events[0], serial_handler.WithheldLine)

    fail = False
    conn._emit_line(events[0].message)
    assert isinstance(events[1], str)
    assert (events[1] == events[0].message) is True
