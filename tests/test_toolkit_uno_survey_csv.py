import csv
import io
from datetime import datetime, timezone

import pytest

from src.core.toolkit import uno_survey_csv
from src.core.toolkit.uno_survey_csv import read_uno_survey_csv


_HEADER = (
    "time,kind,address,name,channel,frequency,signal,rssi,security,lat,lon,"
    "action,state,interface,bssid,monitor_frequency,received,decoded,frames,"
    "beacons,deauth_seen,stations,sent,probe_responses,capture_observed,"
    "injection_observed,note,error\r\n"
)
_TIME = "2026-05-07T08:09:10.001200+00:00"
_WIFI = dict(time=_TIME, kind="wifi", address="02:00:00:00:00:01", name="test",
             channel=1, frequency=2412, signal=83, security="Open")
_BLE = dict(time=_TIME, kind="ble", address="02:00:00:00:00:02", name="tag", rssi=-73)


def _record(**values):
    output = io.StringIO(newline="")
    csv.DictWriter(output, fieldnames=_HEADER.strip().split(",")).writerow(values)
    return output.getvalue()


def test_quoted_utf8_export_preserves_text_units_and_utc_timestamp():
    name = """'  =sample, "café"\r\nsecond line"""
    data = _HEADER + _record(**dict(_WIFI, name=name, lat=-28.25, lon=134.5)) + _record(**_BLE)
    survey = read_uno_survey_csv(data.encode("utf-8"))
    assert (survey.accepted, survey.rejected, survey.missing_fixes) == (2, 0, 1)
    assert survey.time_basis == "UTC observation storage time"
    wifi, ble = survey.rows
    assert wifi.recorded_at == datetime(2026, 5, 7, 8, 9, 10, 1200, tzinfo=timezone.utc)
    assert (wifi.kind, wifi.address, wifi.name, wifi.security) == ("wifi", _WIFI["address"], name, "Open")
    assert (wifi.channel, wifi.frequency_mhz, wifi.signal_percent, wifi.rssi_dbm) == (1, 2412, 83, None)
    assert wifi.gps_valid and wifi.position == (-28.25, 134.5)
    assert (ble.kind, ble.frequency_mhz, ble.signal_percent, ble.rssi_dbm) == ("ble", None, None, -73)
    assert not ble.gps_valid and ble.position is None
    assert "café" not in repr(wifi) and _WIFI["address"] not in repr(survey)


def test_missing_measurements_stay_distinct_from_zero():
    data = _HEADER + _record(**dict(_BLE, rssi=None)) + _record(**dict(_BLE, rssi=0, lat=0, lon=0))
    data += _record(**dict(_WIFI, signal=0, lat=90, lon=-180, time="2026-05-07T08:09:10+00:00"))
    survey = read_uno_survey_csv(data)
    missing, zero, edge = survey.rows
    assert missing.rssi_dbm is None and missing.position is None
    assert zero.rssi_dbm == 0 and zero.gps_valid and zero.position == (0, 0)
    assert edge.gps_valid and edge.signal_percent == 0
    assert survey.missing_fixes == 1


def test_session_identity_only_comes_from_separate_provenance():
    first, second = "a" * 32, "b" * 32
    data = _HEADER + _record(**dict(_WIFI, name=first))
    unknown = read_uno_survey_csv(data)
    assert unknown.session_id is None and unknown.session_source == "unknown"
    for key in (first, second):
        survey = read_uno_survey_csv(data, session_id=key)
        assert survey.session_id == key and survey.session_source == "caller"
        assert survey.rows == unknown.rows and survey.accepted == 1
        assert key not in repr(survey)
    assert read_uno_survey_csv(_HEADER).accepted == 0


@pytest.mark.parametrize("key", ["", "private-label", "A" * 32, "1" * 33, 0])
def test_invalid_session_provenance_is_never_echoed(key):
    with pytest.raises(ValueError, match="session ID") as error:
        read_uno_survey_csv(_HEADER, session_id=key)
    assert "private-label" not in str(error.value)


