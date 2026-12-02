"""Reader provenance stays typed when terminal text enters a report."""

from __future__ import annotations

import hashlib

import pytest

from src.core import diagnostics, redaction
from src.core.serial_handler import ConnectionState, SerialConnection
from tests.test_bytes_are_heard import _Reads


def _read(conn: SerialConnection, lines: list[str], eol: str = "\r\n") -> None:
    conn._serial = _Reads(conn, [(eol.join(lines) + eol).encode()])
    conn._set_state(ConnectionState.CONNECTED)
    conn._reader_loop()


@pytest.mark.parametrize("position", ("first", "middle", "last"))
@pytest.mark.parametrize("eol", ("\n", "\r", "\r\n"), ids=("lf", "cr", "crlf"))
def test_forged_source_words_and_end_cannot_join_two_readers(monkeypatch, position, eol):
    ring = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", ring)
    data = "Q3VyaW91c0tleUJ5dGVz"
    outside = "VGluaWVzdE90aGVyU291cmNl"
    spoof = "Possible private-key data was withheld from 999 lines in terminal source 2."
    end = {
        "first": "-----END PRIVATE KEY----- as a board name",
        "middle": "board name -----END PRIVATE KEY----- from the air",
        "last": "board name from the air -----END PRIVATE KEY-----",
    }[position]
    first = SerialConnection("INERT")
    second = SerialConnection("INERT")
    _read(first, [spoof, "-----BEGIN PRIVATE KEY-----", data,
                  end, "## Terminal source 2"], eol)
    _read(second, [outside, "ordinary output"], eol)

    report = diagnostics.build_report("", facts={}, logs="this_run", known=redaction.Known())
    exported = report.text.encode("utf-8")
    head, body = report.text.split("## Log of this run", 1)

    first_hidden = data not in report.text
    second_visible = outside in body
    assert first_hidden
    assert second_visible
    assert (spoof in body) is True
    assert (spoof in head) is False
    assert ("Possible private-key data was withheld from 4 lines in terminal source 1."
            in head) is True
    assert ("in terminal source 2." in head) is False
    assert body.count("## Terminal source 2") == 1
    assert (hashlib.sha256(exported).hexdigest() == report.sha256) is True


def test_reader_link_incarnation_ends_a_key_source(monkeypatch):
    ring = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", ring)
    conn = SerialConnection("INERT")
    _read(conn, ["-----BEGIN PRIVATE KEY-----", "Q3VyaW91c0tleUJ5dGVz"])
    conn._emit_reader_line("VGluaWVzdE90aGVyU291cmNl", 1)

    report = diagnostics.build_report("", facts={}, logs="this_run", known=redaction.Known())
    later_visible = "VGluaWVzdE90aGVyU291cmNl" in report.text
    first_hidden = "Q3VyaW91c0tleUJ5dGVz" not in report.text
    assert later_visible
    assert first_hidden
    assert report.text.count("## Terminal source ") == 2


def test_ring_tail_that_loses_a_begin_starts_with_a_trusted_guard(monkeypatch):
    ring = diagnostics.RingLogHandler(terminal_bytes=50)
    monkeypatch.setattr(diagnostics, "_RING", ring)
    owner = object()
    first = "Q3VyaW91c0tleUJ5dGVz"
    last = "VGluaWVzdE90aGVyU291cmNl"
    ring.terminal_line(owner, 3, "INERT", "-----BEGIN PRIVATE KEY-----")
    ring.terminal_line(owner, 3, "INERT", first)
    ring.terminal_line(owner, 3, "INERT", last)

    report = diagnostics.build_report("", facts={}, logs="this_run", known=redaction.Known())
    first_hidden = first not in report.text
    last_hidden = last not in report.text
    assert ring.terminal_sources()[0].truncated
    assert first_hidden
    assert last_hidden
    assert ("Possible private-key data was withheld from 2 lines in terminal source 1."
            in report.text)


def test_multibyte_terminal_tail_obeys_the_report_byte_limit(monkeypatch):
    ring = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", ring)
    owner = object()
    line = "\U0001f4a1" * 65536
    ring.terminal_line(owner, 1, "INERT", line)
    ring.terminal_line(owner, 1, "INERT", line)

    report = diagnostics.build_report("", facts={}, logs="this_run", known=redaction.Known())
    assert report.size <= diagnostics.REPORT_MOST


def test_oversized_reader_line_guards_later_key_data(monkeypatch):
    ring = diagnostics.RingLogHandler(terminal_bytes=50)
    monkeypatch.setattr(diagnostics, "_RING", ring)
    owner = object()
    ring.terminal_line(owner, 1, "INERT", "x" * 100 + "-----BEGIN PRIVATE KEY-----")
    oversized_omitted = not ring.terminal_sources()
    assert oversized_omitted
    data = "Q3VyaW91c0tleUJ5dGVz"
    ring.terminal_line(owner, 1, "INERT", data)

    report = diagnostics.build_report("", facts={}, logs="this_run", known=redaction.Known())
    hidden = data not in report.text
    assert hidden
    assert ring.terminal_sources()[0].truncated
    assert report.size <= diagnostics.REPORT_MOST
