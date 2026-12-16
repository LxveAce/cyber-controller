"""Synthetic saved survey exports."""

import csv
import io
import json
from datetime import datetime, timezone

import pytest

from src.core.toolkit.uno_survey_json import MAX_BYTES, MAX_ROWS, read_uno_survey_json


_WIFI = {
    "kind": "wifi", "time": "2025-05-02T01:02:03.123456+00:00",
    "address": "02:00:00:00:00:01", "name": "Café, west",
    "channel": 6, "frequency": 2437, "signal": 71, "security": "Open",
    "band": "2.4 GHz", "oui_vendor": None, "lat": 0.0, "lon": -8.25,
}
_BLE = {
    "kind": "ble", "time": "2025-05-02T01:02:03+00:00",
    "address": "02:00:00:00:00:02", "name": "", "rssi": None,
    "lat": None, "lon": None, "uuids": [], "manufacturer_data": {"ffff": "ab"},
}


def test_saved_wifi_matches_shared_columns_in_csv():
    csv_text = (
        "time,kind,address,name,channel,frequency,signal,rssi,security,lat,lon\r\n"
        '2025-05-02T01:02:03.123456+00:00,wifi,02:00:00:00:00:01,"Café, west",6,2437,71,,Open,0.0,-8.25\r\n'
        '2025-05-02T01:02:13+00:00,wifi,02:00:00:00:00:01,"Café, west",6,2437,0,,Open,,\r\n'
    )
    later = dict(_WIFI, time="2025-05-02T01:02:13+00:00", lat=None, lon=None, signal=0)
    survey = read_uno_survey_json(json.dumps([_WIFI, later], ensure_ascii=False).encode())
    expected = csv.DictReader(io.StringIO(csv_text))
    for row, fields in zip(survey.rows, expected, strict=True):
        assert row.time.isoformat() == fields["time"]
        assert row.kind == fields["kind"]
        assert row.address == fields["address"]
        assert row.name == fields["name"]
        assert row.channel == int(fields["channel"])
        assert row.frequency == int(fields["frequency"])
        assert row.signal == int(fields["signal"])
        assert row.security == fields["security"]
        assert fields["rssi"] == ""
        fix = (float(fields["lat"]), float(fields["lon"])) if fields["lat"] else None
        assert row.position == fix
    assert survey.source_schema == "UNO Q survey JSON (unversioned array)"
    assert survey.time_basis == "UTC at batch storage"
    assert survey.session_key is None
    assert survey.coverage.saved_rows == 2
    assert survey.coverage.positioned_rows == survey.coverage.unknown_positions == 1
    assert survey.coverage.earliest == datetime(2025, 5, 2, 1, 2, 3, 123456, tzinfo=timezone.utc)
    assert survey.coverage.latest == datetime(2025, 5, 2, 1, 2, 13, tzinfo=timezone.utc)


def test_preserves_zero_fix_batch_repeats_and_saved_order_after_clock_change():
    zero = dict(_WIFI, lat=0, lon=0, name='[[[["\\,]]]]')
    older = dict(_WIFI, time="2025-05-01T00:00:00+00:00", lat=None, lon=None)
    survey = read_uno_survey_json(json.dumps([zero, zero, older]))
    assert [row.position for row in survey.rows] == [(0, 0), (0, 0), None]
    assert survey.rows[0] == survey.rows[1]
    assert survey.coverage.unknown_positions == 1
    assert survey.coverage.earliest == survey.rows[-1].time
    assert survey.coverage.latest == survey.rows[0].time


def test_ble_keeps_nullable_rssi_and_separate_session_provenance():
    data = json.dumps([_BLE, dict(_BLE, address="02:00:00:00:00:03", rssi=-56)])
    first = read_uno_survey_json(data, session_key="a" * 32)
    second = read_uno_survey_json(data, session_key="b" * 32)
    assert first.session_key == "a" * 32
    assert second.session_key == "b" * 32
    assert read_uno_survey_json(data).session_key is None
    assert [row.rssi for row in first.rows] == [None, -56]
    assert first.coverage.unknown_positions == 2
    assert first.coverage.positioned_rows == 0


