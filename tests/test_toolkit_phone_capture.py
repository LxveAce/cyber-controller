import struct
from dataclasses import asdict

import pytest

from src.core.toolkit import phone_capture
from src.core.toolkit.phone_capture import review_phone_capture
from src.core.toolkit.phone_survey import read_phone_survey


def _header(*, magic=0xA1B2C3D4, endian="<", snaplen=1024, link=105, reserved=0):
    return struct.pack(endian + "IHHIIII", magic, 2, 4, reserved, 0, snaplen, link)


def _record(us, body=b"private data", original=None):
    size = len(body)
    lengths = size, size if original is None else original
    return struct.pack("<IIII", *divmod(us, 1_000_000), *lengths) + body


def _survey(*times, ref="private run"):
    header = (
        "uptime_ms,radio,address,address_type,channel,rssi_dbm,family,confidence,name,evidence\n"
    )
    rows = "".join(
        f'{t},WiFi,02:00:00:00:00:01,0,1,-40,"Example",1,"private",""\n' for t in times
    )
    return read_phone_survey(header + rows, recording_ref=ref)


def test_review_counts_bytes_and_shortened_frames_without_decoding():
    data = _header() + _record(999_999) + _record(1_000_001, b"x" * 1024, 1200)
    review = review_phone_capture(data)
    assert review.records == 2
    assert review.truncated_records == 1
    assert (review.captured_bytes, review.original_bytes) == (1036, 1212)
    assert review.precision_us == 1
    assert review.clock_basis == "Device uptime at reception"
    assert review.duration_us == 2
    assert review.survey_rows is None
    assert "No survey" in review.pairing_uncertainty
    assert review == review_phone_capture(data.replace(b"private data", b"\xff" * 12))


def test_shared_session_and_confirmed_clock_allow_only_summary_comparison():
    review = review_phone_capture(
        _header() + _record(123_456) * 2,
        survey=_survey(123, 123, 456),
        recording_ref="private run",
        shared_uptime_confirmed=True,
    )
    assert review.duration_us == review.uptime_decreases == 0
    assert review.survey_rows == 3
    assert review.survey_precision_ms == 1
    assert "overlap" in review.pairing_uncertainty
    assert "private" not in str(asdict(review))


@pytest.mark.parametrize("ref,confirmed,reason", [
    (None, True, "session"),
    ("other/recon-00001.csv", True, "session"),
    ("private/recon-00001.csv", False, "clock"),
])
def test_filename_and_similar_times_cannot_establish_pairing(ref, confirmed, reason):
    review = review_phone_capture(
        _header() + _record(5_000_000),
        survey=_survey(5000, ref="private/recon-00001.csv"),
        recording_ref=ref,
        shared_uptime_confirmed=confirmed,
    )
    assert review.survey_rows is review.survey_precision_ms is None
    assert reason in review.pairing_uncertainty
    assert "private" not in str(asdict(review))


@pytest.mark.parametrize("times,reason", [
    ((), "save time"),
    (("",), "save time"),
    ((1, ""), "save time"),
    ((100, 20), "decreased"),
])
def test_unreliable_survey_clock_prevents_comparison(times, reason):
    review = review_phone_capture(
        _header() + _record(1000),
        survey=_survey(*times),
        recording_ref="private run",
        shared_uptime_confirmed=True,
    )
    assert review.survey_rows is None
    assert reason in review.pairing_uncertainty


def test_clock_reset_inside_capture_invalidates_span_even_if_last_time_is_later():
    data = _header() + _record(8000) + _record(0) + _record(9000)
    review = review_phone_capture(
        data, survey=_survey(9), recording_ref="private run", shared_uptime_confirmed=True
    )
    assert review.records == 3
    assert review.uptime_decreases == 1
    assert review.duration_us is review.survey_rows is None
    assert "decreased" in review.pairing_uncertainty


def test_no_guess_about_survey_wrap_or_epoch():
    wrap = (1 << 32) * 1000
    review = review_phone_capture(
        _header() + _record(wrap - 1) + _record(wrap),
        survey=_survey(0),
        recording_ref="private run",
        shared_uptime_confirmed=True,
    )
    assert review.duration_us == 1
    assert review.survey_rows is None
    assert "wrap" in review.pairing_uncertainty


def test_empty_capture_has_no_duration_or_match():
    review = review_phone_capture(
        _header(), survey=_survey(0), recording_ref="private run", shared_uptime_confirmed=True
    )
    assert review.records == 0
    assert review.duration_us is review.survey_rows is None


@pytest.mark.parametrize("data,reason", [
    ("private.pcap", "bytes"),
    (b"private", "incomplete"),
    (b"private" * 5, "magic"),
    (_header(link=1), "link type"),
    (_header(snaplen=65535), "snapshot"),
    (_header(magic=0xA1B23C4D), "microsecond"),
    (_header(endian=">"), "little-endian"),
    (_header(reserved=1), "reserved"),
    (_header() + _record(10, b""), "empty"),
    (_header() + _record(10, original=1), "length"),
    (_header() + _record(10, b"a" * 1025), "length"),
    (_header() + struct.pack("<IIII", 0, 1_000_000, 12, 12), "timestamp"),
    (_header() + _record(10) + b"private", "incomplete"),
    (_header() + _record(10) + _record(20)[:-1], "incomplete"),
])
def test_refuses_incompatible_or_incomplete_files_privately(data, reason):
    with pytest.raises(ValueError, match=reason) as error:
        review_phone_capture(data, recording_ref="private run")
    assert "private" not in str(error.value)


@pytest.mark.parametrize("ref", [" ", "private\n", "private" * 40])
def test_invalid_references_stay_private(ref):
    with pytest.raises(ValueError, match="recording reference") as error:
        review_phone_capture(_header(), recording_ref=ref)
    assert "private" not in str(error.value)


def test_size_and_record_limits_reject_whole_files(monkeypatch):
    data = _header() + _record(0)
    monkeypatch.setattr(phone_capture, "_RECORD_LIMIT", 1)
    assert review_phone_capture(data).records == 1
    with pytest.raises(ValueError, match="record limit"):
        review_phone_capture(data + _record(1))
    monkeypatch.setattr(phone_capture, "_BYTE_LIMIT", len(data))
    assert review_phone_capture(data).records == 1
    with pytest.raises(ValueError, match="size limit"):
        review_phone_capture(data + b"x")
