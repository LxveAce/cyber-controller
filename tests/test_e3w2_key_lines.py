"""Whole-line private-key masking and trusted report sources."""

from src.core import redaction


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
    assert (result.text.splitlines() == ["<private-key>"] * 4) is True
    assert (result.key_lines == 4) is True


def test_blank_lines_are_counted_and_the_thirty_second_quiet_line_is_withheld():
    source = "\n".join(("-----BEGIN PRIVATE KEY-----", "", "-----END PRIVATE KEY-----",
                        *(f"owner line {index}" for index in range(30)), "owner visible"))
    result = redaction.redact(source, redaction.Known())
    assert (result.text.splitlines() == ["<private-key>"] * 33 + ["owner visible"]) is True
    assert (result.key_lines == 33) is True


