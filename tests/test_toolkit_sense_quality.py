import pytest

from src.core.toolkit.sense_quality import Reading, compare_cadence


def _reading(recorded, sampled=None, *, session="native", source="node-a",
             channel="motion", unit="ratio", value=0.4, calibration="base"):
    return Reading(recorded, recorded if sampled is None else sampled,
                   session, source, channel, unit, value, calibration)


def test_missing_stale_and_recalibration_break_trend():
    readings = (_reading(0), _reading(10), _reading(30, sampled=10),
                _reading(40), _reading(50, calibration="new"),
                _reading(60, calibration="new"))
    windows = compare_cadence(readings, start_s=0, end_s=70,
                              cadence_s=10, max_age_s=10)
    assert [w.state for w in windows] == ["fresh", "fresh", "missing",
                                           "stale", "fresh", "recalibrated", "fresh"]
    assert [w.trend for w in windows] == [1, 1, None, None, 2, 3, 3]
    assert windows[3].reading.sampled_s == 10
    assert windows[5].reading.calibration == "new"


def test_provider_native_sources_sessions_and_units_remain_distinct():
    readings = (_reading(0), _reading(0, session="provider", source="vendor-a",
                             unit="percent", value=40),
                _reading(0, session="provider", source="vendor-a",
                             unit="ratio", value=0.4),
                _reading(0, source="node-b"))
    windows = compare_cadence(readings, start_s=0, end_s=20,
                              cadence_s=10, max_age_s=10)
    assert len(windows) == 8
    assert {(w.session, w.source, w.channel, w.unit) for w in windows} == {
        ("native", "node-a", "motion", "ratio"),
        ("native", "node-b", "motion", "ratio"),
        ("provider", "vendor-a", "motion", "percent"),
        ("provider", "vendor-a", "motion", "ratio"),
    }
    assert [w.state for w in windows].count("missing") == 4
    assert all(w.reading is None and w.trend is None for w in windows if w.state == "missing")


def test_invalid_times_and_non_numeric_values_are_rejected():
    with pytest.raises(ValueError):
        _reading(1, sampled=2)
    with pytest.raises(ValueError):
        _reading(1, value=float("nan"))
    with pytest.raises(ValueError):
        compare_cadence((_reading(21),), start_s=0, end_s=20,
                        cadence_s=10, max_age_s=10)


def test_unknown_calibration_cannot_extend_a_trend():
    windows = compare_cadence((_reading(0), _reading(10, calibration=None),
                               _reading(20)), start_s=0, end_s=30,
                              cadence_s=10, max_age_s=10)
    assert [w.state for w in windows] == ["fresh", "uncalibrated", "fresh"]
    assert [w.trend for w in windows] == [1, None, 2]