@pytest.mark.parametrize("key", [None, "1" * 32])
@pytest.mark.parametrize("boundary", ["\r\n", "\n\ufeff", ""])
def test_concatenated_exports_are_refused_even_with_a_supplied_key(key, boundary):
    data = _HEADER + _record(**_WIFI).rstrip() + boundary + _HEADER + _record(**_BLE)
    with pytest.raises(ValueError, match="separately"):
        read_uno_survey_csv(data, session_id=key)


@pytest.mark.parametrize("header", [
    "", "ESP32> scan private-label\r\n", "time,kind,address,name\r\n",
    _HEADER.replace("lon,", "lat,"), _HEADER.replace("signal,rssi", "rssi,signal"),
    _HEADER.replace("kind,", "session,kind,"), _HEADER.replace("error", "private-label"),
])
def test_unknown_or_duplicate_columns_and_console_output_are_refused(header):
    with pytest.raises(ValueError, match="header") as error:
        read_uno_survey_csv(header + _record(**_WIFI))
    assert "private-label" not in str(error.value)


@pytest.mark.parametrize("override", [
    dict(time="2026-02-30T04:05:06+00:00"), dict(time="2026-05-07T08:09:10"),
    dict(time="2026-05-07T08:09:10-04:00"), dict(kind="other"), dict(address="invalid"),
    dict(signal=-50), dict(signal=101), dict(signal=None), dict(channel="1.0"),
    dict(frequency="2.412 GHz"), dict(rssi=-50), dict(lat=12), dict(lon=1),
    dict(lat="NaN", lon=0), dict(lat=0, lon="inf"), dict(lat=91, lon=0),
    dict(lat=0, lon=-181), dict(lat="1_2", lon=0),
])
def test_bad_observations_are_counted_without_discarding_good_rows(override):
    bad = _record(**dict(_WIFI, **override))
    survey = read_uno_survey_csv(_HEADER + bad + _record(**_BLE))
    assert (survey.accepted, survey.rejected, survey.missing_fixes) == (1, 1, 1)
    assert survey.rows[0].kind == "ble"


def test_truncated_extra_and_unterminated_rows_do_not_shift_columns():
    row = _record(**_WIFI)
    short = row[:-4] + "\r\n"
    long = row[:-2] + ",extra\r\n"
    survey = read_uno_survey_csv(_HEADER + short + row + long + row[:-2])
    assert (survey.accepted, survey.rejected) == (1, 3)


@pytest.mark.parametrize("data,reason", [
    (b"private-label\xff", "UTF-8"), ("private-label\ud800", "UTF-8"),
    ("private-label\x00", "null"), (_HEADER + '"private-label', "quoting"),
    (_HEADER + '"private-label"x,', "quoting"),
])
def test_file_errors_do_not_disclose_input(data, reason):
    with pytest.raises(ValueError, match=reason) as error:
        read_uno_survey_csv(data)
    assert "private-label" not in str(error.value)


def test_limits_apply_to_encoded_bytes_logical_records_and_rejected_rows(monkeypatch):
    monkeypatch.setattr(uno_survey_csv, "_MAX_BYTES", len(_HEADER) + 1)
    with pytest.raises(ValueError, match="byte limit"):
        read_uno_survey_csv(_HEADER + "é")
    monkeypatch.setattr(uno_survey_csv, "_MAX_BYTES", 4096)
    monkeypatch.setattr(uno_survey_csv, "_MAX_RECORD", len(_HEADER))
    with pytest.raises(ValueError, match="length limit"):
        read_uno_survey_csv(_HEADER + _record(**dict(_WIFI, name="a\n" * len(_HEADER))))
    monkeypatch.setattr(uno_survey_csv, "_MAX_ROWS", 1)
    with pytest.raises(ValueError, match="row limit"):
        read_uno_survey_csv(_HEADER + "short\nshort\n")
