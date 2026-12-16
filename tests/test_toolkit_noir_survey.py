import pytest

from src.core import wardrive_import
from src.core.toolkit.noir_survey import NoirSurveyPreview, preview_noir_survey


_HEADER = (
    "WigleWifi-1.4,appRelease=0.6.0,model=XIAO ESP32S3 Sense,release=0.6.0,"
    "device=FlockNoir,display=,board=ESP32S3,brand=Seeed,accuracy=HDOPx5mEstimate\n"
    "MAC,SSID,AuthMode,FirstSeen,Channel,RSSI,CurrentLatitude,CurrentLongitude,"
    "AltitudeMeters,AccuracyMeters,Type\n"
)
_ADDRESS = "02:00:00:00:01:2A"
_TIME = "2026-04-12 10:00:00"
_FIX = "0.0000000,-15.2000000,-1.0,3.5"
_WIFI = f'{_ADDRESS},"private, ""test""","[ESS]",{_TIME},11,-62,{_FIX},WIFI\n'
_BLE = f'{_ADDRESS},"","[LE]",{_TIME},0,-84,90.0000000,180.0000000,20.0,1.0,BLE\n'
_EVENT = ",".join([
    "2026-04-12T10:00:00Z", "100", "IR", "0", "5", *([""] * 10), "private",
    "120", "test", "", "", _ADDRESS, "-62", "BLE", *([""] * 7), "test",
]) + "\n"
_OPTICAL = "iso_utc,uptime_ms,source,lat,lon," + ",".join(f"field{i}" for i in range(26)) + "\n" + _EVENT


def test_counts_saved_rows_across_radios_without_retaining_observations():
    data = _HEADER + _WIFI + _BLE + _WIFI
    result = preview_noir_survey(data.replace("\n", "\r\n").encode("utf-8-sig"))
    assert result == NoirSurveyPreview(version="1.4", wifi_rows=2, ble_rows=1, missing_fixes=0)
    assert result.rows == 3
    for value in (_ADDRESS, _TIME, "private", "XIAO"):
        assert value not in repr(result)


def test_headers_alone_report_only_what_was_saved():
    assert preview_noir_survey(_HEADER) == NoirSurveyPreview("1.4", 0, 0, 0)


def test_optical_file_with_survey_name_is_refused_by_content():
    files = {"wigle_12345678.csv": _OPTICAL}
    with pytest.raises(ValueError, match="WiGLE 1.4"):
        preview_noir_survey(files["wigle_12345678.csv"])


@pytest.mark.parametrize("fix", [
    ",1,0,1", "1,,0,1", "0,0,0,1", "-91,0,0,1", "1,181,0,1", "nan,0,0,1",
    "24,inf,1,1", "private,1,1,1", "1,2,nan,1", "1,2,0,", "1,2,0,0", "1,2,0,-1",
])
def test_bad_fixes_preserve_radio_totals(fix):
    data = _HEADER + _WIFI.replace(_FIX, fix) + _BLE + _BLE.replace("90.0000000", "-91")
    assert preview_noir_survey(data) == NoirSurveyPreview("1.4", 1, 2, 2)


@pytest.mark.parametrize("data,reason", [
    (_WIFI, "preamble"),
    (_HEADER.replace("1.4", "1.6") + _WIFI, "preamble"),
    (_HEADER.replace("FlockNoir", "private") + _WIFI, "metadata"),
    (_HEADER.replace("XIAO ESP32S3 Sense", "private") + _WIFI, "metadata"),
    (_HEADER.replace("release=0.6.0", "release=private"), "metadata"),
    (_HEADER.replace("display=", "device=private"), "metadata"),
    (_HEADER.replace("Channel,RSSI", "RSSI,Channel") + _WIFI, "columns"),
    (_HEADER + _WIFI + _OPTICAL + _BLE, "columns"),
    (_HEADER + _WIFI + _EVENT + _BLE, "columns"),
    (_HEADER + _WIFI + _HEADER.splitlines(keepends=True)[1] + _BLE, "header"),
    (_HEADER + _WIFI + _BLE.rstrip(), "Unfinished"),
    (_HEADER + _WIFI + _BLE[:30], "Unfinished"),
    (_HEADER + _WIFI + _BLE.rsplit(",", 1)[0] + "\n", "columns"),
    (_HEADER + _WIFI.replace("WIFI", "IR"), "radio type"),
    (_HEADER + _WIFI.replace(_ADDRESS, "private"), "address"),
    (_HEADER + _BLE.replace(",0,-84", ",1,-84"), "BLE channel"),
    (_HEADER + _WIFI.replace("-62", "private"), "signal"),
    (_HEADER + _WIFI.replace(_TIME, "private"), "time"),
    (_HEADER + _WIFI.replace("private", "private\ntext"), "CSV"),
    (_HEADER + _WIFI.replace("private", "\x00"), "null"),
    (_HEADER.encode() + b"private\xff", "UTF-8"),
    (_HEADER + _WIFI.replace("private", "é" * 240), "too long"),
])
def test_refuses_mixed_or_damaged_input_without_disclosing_values(data, reason):
    with pytest.raises(ValueError, match=reason) as error:
        preview_noir_survey(data)
    for value in ("private", _ADDRESS, _TIME, _FIX):
        assert value not in str(error.value)


def test_byte_and_observation_limits(monkeypatch):
    data = _HEADER + _WIFI
    monkeypatch.setattr(wardrive_import, "ROW_LIMIT", 1)
    with pytest.raises(ValueError, match="observation limit"):
        preview_noir_survey(data + _BLE)
    monkeypatch.setattr(wardrive_import, "TEXT_FILE_LIMIT", len(data))
    assert preview_noir_survey(data).rows == 1
    larger = data.replace("private", "privaté")
    for content in (larger, larger.encode()):
        with pytest.raises(ValueError, match="size limit"):
            preview_noir_survey(content)
