"""A diagnostics report is made once: the text a person reads is the text that is saved, with its
SHA-256 and its size. What it takes out and what it could not look for is said in it.

No board, no port, no network. The ring is one of the test's own, put in the module's place and
taken out again. The home folder and the user are handed in, never read from this computer.
"""

from __future__ import annotations

import dataclasses
import hashlib
import logging
from datetime import datetime, timezone

import pytest

from src.core import diagnostics
from src.core.diagnostics import Report, build_report
from src.core.redaction import Known

NOW = datetime(2026, 11, 23, 14, 5, 9, tzinfo=timezone.utc)
HOST = Known(user_names=("robin",), computer_names=("deskbox",), homes=("C:\\Users\\robin",))


@pytest.fixture
def ring(monkeypatch):
    handler = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", handler)
    return handler


def said(ring, message, level=logging.INFO):
    record = logging.LogRecord("cc.test", level, __file__, 1, message, None, None)
    record.created, record.msecs = NOW.timestamp(), 0
    ring.emit(record)


def report(note="it broke", *, facts=None, logs="this_run", known=HOST, now=NOW) -> Report:
    return build_report(note, facts=facts or {}, logs=logs, known=known, now=now)


def test_the_same_inputs_give_the_same_text_and_a_later_record_is_not_in_it(ring):
    said(ring, "flash started on the board")
    first = report()
    said(ring, "a record logged after the report was made")

    assert "flash started on the board" in first.text
    assert "a record logged after" not in first.text
    ring.clear()
    said(ring, "flash started on the board")
    again = report()
    assert (again.text, again.sha256) == (first.text, first.sha256)


def test_the_hash_and_the_size_are_of_the_text_as_utf8(ring):
    said(ring, "Grüße from the board")
    made = report("é" * 10)
    data = made.text.encode("utf-8")
    assert made.sha256 == hashlib.sha256(data).hexdigest()
    assert made.size == len(data) > len(made.text)


def test_a_note_over_four_thousand_characters_is_refused(ring):
    assert "x" * 4000 in report("x" * 4000).text
    with pytest.raises(ValueError, match="^too_long$"):
        report("x" * 4001)


def test_a_note_is_kept_as_typed_and_taken_through_the_redactor(ring):
    note = "  Flashing failed.\n\n  Mail robin@example.org, log in C:\\Users\\robin\\cc.log  "
    text = report(note).text
    assert "  Flashing failed.\n\n  Mail <email>, log in ~\\cc.log  \n" in text
    assert "robin" not in text


@pytest.mark.parametrize("note", ["", " \n\t "])
def test_an_empty_note_says_none_was_given(ring, note):
    assert "## What happened\n(no description given)\n" in report(note).text


def facts_of(text: str) -> list[str]:
    section = text.split("## This computer and this app\n", 1)[1]
    return section.split("\n\n", 1)[0].splitlines()


def test_the_facts_on_the_list_are_written_one_a_line_and_the_others_only_named(ring):
    lines = facts_of(report(facts={"ui": "web", "devices": 2, "wifi_password": "hunter2xyz",
                                   "connected": {"COM3": "marauder"}, "renderer": None}).text)
    assert lines == [
        "app: Cyber Controller",
        "devices: 2",
        "frozen: false",
        f"platform: {diagnostics.platform.platform()}",
        f"python: {diagnostics.platform.python_version()}",
        "renderer: null",
        "ui: web",
        f"version: {diagnostics.__version__}",
        "Not included: connected, wifi_password",
    ]


def test_every_fact_of_the_list_is_written_and_no_other(ring):
    given = {name: f"v-{name}" for name in diagnostics.REPORT_FACTS}
    assert sorted(facts_of(report(facts=given).text)) == sorted(
        f"{name}: v-{name}" for name in diagnostics.REPORT_FACTS)
    assert diagnostics.REPORT_FACTS == ("app", "version", "platform", "python", "frozen", "ui",
                                        "renderer", "devices", "connected", "ports")


def test_a_fact_the_caller_gives_stands_over_the_one_the_report_adds(ring):
    lines = facts_of(report(facts={"version": "9.9", "frozen": True}).text)
    assert "version: 9.9" in lines and "frozen: true" in lines
    assert f"version: {diagnostics.__version__}" not in lines


def test_a_fact_left_out_keeps_its_value_out_of_the_whole_report(ring):
    text = report(facts={"connected": {"COM3": "marauder"}, "target": "Home Net 5G"}).text
    assert "Not included: connected, target" in text
    assert "marauder" not in text and "Home Net 5G" not in text


def test_with_no_fact_left_out_no_line_names_any(ring):
    assert "Not included" not in report(facts={"ui": "web"}).text


def test_the_facts_are_taken_through_the_redactor(ring):
    lines = facts_of(report(facts={"ports": "COM3, /dev/ttyUSB0", "ui": "robin"}).text)
    assert "ports: <port-1>, <port-2>" in lines and "ui: <user>" in lines


def test_the_log_of_this_run_is_the_newest_three_hundred_records_of_the_ring(ring):
    for number in range(400):
        said(ring, f"record {number:03d} of the run")
    text = report(logs="this_run").text
    log = text.split("## Log of this run\n", 1)[1]
    assert [line.endswith(f"record {n:03d} of the run")
            for n, line in zip(range(100, 400), log.splitlines())] == [True] * 300
    assert len(log.splitlines()) == 300
    assert "record 099" not in text


@pytest.mark.parametrize("installed", [True, False])
def test_a_run_that_logged_nothing_says_so(ring, monkeypatch, installed):
    if not installed:
        monkeypatch.setattr(diagnostics, "_RING", None)
    assert report(logs="this_run").text.endswith("## Log of this run\nNothing was logged.\n")


def test_no_log_asked_for_gives_no_log_section(ring):
    said(ring, "flash started on the board")
    text = report(logs="none").text
    assert "## Log" not in text and "## End of the log file" not in text
    assert "flash started" not in text
    assert text.endswith(f"version: {diagnostics.__version__}\n")


def test_a_port_is_the_same_mark_in_every_section(ring):
    said(ring, "opened /dev/cu.usbserial-A50285BI at 115200")
    said(ring, "opened COM7 at 115200")
    text = report("It stopped on /dev/cu.usbserial-A50285BI, then COM7.",
                  facts={"ports": "COM7"}).text
    assert "It stopped on <port-1>, then <port-2>." in text
    assert "ports: <port-2>" in text
    assert "opened <port-1> at 115200" in text and "opened <port-2> at 115200" in text
    assert "A50285BI" not in text


def test_colour_codes_are_taken_out_before_anything_else(ring):
    text = report("pasted: \x1b[33mCOM9\x1b[0m busy, \x1b[1;31mpassword=hunter2\x1b[0m").text
    assert "pasted: <port-1> busy, password=<secret>\n" in text
    assert "\x1b" not in text and "hunter2" not in text


def test_the_report_keeps_what_was_asked_and_when_and_is_not_changed_after(ring):
    made = report(logs="this_run")
    assert (made.logs, made.made_at) == ("this_run", NOW)
    with pytest.raises(dataclasses.FrozenInstanceError):
        made.text = "something else"  # type: ignore[misc]
