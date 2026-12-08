"""A key's possible data remains guarded to the end of its source."""

from __future__ import annotations

import logging

import pytest

from src.core import diagnostics, redaction


OPENING = "-----BEGIN PRIVATE KEY-----"
FIRST = "QmFzZTY0RGF0YVhY"
LATER = "U29tZU90aGVyRGF0YQ=="
DRESS = "2026-12-02 00:00:00 INFO "


def _no_data_run(value: str, output: str, label: str) -> None:
    if any(value[at:at + 4] in output for at in range(len(value) - 3)):
        pytest.fail(label, pytrace=False)


@pytest.mark.parametrize("quiet_count", (32, 33, 100, 5000))
@pytest.mark.parametrize("quiet_line", (
    "board is waiting now",
    "192.168.4.55",
    DRESS + "192.168.4.55",
    "00 11 22 33 44 55 66 77",
))
@pytest.mark.parametrize("data_dress", ("", DRESS))
def test_later_key_data_after_quiet_gap_is_withheld(
    quiet_count: int, quiet_line: str, data_dress: str,
) -> None:
    source = "\n".join((DRESS + OPENING, DRESS + FIRST,
                        *(quiet_line for _ in range(quiet_count)), data_dress + LATER))
    done = redaction.redact(source, redaction.Known())
    _no_data_run(LATER, done.text,
                 f"quiet={quiet_count} shape={len(quiet_line)} dressed={bool(data_dress)}")


def test_later_short_data_in_the_first_dress_reopens_the_stretch() -> None:
    short = "QmFzZTY0"
    source = "\n".join((DRESS + OPENING, DRESS + FIRST,
                        *("board is waiting now" for _ in range(40)),
                        DRESS + short, *("owner words here" for _ in range(33))))
    done = redaction.redact(source, redaction.Known())
    if short in done.text:
        pytest.fail("short dressed data after quiet gap leaked", pytrace=False)
    assert done.key_lines == 67
    assert done.text.count("board is waiting now") == 8
    assert done.text.count("owner words here") == 1


def test_six_dash_opening_keeps_short_dressed_data_after_gap() -> None:
    short = "QmFzZTY0"
    source = "\n".join((DRESS + "------BEGIN PRIVATE KEY------",
                        *("board is waiting now" for _ in range(40)), DRESS + short))
    done = redaction.redact(source, redaction.Known())
    if short in done.text:
        pytest.fail("six-dash opening lost short dressed data", pytrace=False)


@pytest.mark.parametrize("first_is_real", (True, False))
def test_second_key_after_quiet_gap_starts_and_counts_once(first_is_real: bool) -> None:
    lines = [OPENING]
    if first_is_real:
        lines.append(FIRST)
    lines += ["owner words here"] * 40 + [OPENING, LATER]
    done = redaction.redact("\n".join(lines), redaction.Known())
    _no_data_run(LATER, done.text, f"first_real={first_is_real} later key leaked")
    assert done.key_lines == (36 if first_is_real else 35)
    assert done.removed.get("private-key") == 2


def test_key_reach_stays_inside_one_source() -> None:
    first = redaction.redact(OPENING + "\n" + FIRST, redaction.Known())
    second = redaction.redact(LATER, redaction.Known())
    assert first.key_lines == 2
    assert second.key_lines == 0
    if LATER not in second.text:
        pytest.fail("next source lost data-shaped text", pytrace=False)


def test_address_lines_inside_key_stretch_use_key_mark_and_count() -> None:
    source = "\n".join((OPENING, *("192.168.4.55" for _ in range(32))))
    done = redaction.redact(source, redaction.Known())
    assert done.key_lines == 33
    assert done.text.count("<key>") == 33
    assert done.text.count("<address>") == 0

    report = diagnostics.build_report(source, facts={}, logs="none", known=redaction.Known())
    assert "withheld from 33 lines in your description." in report.text
    assert ("possible key-data lines and up to 32 lines after each are withheld wherever "
            "they occur in that source.") in report.text


def test_final_line_end_does_not_add_a_key_line(monkeypatch: pytest.MonkeyPatch) -> None:
    ring = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", ring)
    ring.emit(logging.makeLogRecord({"name": "test", "levelno": logging.INFO,
                                     "levelname": "INFO", "msg": OPENING + "\n" + FIRST + "\n",
                                     "args": ()}))
    report = diagnostics.build_report("", facts={}, logs="this_run", known=redaction.Known())
    head, body = report.text.split("## Log of this run", 1)
    assert "withheld from 2 lines in the log of this run." in head
    assert body.count("<key>") == 2


@pytest.mark.parametrize("opening", ("-----begin private key-----", "---BEGIN PRIVATE KEY---"))
def test_unknown_first_line_forms_start_no_stretch(opening: str) -> None:
    done = redaction.redact(opening + "\n" + FIRST, redaction.Known())
    assert done.key_lines == 0


def test_short_data_in_another_dress_is_a_known_limit() -> None:
    other = "[other task] QmFzZTY0"
    done = redaction.redact("\n".join((DRESS + OPENING, *(other for _ in range(40)))),
                            redaction.Known())
    assert done.key_lines == 33
    assert done.text.count(other) == 8
