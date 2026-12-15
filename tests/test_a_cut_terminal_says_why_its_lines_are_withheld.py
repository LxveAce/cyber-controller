"""A report whose terminal lines were let go says why their data-shaped lines are withheld.

Every key line here is drawn from letters by the test and is no key.
"""

from __future__ import annotations

import random

import pytest

from src.core import diagnostics, redaction

BEGIN = "-----BEGIN PRIVATE KEY-----"
AFTER_A_BEGIN = ("After a private key begins, possible key-data lines and up to 32 lines after "
                 "each are withheld wherever they occur in that source.")
WAY = ("To make a report without this, close Cyber Controller and open it again. It keeps the "
       "last 500 terminal lines, up to 128 KiB, for a report, and withholds nothing for this "
       "reason until it lets one go.")


def _cut(source: str) -> str:
    return ("The oldest terminal lines were let go to keep the report small, and a private key "
            "may have begun in one of them. No first line of a private key is in what was kept "
            f"of {source}, but possible key-data lines and up to 32 lines after each are "
            "withheld there as if one had begun.")


def _counted(count: int, source: str) -> str:
    return f"Possible private-key data was withheld from {count} lines in {source}."


def _data(count: int) -> list[str]:
    rng = random.Random(81208)
    return ["".join(rng.choices("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz+/", k=24))
            for _ in range(count)]


@pytest.fixture
def ring(monkeypatch) -> diagnostics.RingLogHandler:
    ring = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", ring)
    return ring


def _head(ring: diagnostics.RingLogHandler) -> tuple[diagnostics.Report, list[str]]:
    report = diagnostics.build_report("", facts={}, logs="this_run", known=redaction.Known())
    return report, report.text.split("\n\n", 1)[0].split("\n")


def test_a_terminal_whose_begin_was_let_go_says_so_and_counts_no_key(ring):
    owner = object()
    data = _data(500)
    ring.terminal_line(owner, 1, "INERT", BEGIN)
    for line in data:
        ring.terminal_line(owner, 1, "INERT", line)

    report, head = _head(ring)

    assert ring.terminal_sources()[0].truncated
    assert not any(line in report.text for line in data)
    assert head[3:] == [
        "Nothing private that the app knows of was found.",
        _cut("terminal source 1"), _counted(500, "terminal source 1"), WAY,
        "The app cannot take out a name or a secret it was never told, written in a form it does "
        "not know. Read the report before you send it."]
    assert AFTER_A_BEGIN not in report.text
    assert "private-key" not in report.removed


def test_a_cut_terminal_that_kept_a_begin_says_a_key_began_and_counts_it(ring):
    owner = object()
    data = _data(500)
    for line in [*data[:-2], BEGIN, *data[-2:]]:
        ring.terminal_line(owner, 1, "INERT", line)

    report, head = _head(ring)

    assert ring.terminal_sources()[0].truncated
    assert head[3:6] == ["Taken out before you saw it: 1 private key.", AFTER_A_BEGIN,
                         _counted(500, "terminal source 1")]
    assert report.removed == {"private-key": 1}
    assert "The oldest terminal lines were let go" not in report.text
    assert WAY not in report.text


def test_a_cut_source_and_a_source_with_a_begin_are_each_said_in_their_place(ring):
    cut, kept = object(), object()
    data = _data(500)
    ring.terminal_line(cut, 1, "INERT", BEGIN)
    for line in data[:499]:
        ring.terminal_line(cut, 1, "INERT", line)
    ring.terminal_line(kept, 1, "INERT", BEGIN)
    ring.terminal_line(kept, 1, "INERT", data[499])

    report, head = _head(ring)

    assert not any(line in report.text for line in data)
    assert head[3:8] == ["Taken out before you saw it: 1 private key.", AFTER_A_BEGIN,
                         _cut("terminal source 1"), _counted(498, "terminal source 1"),
                         _counted(2, "terminal source 2")]
    assert head[8] == WAY
    assert report.removed == {"private-key": 1}


def test_a_terminal_that_was_never_cut_says_nothing_of_a_cut(ring):
    owner = object()
    data = _data(10)
    for line in [BEGIN, *data]:
        ring.terminal_line(owner, 1, "INERT", line)

    report, head = _head(ring)

    assert not ring.terminal_sources()[0].truncated
    assert head[3:6] == ["Taken out before you saw it: 1 private key.", AFTER_A_BEGIN,
                         _counted(11, "terminal source 1")]
    assert "The oldest terminal lines were let go" not in report.text
    assert WAY not in report.text


def test_a_cut_terminal_that_kept_no_line_a_key_could_hold_says_nothing_of_a_cut(ring):
    owner = object()
    ring.terminal_line(owner, 1, "INERT", "x" * (128 * 1024 + 1))
    ring.terminal_line(owner, 1, "INERT", "")

    report, head = _head(ring)

    assert ring.terminal_sources()[0].truncated
    assert head[3] == "Nothing private that the app knows of was found."
    assert "The oldest terminal lines were let go" not in report.text
    assert WAY not in report.text


@pytest.mark.parametrize("lines, size, cut", [(500, 1, False), (501, 1, True),
                                              (2, 64 * 1024, False), (3, 64 * 1024, True)])
def test_the_ring_keeps_what_the_words_say_and_lets_the_rest_go(ring, lines, size, cut):
    owner = object()
    for _ in range(lines):
        ring.terminal_line(owner, 1, "INERT", "x" * size)

    kept = ring.terminal_sources()[0]

    assert kept.truncated is cut
    assert len(kept.lines) == min(lines, 500, 128 * 1024 // size)


def test_a_pass_that_goes_on_leaves_the_cut_sources_of_the_one_it_came_from():
    handed = diagnostics._Pass(redaction.Known())
    going_on = handed.going_on()

    going_on(diagnostics._Source("terminal source 1", "QUJDREVGR0hJSktMTU5PUA", truncated=True))

    assert going_on.cut_only == {"terminal source 1"}
    assert handed.cut_only == set()
