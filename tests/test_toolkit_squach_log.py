"""Synthetic SD sessions and unsupported storage sources."""

import pytest

from src.core import wardrive_import
from src.core.toolkit.squach_log import preview_squach_log
from src.core.wardrive import WIGLE_HEADER


NAME = "wigle-20260812-1130.csv"
HEADER = (
    "WigleWifi-1.6,appRelease=test,model=ESP32-2432S028R,release=test,"
    "device=SquachWatch,display=SquachWatch,board=cyd-gps,brand=Sunton,"
    f"star=Sol,body=3,subBody=0\n{WIGLE_HEADER}\n"
)
WIFI = (
    '02:00:00:00:00:01,"private, ""test""",[ESS],2026-08-12 11:30:05,6,2437,'
    "-51,12.0000000,-42.0000000,10,4,,,WIFI\n"
)
BLE = (
    "02:00:00:00:00:02,,Misc [LE],2026-08-12 11:30:06,0,,-73,"
    "12.0000000,-42.0000000,-1,5,,123,BLE\n"
)


def test_preview_reports_only_file_evidence_and_counts():
    data = HEADER + WIFI + BLE + BLE.replace("123,BLE", ",BLE")
    result = preview_squach_log(data.encode(), filename="/" + NAME)
    assert result.schema == "WigleWifi-1.6"
    assert result.file_board == "cyd-gps"
    assert (result.valid_rows, result.rejected_rows) == (3, 0)
    assert "SD export" in result.storage_evidence
    assert "internal history are unknown" in result.storage_evidence
    assert "private" not in repr(result)
    assert "02:00" not in repr(result)
    assert preview_squach_log(data) == result


def test_dual_band_build_can_save_a_five_ghz_row():
    row = WIFI.replace(",6,2437,", ",36,5180,")
    assert preview_squach_log(HEADER.replace("cyd-gps", "ws-c5-35-gps") + row).valid_rows == 1
    assert preview_squach_log(HEADER + row).rejected_rows == 1


def test_partial_rows_do_not_hide_later_records_or_count_an_unfinished_tail():
    data = HEADER + WIFI + 'bad,"unfinished\n' + BLE + WIFI[:30] + "\n" + WIFI.rstrip()
    result = preview_squach_log(data)
    assert (result.valid_rows, result.rejected_rows) == (2, 3)


@pytest.mark.parametrize("row", [
    WIFI.replace("02:", "zz:"),
    WIFI.replace("-51", "private"),
    WIFI.replace("12.0000000", "91.0000000"),
    WIFI.replace("-42.0000000", "nan"),
    WIFI.replace("08-12", "02-31"),
    WIFI.replace("2026", "2126"),
    WIFI.replace("[ESS]", "Misc [LE]"),
    WIFI.replace("2437", "2412"),
    WIFI.replace(",6,", ",invalid,"),
    WIFI.replace(",10,4,", ",10,256,"),
    WIFI.replace(",10,4,", ",2.5,4,"),
    WIFI.replace("WIFI", "BT"),
    BLE.replace(",0,,", ",6,2437,"),
    BLE.replace("123,BLE", "66000,BLE"),
    BLE.replace("Misc [LE]", "[ESS]"),
])
def test_bad_records_count_once(row):
    result = preview_squach_log(HEADER + row)
    assert (result.valid_rows, result.rejected_rows) == (0, 1)


@pytest.mark.parametrize("header", [
    "WigleWifi-1.6,appRelease=private\n" + WIGLE_HEADER + "\n",
    HEADER.replace("SquachWatch", "private"),
    HEADER.replace("ESP32-2432S028R", "private"),
    HEADER.replace("brand=Sunton", "brand=private"),
    HEADER.replace("release=test", "release=private"),
    HEADER.replace("cyd-gps", "cyd"),
    HEADER.replace("cyd-gps", "private"),
    HEADER.replace("board=", "board=private,board="),
    HEADER.replace("1.6", "1.4"),
    HEADER.replace("Channel,Frequency", "Frequency,Channel"),
])
def test_renaming_a_file_cannot_establish_sd_origin(header):
    with pytest.raises(ValueError, match="SD") as error:
        preview_squach_log(header + WIFI, filename=NAME)
    assert "private" not in str(error.value)


def test_watch_history_uses_the_same_columns_but_is_not_an_sd_file():
    header = (
        HEADER.replace("cyd-gps", "twatch-s3")
        .replace("Sunton", "LilyGo")
        .replace("ESP32-2432S028R", "LilyGo T-Watch S3 Plus")
    )
    with pytest.raises(ValueError, match="Internal history"):
        preview_squach_log(header + WIFI, filename=NAME)


@pytest.mark.parametrize("data", [None, b"", HEADER[:42], HEADER[:-5], HEADER.rstrip(), HEADER])
def test_absent_or_incomplete_file_never_means_an_empty_drive(data):
    with pytest.raises(ValueError, match="SD|WiGLE"):
        preview_squach_log(data)


@pytest.mark.parametrize("name", ["private.csv", "wigle-20260231-1130.csv", "../" + NAME])
def test_name_is_checked_as_text_only(name):
    with pytest.raises(ValueError, match="filename") as error:
        preview_squach_log(HEADER + WIFI, filename=name)
    assert name not in str(error.value)


@pytest.mark.parametrize("data", [b"private\xff", "private\ud800", HEADER + "private\0", HEADER + "x" * 513])
def test_invalid_input_does_not_escape_in_errors(data):
    with pytest.raises(ValueError) as error:
        preview_squach_log(data)
    assert "private" not in str(error.value)


def test_byte_and_record_limits_are_checked_before_import(monkeypatch):
    data = HEADER + WIFI.replace("private", "é")
    monkeypatch.setattr(wardrive_import, "TEXT_FILE_LIMIT", len(data))
    with pytest.raises(ValueError, match="size limit"):
        preview_squach_log(data)
    monkeypatch.setattr(wardrive_import, "TEXT_FILE_LIMIT", 4096)
    monkeypatch.setattr(wardrive_import, "ROW_LIMIT", 1)
    with pytest.raises(ValueError, match="row limit"):
        preview_squach_log(HEADER + BLE + BLE)
