from datetime import datetime, timedelta, timezone

import pytest

from src.core.toolkit.dragon_clock import SavedDragonReply, review_dragon_clock
from src.protocols.dragon_detector import DragonDetectorProtocol


BADGE = "BADGE_INFO 0.14.13 466 READY Example Panel"
STATUS = "CLOCK_STATUS rtc=1 valid=1 epoch=1700000000 offset=-300"
HARDWARE = "CLOCK_HARDWARE detected=1 valid=1 epoch=1700000000"
HOST = datetime.fromtimestamp(1700000000, timezone(timedelta(hours=-5)))


@pytest.mark.parametrize("tail", ["466 READY Example Panel", "360 NO_STORAGE Panel B", "240 LITE Small Dial"])
def test_extended_version_needs_no_clock_or_command(monkeypatch, tail):
    line = f"BADGE_INFO 0.14.13 {tail}"
    parse = DragonDetectorProtocol.parse_line
    assert parse(DragonDetectorProtocol(), line) is None
    parsed = []

    def record(protocol, text):
        parsed.append(text)
        return parse(protocol, text)

    def unexpected(*args, **kwargs):
        pytest.fail("Replay requested a command")

    monkeypatch.setattr(DragonDetectorProtocol, "parse_line", record)
    monkeypatch.setattr(DragonDetectorProtocol, "get_commands", unexpected)
    monkeypatch.setattr(DragonDetectorProtocol, "format_command", unexpected)
    result = review_dragon_clock([SavedDragonReply("a", line, HOST)], displayed_version="0.14.13")
    assert parsed == ["BADGE_INFO 0.14.13"]
    assert result.version == "0.14.13"
    assert result.display_version_matches is True
    assert result.readings == ()


def test_display_disagreement_does_not_change_clock_evidence():
    result = review_dragon_clock(
        [SavedDragonReply("a", BADGE), SavedDragonReply("a", STATUS, HOST)], displayed_version="0.13.10"
    )
    assert result.version == "0.14.13"
    assert result.display_version_matches is False
    reading, = result.readings
    assert reading.valid and reading.rtc_detected
    assert reading.matches_host is True
    assert reading.epoch == 1700000000
    assert reading.host_time == HOST
    assert reading.device_time.isoformat() == "2023-11-14T17:13:20-05:00"


@pytest.mark.parametrize("delay, matches", [(-11, False), (-10, True), (10, True), (10.5, False)])
def test_valid_device_time_can_be_stale_without_a_version(delay, matches):
    captured = HOST + timedelta(seconds=delay)
    result = review_dragon_clock([SavedDragonReply("a", STATUS, captured)], displayed_version="0.14.13")
    assert result.version is None and result.display_version_matches is None
    reading, = result.readings
    assert reading.valid
    assert reading.drift_seconds == -delay
    assert reading.matches_host is matches


def test_local_offset_and_hardware_readback_are_independent():
    utc_host = HOST.astimezone(timezone.utc)
    wall, hardware, later = review_dragon_clock([
        SavedDragonReply("a", STATUS, utc_host),
        SavedDragonReply("a", HARDWARE, utc_host),
        SavedDragonReply("a", HARDWARE, utc_host + timedelta(seconds=12)),
    ]).readings
    assert wall.drift_seconds == 0 and wall.matches_host is False
    assert hardware.offset_minutes is None and hardware.device_time is None
    assert hardware.matches_host is True
    assert later.epoch == hardware.epoch and later.matches_host is False


def test_missing_host_and_invalid_clocks_do_not_borrow_time():
    result = review_dragon_clock([
        SavedDragonReply("a", BADGE, HOST),
        SavedDragonReply("a", STATUS.replace("rtc=1", "rtc=0")),
        SavedDragonReply("a", "CLOCK_HARDWARE detected=0 valid=0 epoch=0", HOST),
        SavedDragonReply("a", "CLOCK_STATUS rtc=1 valid=0 epoch=0 offset=840", HOST),
    ])
    assert result.display_version_matches is None
    software, absent, unset = result.readings
    assert software.valid and not software.rtc_detected
    assert software.host_time is None and software.matches_host is None
    assert not absent.rtc_detected and unset.rtc_detected
    for reading in (absent, unset):
        assert not reading.valid and reading.device_time is None
        assert reading.drift_seconds is None and reading.matches_host is None


def test_reconnect_requires_a_separate_review():
    before = SavedDragonReply("first", BADGE)
    after = SavedDragonReply("second", STATUS, HOST)
    with pytest.raises(ValueError, match="reconnect"):
        review_dragon_clock([before, after])
    assert review_dragon_clock([before]).readings == ()
    assert review_dragon_clock([after]).version is None


@pytest.mark.parametrize("line, reason", [
    ("CLOCK_OK", "format"),
    ("CLOCK_STATUS 1700000000", "format"),
    ("CLOCK_STATUS valid=1 rtc=1 epoch=1700000000 offset=0", "format"),
    (STATUS + " extra", "format"),
    (STATUS.replace("rtc=1", "rtc=2"), "format"),
    (STATUS.replace("-300", "-721"), "offset"),
    (STATUS.replace("-300", "841"), "offset"),
    (STATUS.replace("1700000000", "946684799"), "epoch"),
    (STATUS.replace("1700000000", "4102444800"), "epoch"),
    (STATUS.replace("valid=1", "valid=0"), "epoch"),
    (HARDWARE.replace("detected=1", "detected=0"), "detected"),
    (HARDWARE.replace("1700000000", "0"), "epoch"),
    ("BADGE_INFO 0.14.13", "format"),
    (BADGE.replace("READY", "UNKNOWN"), "format"),
    (BADGE.replace("466 READY", "466 LITE"), "format"),
    (BADGE.replace("0.14.13", "beta"), "format"),
    (BADGE.replace("0.14.13", "0.14.12"), "Conflicting"),
    (f"ALERT Test: {STATUS} / -43 dBm / example", "format"),
    (f"ALERT Test: {BADGE} / -43 dBm / example", "format"),
    (BADGE + " " + HARDWARE, "format"),
    ("name\n" + STATUS, "format"),
    (STATUS + "\r\n" + BADGE, "format"),
    ("x" * 513, "512 bytes"),
    ("é" * 257, "512 bytes"),
])
def test_rejection_preserves_input_and_prior_review(line, reason):
    good = SavedDragonReply("a", BADGE)
    prior = review_dragon_clock([good])
    replay = [good, SavedDragonReply("a", STATUS, HOST), SavedDragonReply("a", line)]
    original = tuple(replay)
    with pytest.raises(ValueError, match=reason):
        review_dragon_clock(replay)
    assert tuple(replay) == original
    assert review_dragon_clock([good]) == prior
    assert prior.readings == ()


@pytest.mark.parametrize("bad", [
    [], STATUS, [STATUS], [SavedDragonReply("", STATUS)],
    [SavedDragonReply("a", STATUS, datetime(2026, 1, 1))],
])
def test_rejects_unframed_or_ambiguous_input(bad):
    with pytest.raises(ValueError, match="saved|connection|UTC offset"):
        review_dragon_clock(bad)
