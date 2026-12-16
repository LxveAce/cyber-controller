"""Synthetic tag reports exercise parsing without a reader or network access."""

import pytest

from src.core.toolkit.tag_records import MAX_MESSAGE, normalize_report, parse_ndef


def _record(payload: bytes, record_type: bytes, *, first: bool, last: bool) -> bytes:
    flags = 0x11 | (0x80 if first else 0) | (0x40 if last else 0)
    return bytes((flags, len(record_type), len(payload))) + record_type + payload


def test_multi_record_tag_keeps_reader_revision_separate_and_masks_id(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Tag values must remain inert")

    monkeypatch.setattr("webbrowser.open", forbidden)
    monkeypatch.setattr("socket.create_connection", forbidden)
    message = (
        _record(b"\x02enHello", b"T", first=True, last=False)
        + _record(b"\x04example.org/page", b"U", first=False, last=True)
    )
    report = normalize_report({
        "reader": "proxmark3", "reader_variant": "RDV4", "reader_revision": "r17",
        "technology": "nfc", "tag_type": "Type 2", "id": "04:A1:B2:C3:D4:E5:F6",
        "ndef": message,
    })
    assert report.masked_id == "**********E5F6"
    assert report.reader_revision == "r17"
    assert report.compatibility_verified is False
    assert report.ndef_status == "parsed"
    assert [(r.kind, r.value, r.language) for r in report.records] == [
        ("text", "Hello", "en"), ("uri", "https://example.org/page", None),
    ]
    assert "04A1" not in repr(report)


def test_truncated_length_and_oversize_are_distinct():
    base = {"reader": "pm0", "reader_variant": "reported PM0", "technology": "nfc"}
    truncated = normalize_report({**base, "ndef": b"\xd1\x01\x08T\x02enx"})
    oversized = normalize_report({**base, "ndef": b"x" * (MAX_MESSAGE + 1)})
    assert truncated.ndef_status == "malformed"
    assert truncated.records == ()
    assert oversized.ndef_status == "oversize"
    assert oversized.records == ()


def test_unknown_lf_format_is_preserved_as_reported():
    report = normalize_report({
        "reader": "proxmark3", "reader_variant": "Easy", "technology": "lf",
        "reader_revision": "unknown", "lf_format": "vendor 78", "id": "a1b2c3d4",
    })
    assert report.lf_format == "vendor 78"
    assert report.tag_type is None
    assert report.masked_id == "****C3D4"
    assert report.records == ()
    assert report.ndef_status == "absent"
    assert report.compatibility_verified is False


def test_short_identifier_is_still_masked():
    report = normalize_report({"reader": "pm0", "reader_variant": "PM0", "technology": "lf",
                               "lf_format": "unknown", "id": "A1B2"})
    assert report.masked_id == "****A1B2"


@pytest.mark.parametrize("message", [
    b"", b"\xd1\x01", b"\x91\x01\x01T\x00", b"\xf1\x01\x01T\x00",
    b"\xd1\x01\x01T\x40", b"\xd1\x01\x01U\xff",
    b"\xd1\x01\x01T\x00extra",
    b"\xd0\x01\x00T", b"\xd5\x01\x00X",
])
def test_malformed_ndef_never_yields_partial_records(message):
    with pytest.raises(ValueError):
        parse_ndef(message)


def test_unknown_ndef_record_has_no_payload_exposed():
    assert parse_ndef(_record(b"secret", b"X", first=True, last=True))[0].value is None


def test_mixed_technologies_and_unrecognized_reader_are_rejected():
    with pytest.raises(ValueError):
        normalize_report({"reader": "unknown", "reader_variant": "x", "technology": "nfc"})
    with pytest.raises(ValueError):
        normalize_report({"reader": "pm0", "reader_variant": "x", "technology": "lf",
                          "lf_format": "unknown", "ndef": b"data"})
