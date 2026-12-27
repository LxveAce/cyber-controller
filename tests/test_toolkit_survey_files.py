import json

import pytest

from src.core.field.observation import Observation
from src.core.field.source import SourceRef
from src.core.toolkit.survey_files import (
    RECORDER_CSV, WIGLE_14, WIGLE_16, read_survey_csv, read_survey_json,
)


def wigle(version, header, row, model):
    return f"WigleWifi-{version},model={model}\n" + ",".join(header) + "\n" + row + "\n"


def test_versioned_exports_keep_source_version_and_gps_status():
    old = wigle("1.4", WIGLE_14,
                "AA:BB:CC:DD:EE:01,Network,[OPEN],2020-01-01 00:00:00,6,-45,42,-71,0,5,WIFI",
                "Dash-Chan")
    new = wigle("1.6", WIGLE_16,
                "AA:BB:CC:DD:EE:02,Network,[OPEN],2020-01-01 00:00:00,6,2437,-46,0,0,0,0,,,WIFI",
                "Dash-Chan")
    older = read_survey_csv(old)
    newer = read_survey_csv(new)
    assert older.header_version == "WigleWifi-1.4"
    assert newer.header_version == "WigleWifi-1.6"
    assert older.rows[0].observation.frequency_mhz is None
    assert newer.rows[0].observation.frequency_mhz == 2437
    assert older.rows[0].source == newer.rows[0].source == "Dash-Chan"
    assert older.rows[0].gps_status == "fix"
    assert newer.rows[0].gps_status == "no_fix"
    assert newer.rows[0].observation.lat is None


def test_other_exporter_and_unknown_source_are_retained():
    row = "AA:BB:CC:DD:EE:03,Other,[OPEN],2020-01-01 00:00:00,11,-60,51,-0.1,0,0,WIFI"
    named = read_survey_csv(wigle("1.4", WIGLE_14, row, "Q-Marauder"))
    unknown = read_survey_csv("WigleWifi-1.4\n" + ",".join(WIGLE_14) + "\n" + row + "\n")
    assert named.rows[0].source == "Q-Marauder"
    assert unknown.rows[0].source == "unknown"
    assert len(unknown.rows) == 1


def test_reordered_columns_and_invalid_rows_are_separate():
    columns = ("CurrentLongitude", "MAC", "CurrentLatitude", "SSID", "AuthMode",
               "FirstSeen", "Channel", "RSSI", "AltitudeMeters", "AccuracyMeters", "Type")
    data = "WigleWifi-1.4,model=Dash-Chan\n" + ",".join(columns) + "\n"
    data += "-71,AA:BB:CC:DD:EE:04,42,X,[OPEN],2020-01-01 00:00:00,6,-40,0,0,WIFI\n"
    data += "-71,AA:BB:CC:DD:EE:05,42,X,[OPEN],2020-01-01 00:00:00,6\n"
    result = read_survey_csv(data)
    assert len(result.rows) == 1
    assert result.rows[0].row_number == 3
    assert result.rejected[0].row_number == 4
    assert result.rejected[0].reason == "missing_field"


def test_bad_values_and_partial_gps_are_rejected_without_losing_other_rows():
    good = "AA:BB:CC:DD:EE:07,X,[OPEN],2020-01-01 00:00:00,6,-40,42,-71,0,0,WIFI"
    bad_rssi = "AA:BB:CC:DD:EE:08,X,[OPEN],2020-01-01 00:00:00,6,loud,42,-71,0,0,WIFI"
    partial_gps = "AA:BB:CC:DD:EE:09,X,[OPEN],2020-01-01 00:00:00,6,-40,42,,0,0,WIFI"
    data = wigle("1.4", WIGLE_14, good + "\n" + bad_rssi + "\n" + partial_gps, "Q-Marauder")
    result = read_survey_csv(data)
    assert len(result.rows) == 1
    assert [(r.row_number, r.reason) for r in result.rejected] == [
        (4, "invalid_field"), (5, "invalid_field")]


def test_recorder_csv_and_json_use_typed_observations():
    cells = ("wifi", "AA:BB:CC:DD:EE:06", "X", "[OPEN]", "6", "2437", "2.4",
             "-50", "1700000000", "42", "-71", "", "", "", "", "")
    result = read_survey_csv(",".join(RECORDER_CSV) + "\n" + ",".join(cells) + "\n")
    assert result.header_version == "recorder-csv-1"
    assert result.rows[0].observation.source.id == "unknown"
    assert result.rows[0].gps_status == "fix"
    observation = result.rows[0].observation.to_json()
    observation["source"] = SourceRef("host_wifi", "receiver-a", via="", hops=None, air=False).to_json()
    payload = json.dumps({"session": {"app_version": "4.2"}, "observations": [observation]})
    parsed = read_survey_json(payload)
    assert parsed.rows[0].observation == Observation.from_json(observation)
    assert parsed.rows[0].source == "receiver-a"
    assert parsed.header_version == "4.2"


@pytest.mark.parametrize("data", [
    "WigleWifi-1.7\n", "WigleWifi-1.6\nMAC,SSID\n", "MAC,SSID\n",
    "WigleWifi-1.4\n" + ",".join(WIGLE_16) + "\n",
])
def test_unsupported_csv_schema_is_rejected(data):
    with pytest.raises(ValueError, match="unsupported"):
        read_survey_csv(data)


def test_unknown_json_schema_is_rejected():
    with pytest.raises(ValueError, match="unsupported"):
        read_survey_json(json.dumps({"observations": []}))