@pytest.mark.parametrize("payload", [
    {}, [], [None], {"version": 1, "rows": [_WIFI]},
    [{"kind": "linux-tool", "rows": [], "time": _WIFI["time"], "lat": None, "lon": None}],
    [{"kind": "linux-tool", "session": "c" * 32, "rows": [_WIFI], "packets": []}],
    [dict(_WIFI, version=2)], [dict(_WIFI, schema_version="1")],
    [dict(_WIFI, session="a" * 32)], [dict(_WIFI, action="report")],
    [_WIFI, _BLE], [_WIFI, {"kind": "packet-lab"}],
    [{"time": _WIFI["time"], "lat": None, "lon": None}],
])
def test_refuses_reports_versions_and_mixed_sessions(payload):
    with pytest.raises(ValueError, match="[Ss]urvey"):
        read_uno_survey_json(json.dumps(payload))


@pytest.mark.parametrize("key", ["time", "kind", "address", "name", "lat", "lon",
                                 "channel", "frequency", "signal", "security"])
def test_refuses_missing_observation_fields(key):
    with pytest.raises(ValueError):
        read_uno_survey_json(json.dumps([{k: v for k, v in _WIFI.items() if k != key}]))


@pytest.mark.parametrize("change", [
    {"lat": None}, {"lon": None}, {"lat": True}, {"lat": "0"}, {"lon": 181},
    {"lat": -90.01}, {"time": "2025-05-02T01:02:03"}, {"time": "2025-05-02T01:02:03+02:00"},
    {"time": "2025-02-30T01:02:03+00:00"}, {"signal": 101}, {"channel": False},
    {"address": "private"}, {"name": "\ud800"}, {"security": []},
])
def test_rejects_invalid_observation_values(change):
    with pytest.raises(ValueError):
        read_uno_survey_json(json.dumps([_WIFI | change]))


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity", "1e999", "9" * 21])
def test_refuses_invalid_numbers_even_in_unreturned_fields(token):
    text = json.dumps(dict(_BLE, tx_power="replace")).replace('"replace"', token)
    with pytest.raises(ValueError):
        read_uno_survey_json("[" + text + "]")


def test_rejects_duplicate_keys_at_any_level():
    text = json.dumps([_BLE])
    for bad in (text.replace('"name":', '"n\\u0061me":"hidden","name":'),
                text.replace('"ffff":', '"ffff":"hidden","ffff":')):
        with pytest.raises(ValueError, match="duplicate"):
            read_uno_survey_json(bad)


def test_limits_before_decoding():
    with pytest.raises(ValueError, match="nested"):
        read_uno_survey_json("[" * 2500 + "]" * 2500)
    with pytest.raises(ValueError, match="byte limit"):
        read_uno_survey_json(b" " * (MAX_BYTES + 1))
    with pytest.raises(ValueError, match="byte limit"):
        read_uno_survey_json("é" * (MAX_BYTES // 2 + 1))
    with pytest.raises(ValueError, match="row limit"):
        read_uno_survey_json("[" + "{}," * MAX_ROWS + "{}]")
    with pytest.raises(ValueError, match="too many fields"):
        read_uno_survey_json(json.dumps([dict(_BLE, signals=[""] * 4097)]))


@pytest.mark.parametrize("data", [
    b"\xffprivate", '[{"private":', '["private"] trailing', "private", None,
    json.dumps([dict(_WIFI, time="private")]), json.dumps([dict(_WIFI, private="private")]),
])
def test_errors_omit_input(data):
    with pytest.raises(ValueError) as error:
        read_uno_survey_json(data)
    assert "private" not in str(error.value)
    assert _WIFI["address"] not in str(error.value)
    assert _WIFI["name"] not in str(error.value)


def test_invalid_session_key_stays_private():
    with pytest.raises(ValueError) as error:
        read_uno_survey_json(json.dumps([_WIFI]), session_key="private")
    assert "private" not in str(error.value)
