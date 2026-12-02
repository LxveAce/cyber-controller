"""A forged key END read as serial text cannot expose later bytes in a report."""

from __future__ import annotations

import hashlib
import logging

import pytest

from src.core import diagnostics, redaction
from src.core.serial_handler import ConnectionState, SerialConnection
from tests.test_bytes_are_heard import _Reads
from tests.test_redaction import _AtMost, _Handed


def _key_parts():
    return ["Q3VyaW91c0tleUJ5dGVz", "MIIEvQIBADANBgkq", "Z9xY7="]


@pytest.mark.parametrize("place", [0, 1, 2], ids=["first", "middle", "last"])
@pytest.mark.parametrize("gap", [0, 31, 33])
def test_forged_end_from_serial_reader_stays_masked_in_report(place, gap, monkeypatch):
    data = _key_parts()
    own = "I (7) app: "
    unrelated = "I (8) wifi: scan finished at channel 6"
    begin, end = "-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----"
    printed = [own + begin, *(own + part for part in data[:place]), own + end,
               *[unrelated] * gap, *(own + part for part in data[place:]), own + end,
               unrelated]
    conn = SerialConnection("INERT")
    heard: list[str] = []
    conn.on_line(heard.append)
    conn._serial = _Reads(conn, [("\r\n".join(printed) + "\r\n").encode()])
    conn._set_state(ConnectionState.CONNECTED)
    conn._reader_loop()
    assert len(heard) == len(printed)

    ring = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", ring)
    for line in heard:
        ring.emit(logging.LogRecord("cc.board", logging.INFO, __file__, 1, line, None, None))
    report = diagnostics.build_report("", facts={}, logs="this_run", known=redaction.Known())
    exported = report.text.encode("utf-8")
    counts = redaction.redact("\n".join(ring.records()), redaction.Known())

    assert (any(part in report.text or part.encode() in exported for part in data)
            is (gap >= redaction.KEY_REACH)) is True
    assert (report.text.count(unrelated) == (2 if gap >= redaction.KEY_REACH else 0)) is True
    assert counts.removed.get("private-key") == 1
    assert counts.key_lines >= len(data)
    assert report.removed.get("private-key") == 1
    notice = "Possible private-key data was withheld from" in report.text
    assert notice is True
    assert hashlib.sha256(exported).hexdigest() == report.sha256


@pytest.mark.parametrize("position", ["start", "middle", "end", "whole"])
@pytest.mark.parametrize("eol", ["\n", "\r", "\r\n"], ids=["lf", "cr", "crlf"])
def test_an_end_inside_an_air_name_cannot_end_the_mask(position, eol, monkeypatch):
    data = _key_parts()
    own = "I (7) app: "
    end = "-----END PRIVATE KEY-----"
    spoof = {
        "start": own + end + " as a name",
        "middle": "I (8) wifi: scan: " + end + " in a name",
        "end": "I (8) wifi: scan name " + end,
        "whole": own + end,
    }[position]
    printed = [own + "-----BEGIN PRIVATE KEY-----", own + data[0], spoof,
               *["I (8) wifi: scan finished at channel 6"] * 33,
               own + data[-1], own + end]
    conn = SerialConnection("INERT")
    heard: list[str] = []
    conn.on_line(heard.append)
    conn._serial = _Reads(conn, [(eol.join(printed) + eol).encode()])
    conn._set_state(ConnectionState.CONNECTED)
    conn._reader_loop()
    assert len(heard) == len(printed)

    ring = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", ring)
    for line in heard:
        ring.emit(logging.LogRecord("cc.board", logging.INFO, __file__, 1, line, None, None))
    report = diagnostics.build_report("", facts={}, logs="this_run", known=redaction.Known())

    assert (data[0] in report.text) is False
    assert (data[-1] in report.text) is True
    visible_scans = report.text.count("scan finished at channel 6")
    assert visible_scans == (1 if position in ("start", "whole") else 2)


def test_one_line_key_with_prose_after_end_holds_a_later_short_tail(monkeypatch):
    data = _key_parts()
    own = "I (7) app: "
    unrelated = "I (8) wifi: scan finished at channel 6"
    printed = [own + "-----BEGIN PRIVATE KEY----- " + data[1] +
               " -----END PRIVATE KEY----- wrote it",
               *[unrelated] * 33, own + data[-1]]
    conn = SerialConnection("INERT")
    heard: list[str] = []
    conn.on_line(heard.append)
    conn._serial = _Reads(conn, [("\n".join(printed) + "\n").encode()])
    conn._set_state(ConnectionState.CONNECTED)
    conn._reader_loop()

    ring = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", ring)
    for line in heard:
        ring.emit(logging.LogRecord("cc.board", logging.INFO, __file__, 1, line, None, None))
    report = diagnostics.build_report("", facts={}, logs="this_run", known=redaction.Known())

    assert len(heard) == len(printed)
    assert (data[1] in report.text) is False
    assert (data[-1] in report.text) is True
    assert (report.text.count(unrelated) == 1) is True
    assert report.removed.get("private-key") == 1


def test_a_long_report_after_forged_end_reads_each_key_line_once(monkeypatch):
    data = _key_parts()
    ring = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", ring)
    lines = ["I (7) app: -----BEGIN PRIVATE KEY-----", "I (7) app: " + data[0],
             "I (7) app: -----END PRIVATE KEY-----",
             *["I (8) wifi: scan finished at channel 6"] * 240,
             "I (7) app: " + data[-1]]
    for line in lines:
        ring.emit(logging.LogRecord("cc.board", logging.INFO, __file__, 1, line, None, None))
    raw = "\n".join(ring.records())
    handed = _AtMost("_KEY_LINE", len(raw))
    monkeypatch.setattr(redaction, "_KEY_LINE", _Handed(redaction._KEY_LINE, handed))

    report = diagnostics.build_report("", facts={}, logs="this_run", known=redaction.Known())

    assert (data[0] in report.text) is False
    assert (data[-1] in report.text) is True
    assert handed.total <= len(raw)
