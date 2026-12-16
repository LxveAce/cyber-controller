from datetime import datetime, timezone

import pytest

from src.core.field.geo import Fix
from src.core.toolkit.fix_quality import SurveySample, TimedFix, join_samples


def _utc(day, hour, minute, second):
    return datetime(2026, 12, day, hour, minute, second, tzinfo=timezone.utc).timestamp()


def _rmc(clock, date, lat="0000.000", ns="N", lon="17930.000", ew="E"):
    body = f"GPRMC,{clock},A,{lat},{ns},{lon},{ew},0.0,0.0,{date},,,A"
    checksum = 0
    for char in body:
        checksum ^= ord(char)
    return f"${body}*{checksum:02X}"


def test_midnight_offset_late_fix_gap_reversal_and_date_line():
    before = _utc(16, 23, 59, 59)
    after = _utc(17, 0, 0, 0)
    first = TimedFix.from_nmea(_rmc("235959", "161226"), received_at_s=before,
                               segment="drive", origin="nmea:recording")
    second = TimedFix.from_nmea(_rmc("000000", "171226", lon="17930.000", ew="W"),
                                received_at_s=after, segment="drive", origin="nmea:recording")
    late = TimedFix(after + 20, "drive", 12, 12, "import", "3d")
    reset = TimedFix(100, "drive", 20, 20, "import", "3d")
    samples = (
        SurveySample(before - 2, "drive"),
        SurveySample(after - 2, "drive"),
        SurveySample(after + 8, "drive"),
        SurveySample(after + 17, "drive"),
        SurveySample(99, "drive"),
        SurveySample(100, "drive"),
    )
    placed = join_samples(samples, (first, second, late, reset), offset_s=2,
                          max_age_s=5, max_gap_s=10)
    assert [p.reason for p in placed] == ["placed", "placed", "gap", "gap", "placed", "placed"]
    assert [p.lon for p in placed] == [179.5, -179.5, None, None, 20, 20]
    assert placed[0].fix.origin == "nmea:recording"
    assert placed[0].fix.quality == "2d"
    assert placed[1].age_s == 0
    assert placed[2].lat is None


def test_stale_missing_untrusted_and_accuracy_are_unplaced():
    recorded = Fix.from_json(dict(time_utc=100, lat=0, lon=10, alt_m=None,
                                  speed_mps=None, track_deg=None, hdop=None,
                                  accuracy_m=15, quality="2d", satellites=None,
                                  source="import", sure=True))
    trusted = TimedFix.from_recorded(recorded, "a")
    fixes = (trusted, TimedFix(110, "a", None, None, "nmea:lost", "none"),
             TimedFix(120, "a", 1, 1, "nmea:air", "3d", sure=False))
    samples = tuple(SurveySample(t, "a") for t in (99, 100, 106, 110, 120))
    result = join_samples(samples, fixes, offset_s=0, max_age_s=5,
                          max_gap_s=30, max_accuracy_m=10)
    assert [p.reason for p in result] == ["future_fix", "poor_accuracy", "stale",
                                           "no_position", "untrusted"]
    assert all(p.lat is None and p.lon is None for p in result)
    assert result[1].fix.lat == 0


def test_segments_and_reversed_fix_clock_do_not_share_a_position():
    fixes = (TimedFix(100, "a", 1, 1, "import", "3d"),
             TimedFix(10, "a", 2, 2, "import", "3d"))
    samples = (SurveySample(100, "a"), SurveySample(9, "a"),
               SurveySample(10, "a"), SurveySample(100, "b"))
    result = join_samples(samples, fixes, offset_s=0, max_age_s=100)
    assert [p.reason for p in result] == ["placed", "future_fix", "placed", "no_fix"]
    assert [p.lat for p in result] == [1, None, 2, None]


def test_invalid_input_and_nmea_checksum_are_rejected():
    with pytest.raises(ValueError):
        TimedFix.from_nmea(_rmc("120000", "161226")[:-2] + "00",
                           received_at_s=1, segment="a", origin="nmea:test")
    with pytest.raises(ValueError):
        TimedFix(1, "a", None, 0, "import", "3d")
    with pytest.raises(ValueError):
        join_samples((), (), offset_s=float("nan"))
