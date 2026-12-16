import csv
import io

import pytest

from src.core.toolkit import noir_events
from src.core.toolkit.noir_events import read_noir_events

_HEADER = (
    "iso_utc,uptime_ms,source,lat,lon,alt_m,sats,hdop,freq_hz,duty,confidence,"
    "blob_x,blob_y,blob_frac,level_pp,evidence,logged_uptime_ms,detection_method,"
    "category,assessment,mac,rssi,radio_method,radio_tier,ir_timing_match,camera_pattern,"
    "ir_pulse_ms,ir_sample_hz,camera_sample_hz,camera_timing,scan_mode\r\n"
)
_UTC = "2024-02-29T03:04:05Z"


def _row(source="camera", evidence="camera_pattern", **changes):
    fields = dict.fromkeys(_HEADER.strip().split(","), "")
    fields.update(
        iso_utc=_UTC, uptime_ms="1234", logged_uptime_ms="1300", source=source,
        evidence=evidence, lat="12.345678", lon="-76.543210", mac="private-address",
        category='sample, "private label"', camera_pattern="1", ir_timing_match="0",
        camera_sample_hz="21.5", scan_mode="sample",
    )
    if source in ("camera", "ir"):
        fields.update(freq_hz="10.00", duty="0.250", confidence="0.500")
    fields.update(changes)
    out = io.StringIO()
    csv.writer(out, quoting=csv.QUOTE_ALL).writerow(fields.values())
    return out.getvalue()


def test_source_separates_observations_even_with_shared_evidence_and_optical_flags():
    nearby = "optical_radio_nearby"
    camera = _row("camera", nearby)
    data = (
        _HEADER + camera + _row("wifi", nearby) + _row("ble", "radio_candidate")
        + _row("ir", "ir_timing_match", ir_timing_match="1") + camera
    )
    result = read_noir_events(data.encode())
    assert [(r.record_number, r.source, r.evidence) for r in result.optical] == [
        (1, "camera", nearby), (4, "ir", "ir_timing_match"), (5, "camera", nearby)
    ]
    assert [(r.record_number, r.source, r.evidence) for r in result.radio] == [
        (2, "wifi", nearby), (3, "ble", "radio_candidate")
    ]
    assert not result.losses
    for private in ("private-address", "private label", "12.345678", "-76.543210"):
        assert private not in repr(result)


def test_log_clock_is_independent_of_observation_and_write_uptimes():
    data = _HEADER + _row(category="a,\nb") + _row(
        iso_utc="nofix+0s", uptime_ms="4294967295", logged_uptime_ms="3"
    )
    first, second = read_noir_events("\ufeff" + data).optical
    assert (first.uptime_ms, first.logged_uptime_ms) == (1234, 1300)
    assert (first.gps_utc, first.nofix_seconds) == (_UTC, None)
    assert (second.record_number, second.uptime_ms, second.logged_uptime_ms) == (2, 4294967295, 3)
    assert (second.gps_utc, second.nofix_seconds) == (None, 0)


def test_radio_only_file_with_empty_measurements_has_no_optical_observations():
    row = (
        "nofix+4s,4001,ble,,,,,,,,,,,,,radio_candidate,4012,ble,sample,unknown,"
        ",-50,sample,1,0,0,,,0.0,,sample\n"
    )
    result = read_noir_events(_HEADER + row)
    assert result.optical == result.losses == ()
    observation, = result.radio
    assert observation.source == "ble"
    assert (observation.gps_utc, observation.nofix_seconds) == (None, 4)


@pytest.mark.parametrize("field,value", [
    ("iso_utc", "2023-02-29T03:04:05Z"),
    ("iso_utc", "2019-01-01T00:00:00Z"),
    ("iso_utc", "2025-01-01T24:00:00Z"),
    ("iso_utc", "2025-01-01T00:00:00+00:00"),
    ("iso_utc", "nofix+4294968s"),
    ("iso_utc", "nofix+-2s"),
    ("iso_utc", "private-clock"),
    ("uptime_ms", "-1"),
    ("uptime_ms", "4294967296"),
    ("uptime_ms", "1.0"),
    ("logged_uptime_ms", ""),
    ("logged_uptime_ms", "1_000"),
])
def test_invalid_time_loses_one_record_without_guessing_or_echoing(field, value):
    result = read_noir_events(_HEADER + _row(**{field: value}) + _row())
    assert [r.record_number for r in result.optical] == [2]
    assert not result.radio
    loss, = result.losses
    assert loss.record_number == 1
    assert "time" in loss.reason
    assert "private" not in repr(loss)


def test_missing_fields_unknown_sources_and_wrong_evidence_are_accounted_for():
    data = (
        _HEADER + "short,private-data\n" + _row("wifi", "camera_pattern")
        + _row("camera", "radio_candidate") + _row("private-source")
        + _row(evidence="private-evidence") + _row() + '"unfinished'
    )
    result = read_noir_events(data)
    assert [r.record_number for r in result.losses] == [1, 2, 3, 4, 5, 7]
    assert [r.record_number for r in result.optical] == [6]
    assert not result.radio
    assert "private" not in repr(result)


def test_header_only_file_has_no_observations_or_losses():
    result = read_noir_events(_HEADER)
    assert result.optical == result.radio == result.losses == ()


@pytest.mark.parametrize("header", [
    "",
    "WigleWifi-1.6,private-label\nMAC,SSID,FirstSeen\n",
    "timestamp,mac,ssid,rssi,latitude,longitude\n",
    "timestamp,event_type,camera_id,confidence\n",
    "time,source,evidence,frame,filename\n",
    _HEADER.replace("source,lat", "lat,source"),
    _HEADER.replace("scan_mode", "private-column"),
])
def test_empty_input_survey_and_other_event_layouts_are_refused(header):
    with pytest.raises(ValueError, match="header") as exc:
        read_noir_events(header)
    assert "private" not in str(exc.value)


@pytest.mark.parametrize("data", [b"private\xff", "private\udfff", "private\x00"])
def test_invalid_text_errors_do_not_include_file_contents(data):
    with pytest.raises(ValueError) as exc:
        read_noir_events(data)
    assert "private" not in str(exc.value)


def test_limits_refuse_the_whole_input_including_invalid_rows(monkeypatch):
    monkeypatch.setattr(noir_events, "MAX_RECORDS", 1)
    with pytest.raises(ValueError, match="record limit"):
        read_noir_events(_HEADER + "bad\n" + _row())
    with pytest.raises(ValueError, match="too long"):
        read_noir_events(_HEADER + _row(category="a\n" * 5000))
    monkeypatch.setattr(noir_events, "MAX_BYTES", len(_HEADER) + 1)
    for data in (_HEADER + "é", _HEADER.encode() + b"xx"):
        with pytest.raises(ValueError, match="size limit"):
            read_noir_events(data)
