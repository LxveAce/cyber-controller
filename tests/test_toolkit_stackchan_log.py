import csv
import io

import pytest

from src.core import wardrive_import
from src.core.toolkit.stackchan_log import preview_stackchan_log
from src.core.wardrive import WIGLE_HEADER


_SD_COLUMNS = WIGLE_HEADER.replace("Frequency,", "").replace("RCOIs,MfgrId,", "")
_SD = f"WigleWifi-1.4,model=StackChan,board=K151,release=TestBuild\n{_SD_COLUMNS}\n"
_EXPORT = f"WigleWifi-1.6,board=K151,model=StackChan\n{WIGLE_HEADER}\n"
_ADDRESS = "02:00:00:00:00:11"
_TIME = "2025-02-03 04:05:06"
_WIFI = f'{_ADDRESS},"test, ""west""","[OPEN]",{_TIME},6,-67,0,12.25,4,2,WIFI\n'
_BLE = f'{_ADDRESS},"tag, one","[BLE]",{_TIME},0,-76,15,0,4,2,BLE\n'


def _export_row(radio="BLE", lat="15", lon="0"):
    channel, frequency = (0, 0) if radio == "BLE" else (6, 2437)
    out = io.StringIO()
    csv.writer(out, quoting=csv.QUOTE_ALL).writerow(
        [_ADDRESS, "sample, east", "", _TIME, channel, frequency, -60, lat, lon, 4, 2, "", 0, radio]
    )
    return out.getvalue()


def test_native_counts_observations_and_keeps_label_separate():
    data = _SD + _WIFI + _BLE + _WIFI
    preview = preview_stackchan_log(data, source_label="Copy A")
    assert preview.source_label == "Copy A"
    assert preview.version == "1.4"
    assert (preview.file_model, preview.file_board, preview.file_release) == ("StackChan", "K151", "TestBuild")
    assert (preview.rows, preview.wifi_rows, preview.ble_rows) == (3, 2, 1)
    assert preview.missing_fixes == 0
    assert _ADDRESS not in repr(preview)
    assert "west" not in repr(preview)


def test_export_reads_quoted_fields_and_shifted_positions():
    data = _EXPORT + _export_row() + _export_row("WIFI", "89", "-175")
    preview = preview_stackchan_log(data.encode("utf-8-sig"))
    assert preview.version == "1.6"
    assert (preview.file_model, preview.file_board, preview.file_release) == ("StackChan", "K151", None)
    assert (preview.wifi_rows, preview.ble_rows, preview.missing_fixes) == (1, 1, 0)
    assert preview.source_label == ""


def test_generic_layout_and_user_label_cannot_establish_producer():
    data = f"WigleWifi-1.6,appRelease=Test\n{WIGLE_HEADER}\n" + _export_row()
    preview = preview_stackchan_log(data, source_label="StackChan K151")
    assert preview.source_label == "StackChan K151"
    assert (preview.file_model, preview.file_board, preview.file_release) == (None, None, None)


def test_native_fix_gaps_are_counted_without_losing_radio_rows():
    data = _SD + _WIFI.replace("0,12.25", ",") + _BLE.replace("15,0", "0,0") + _WIFI
    preview = preview_stackchan_log(data)
    assert (preview.wifi_rows, preview.ble_rows, preview.missing_fixes) == (2, 1, 2)
    assert "saved rows" in preview.fix_note
    assert "skipped" in preview.fix_note


@pytest.mark.parametrize("lat,lon", [
    ("", "12"), ("3", ""), ("0", "0"), ("NaN", "12"), ("34", "inf"),
    ("91", "20"), ("-32", "-181"), ("unknown", "8"),
])
def test_export_unusable_position_keeps_the_observation(lat, lon):
    preview = preview_stackchan_log(_EXPORT + _export_row(lat=lat, lon=lon))
    assert preview.ble_rows == preview.missing_fixes == 1


@pytest.mark.parametrize("data,reason", [
    (_WIFI, "preamble"),
    (_SD.replace("1.4", "1.5") + _WIFI, "preamble"),
    (_SD.replace("1.4", "1.6") + _WIFI, "columns"),
    (_EXPORT.replace("1.6", "1.4") + _export_row(), "columns"),
    (_SD.replace("board=", "model=") + _WIFI, "metadata"),
    (_SD, "no observations"),
    (_SD + _WIFI + _EXPORT + _export_row(), "header"),
    (_EXPORT + _export_row() + _SD_COLUMNS + "\n", "header"),
    (_EXPORT + _WIFI, "columns"),
    (_SD + _export_row(), "columns"),
    (_SD + _WIFI + _BLE.rsplit(",", 1)[0] + "\n", "columns"),
    (_EXPORT + _export_row().rstrip(), "Unfinished"),
    (_SD + _WIFI + '"private\n', "CSV"),
    (_SD + _WIFI.replace(_ADDRESS, "private"), "address"),
    (_SD + _WIFI.replace("WIFI", "BT"), "radio type"),
    (_SD + _WIFI.replace("-67", "private"), "signal"),
    (_SD + _WIFI.replace("west", "\x00"), "null"),
    (_SD.encode() + b"private\xff", "UTF-8"),
    (_SD + "x" * 8193 + "\n", "too long"),
])
def test_refuses_damaged_or_unsupported_files_without_echoing_values(data, reason):
    with pytest.raises(ValueError, match=reason) as error:
        preview_stackchan_log(data, source_label="private label")
    for value in ("private", _ADDRESS, "west", _TIME):
        assert value not in str(error.value)


def test_size_limit_counts_utf8_bytes(monkeypatch):
    data = _SD + _WIFI
    monkeypatch.setattr(wardrive_import, "TEXT_FILE_LIMIT", len(data))
    assert preview_stackchan_log(data).rows == 1
    with pytest.raises(ValueError, match="size limit"):
        preview_stackchan_log(data.replace("west", "wést"))


def test_observation_limit(monkeypatch):
    monkeypatch.setattr(wardrive_import, "ROW_LIMIT", 1)
    with pytest.raises(ValueError, match="observation limit"):
        preview_stackchan_log(_SD + _BLE * 2)


def test_label_is_bounded():
    with pytest.raises(ValueError, match="label"):
        preview_stackchan_log(_SD + _WIFI, source_label="x" * 257)
