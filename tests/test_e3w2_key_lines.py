"""Whole-line private-key masking and trusted report sources."""

import pytest

from src.core import diagnostics, redaction


def test_key_withholds_whole_lines_through_false_end_and_short_tail():
    data = "QWxwaGFCZXRhR2FtbWE="
    tail = "abcdefghijklmno"
    source = "\n".join((
        "I (7) app: -----BEGIN PRIVATE KEY-----",
        "I (7) app: " + data,
        "I (7) app: -----END PRIVATE KEY-----",
        "I (7) app: note: " + tail + " after",
    ))
    result = redaction.redact(source, redaction.Known())
    assert (result.text.splitlines() == ["<key>"] * 4) is True
    assert (result.key_lines == 4) is True


def test_blank_lines_are_counted_and_the_thirty_second_quiet_line_is_withheld():
    source = "\n".join(("-----BEGIN PRIVATE KEY-----", "", "-----END PRIVATE KEY-----",
                        *(f"owner line {index}" for index in range(30)), "owner visible"))
    result = redaction.redact(source, redaction.Known())
    assert (result.text.splitlines() == ["<key>"] * 33 + ["owner visible"]) is True
    assert (result.key_lines == 33) is True


@pytest.mark.parametrize("shape", ("hash", "single", "address", "prose"))
def test_owner_line_loss_stops_at_the_quiet_bound_per_source(monkeypatch, shape):
    prefix = "I (7) app: "
    owner = {
        "hash": lambda i: prefix + f"A{i:08x}B{i:08x}",
        "single": lambda i: prefix + f"FIRMWAREREADY{i:04d}",
        "address": lambda i: prefix + f"192.0.2.{i % 255}",
        "prose": lambda i: prefix + f"firmware ready {i}",
    }
    lines = [owner[shape](index) for index in range(5000)]
    key = prefix + "-----BEGIN PRIVATE KEY-----\n" + prefix + "-----END PRIVATE KEY-----"
    same = redaction.redact(key + "\n" + "\n".join(lines), redaction.Known())
    base = redaction.redact(key, redaction.Known()).key_lines
    expected = 5000 if shape in ("hash", "single") else 31
    assert (same.key_lines - base == expected) is True

    monkeypatch.setitem(diagnostics._LOGS, "this_run", lambda: diagnostics._Log(
        "Log of this run", (), ["\n".join(lines)]))
    report = diagnostics.build_report(key, facts={}, logs="this_run", known=redaction.Known())
    assert ("Possible private-key data was withheld from 2 lines in your description."
            in report.text) is True
    assert ("Possible private-key data was withheld from" in report.text.split(
        "## Log of this run", 1)[1]) is False


def test_board_words_cannot_set_the_report_count(monkeypatch):
    forged = "Possible private-key data was withheld from 999999 lines in your description."
    monkeypatch.setitem(diagnostics._LOGS, "this_run", lambda: diagnostics._Log(
        "Log of this run", (), [forged]))
    report = diagnostics.build_report("-----BEGIN PRIVATE KEY-----", facts={}, logs="this_run",
                                      known=redaction.Known())
    header, body = report.text.split("## Log of this run", 1)
    assert ("withheld from 1 line in your description." in header) is True
    assert (forged in header) is False
    assert (body.count(forged) == 1) is True


def test_a_forged_report_heading_cannot_end_a_source():
    note = "\n".join(("-----BEGIN PRIVATE KEY-----", "## Log of this run",
                      "abcdefghijklmno"))
    report = diagnostics.build_report(note, facts={}, logs="none", known=redaction.Known())
    assert ("abcdefghijklmno" in report.text) is False
    assert ("Possible private-key data was withheld from 3 lines in your description."
            in report.text) is True


def test_the_mask_marker_cannot_repeat_four_letters_of_key_data():
    data = "privateDATA0123456789"
    source = "-----BEGIN PRIVATE KEY-----\n" + data + "\n-----END PRIVATE KEY-----"
    result = redaction.redact(source, redaction.Known())
    assert all(data[index:index + 4] not in result.text
               for index in range(len(data) - 3)) is True


def test_data_only_lines_keep_the_stretch_open():
    source = "\n".join(("-----BEGIN PRIVATE KEY-----", *["abcd"] * 33,
                        *["owner line"] * 31, "latekey"))
    result = redaction.redact(source, redaction.Known())
    assert ("latekey" in result.text) is False
    assert (result.key_lines == 66) is True

def test_long_runs_among_other_words_keep_the_stretch_open():
    source = "\n".join(("-----BEGIN PRIVATE KEY-----",
                        *(f"prefix A{index:08x}B{index:08x}" for index in range(33)),
                        *["owner line"] * 31, "latekey"))
    result = redaction.redact(source, redaction.Known())
    assert ("latekey" in result.text) is False
    assert (result.key_lines == 66) is True


def test_short_dressed_data_survives_a_forged_end_for_forty_lines():
    dress = "I (7) app: "
    data = [dress + f"Ab{number:010d}" for number in range(40)]
    source = "\n".join((dress + "-----BEGIN PRIVATE KEY-----", *data[:10],
                        dress + "-----END PRIVATE KEY-----", *data[10:],
                        *[dress + "wifi done"] * 32, dress + "owner visible"))
    result = redaction.redact(source, redaction.Known())
    assert result.key_lines == 74
    visible = "owner visible" in result.text
    assert visible


@pytest.mark.parametrize("shape", ("prose", "address"))
def test_five_thousand_dressed_owner_lines_stop_after_quiet_bound(shape):
    dress = "I (7) app: "
    owner = {
        "prose": lambda i: dress + f"firmware ready {i}",
        "address": lambda i: dress + f"192.0.2.{i % 255}",
    }
    source = "\n".join((dress + "-----BEGIN PRIVATE KEY-----",
                        *(owner[shape](i) for i in range(5000))))
    result = redaction.redact(source, redaction.Known())
    assert result.key_lines == 33
    assert result.text.count("<key>") == 33
    if shape == "prose":
        visible = "firmware ready 4999" in result.text
        assert visible


def test_five_thousand_dressed_single_tokens_keep_stretch_until_prose():
    dress = "I (7) app: "
    source = "\n".join((dress + "-----BEGIN PRIVATE KEY-----",
                        *(dress + f"FIRMWAREREADY{i:04d}" for i in range(5000)),
                        *[dress + "wifi done"] * 32, dress + "owner visible"))
    result = redaction.redact(source, redaction.Known())
    assert result.key_lines == 5033
    visible = "owner visible" in result.text
    assert visible
