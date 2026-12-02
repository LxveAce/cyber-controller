from __future__ import annotations

import logging

import pytest

from src.core import diagnostics, redaction


def _parts() -> list[str]:
    return ["UXJpYWRuZVJldmlldzAx", "VGVzdEtleUJ5dGVzMDI=", "Wjk3PQ=="]


def _no_run(text: str, parts: list[str]) -> bool:
    return not any(part[at:at + 4] in text for part in parts
                   for at in range(len(part) - 3))


@pytest.mark.parametrize("tail", ["VGVzdA", "VGVzdA=="], ids=["unpadded", "padded"])
@pytest.mark.parametrize("gap", [0, 33])
def test_mixed_short_key_tail_after_end_stays_hidden(tail, gap):
    prefix = "I (7) app: "
    parts = _parts()
    lines = [prefix + "-----BEGIN PRIVATE KEY-----", prefix + parts[0],
             prefix + "-----END PRIVATE KEY-----", *["wifi: scan completed"] * gap,
             prefix + "note: " + tail]

    result = redaction.redact("\n".join(lines), redaction.Known())

    safe = _no_run(result.text, [parts[0], tail])
    assert safe is True
    assert "wifi: scan completed" in result.text or gap == 0


def test_mixed_long_key_line_after_end_stays_hidden():
    prefix = "I (7) app: "
    parts = _parts()
    lines = [prefix + "-----BEGIN PRIVATE KEY-----", prefix + parts[0],
             prefix + "-----END PRIVATE KEY-----", prefix + "key bytes: " + parts[1],
             prefix + parts[2]]

    result = redaction.redact("\n".join(lines), redaction.Known())

    safe = _no_run(result.text, parts)
    assert safe is True


def test_plain_prose_and_other_dress_stay_visible_after_end():
    prefix = "I (7) app: "
    lines = [prefix + "-----BEGIN PRIVATE KEY-----", prefix + _parts()[0],
             prefix + "-----END PRIVATE KEY-----", prefix + "firmware ready",
             "D (2) other: scan finished"]

    result = redaction.redact("\n".join(lines), redaction.Known())

    assert "firmware ready" in result.text
    assert "D (2) other: scan finished" in result.text


def test_second_key_in_other_dress_keeps_its_short_tail():
    parts = _parts()
    next_key = "S2V5TnVtYmVyVHdvRGF0YQ=="
    first, second = "I (7) app: ", "D (2) other: "
    begin, end = "-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----"
    lines = [first + begin, first + parts[0], first + end,
             first + parts[1], second + begin, second + next_key,
             second + parts[2], second + end, first + parts[2]]

    result = redaction.redact("\n".join(lines), redaction.Known())

    safe = _no_run(result.text, [*parts, next_key])
    assert safe is True
    assert result.removed.get("private-key") == 2


def test_report_says_how_many_possible_key_lines_each_known_section_lost(monkeypatch):
    prefix = "I (7) app: "
    ring = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", ring)
    note = "-----BEGIN PRIVATE KEY----- " + _parts()[0] + " -----END PRIVATE KEY-----"
    records = [prefix + "-----BEGIN PRIVATE KEY-----",
               prefix + "-----END PRIVATE KEY-----",
               *(prefix + f"A{number:08x}B{number:08x}" for number in range(5))]
    for record in records:
        ring.emit(logging.LogRecord("cc.board", logging.INFO, __file__, 1,
                                   record, None, None))

    report = diagnostics.build_report(note, facts={}, logs="this_run", known=redaction.Known())

    note_count = "Possible private-key data was withheld from 1 line in your description."
    log_count = "Possible private-key data was withheld from 7 lines in the log of this run."
    has_note = note_count in report.text
    has_log = log_count in report.text
    assert has_note is True
    assert has_log is True
    safe = _no_run(report.text, _parts()[:1])
    assert safe is True
