"""A forged key END read as serial text cannot expose later bytes in a report."""

from __future__ import annotations

import hashlib
import logging

import pytest

from src.core import diagnostics, redaction
from src.core.serial_handler import ConnectionState, SerialConnection
from tests.test_bytes_are_heard import _Reads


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

    assert not any(part in report.text or part.encode() in exported for part in data)
    assert report.text.count(unrelated) == gap + 1
    assert counts.removed.get("private-key") == 1
    assert counts.key_lines >= len(data)
    assert hashlib.sha256(exported).hexdigest() == report.sha256


@pytest.mark.parametrize("position", ["start", "middle", "end", "whole"])
def test_an_end_inside_an_air_name_cannot_end_the_mask(position, monkeypatch):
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
    conn._serial = _Reads(conn, [("\n".join(printed) + "\n").encode()])
    conn._set_state(ConnectionState.CONNECTED)
    conn._reader_loop()
    assert len(heard) == len(printed)

    ring = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", ring)
    for line in heard:
        ring.emit(logging.LogRecord("cc.board", logging.INFO, __file__, 1, line, None, None))
    report = diagnostics.build_report("", facts={}, logs="this_run", known=redaction.Known())

    assert not any(part in report.text for part in data)
    assert report.text.count("scan finished at channel 6") == 33
