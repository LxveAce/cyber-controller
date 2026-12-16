import builtins
import io
import os
from dataclasses import asdict

import pytest

from src.core.toolkit import phone_survey
from src.core.toolkit.phone_survey import read_phone_survey


_HEADER = "uptime_ms,radio,address,address_type,channel,rssi_dbm,family,confidence,name,evidence\r\n"
_WIFI = '15000,WiFi,02:00:00:00:AB:01,0,6,-54,"Example",1,"private, ""test""","one, two"\n'
_BLE = '15000,BLE,02:00:00:00:AB:02,1,0,-80,"Other",0,"",""\n'


def test_saves_count_repeated_targets_and_equal_clocks_without_exposing_rows():
    data = _HEADER + _WIFI + _BLE + _WIFI.replace("15000", "20000")
    survey = read_phone_survey(data.encode(), recording_ref="run-a")
    assert survey.rows == 3
    assert (survey.wifi_rows, survey.ble_rows) == (2, 1)
    assert survey.uptime_decreases == survey.missing_uptime_rows == 0
    assert survey.clock_basis == "Device uptime at save"
    assert survey.precision_ms == 1
    assert any("15 seconds" in note for note in survey.time_uncertainty)
    assert any("No UTC" in note for note in survey.time_uncertainty)
    for value in ("private", "one, two", "02:00", "Example", "15000"):
        assert value not in str(asdict(survey))


def test_same_filename_in_different_sessions_does_not_join_clocks():
    first = read_phone_survey(_HEADER + _WIFI, recording_ref="a/recon-00001.csv")
    second = read_phone_survey(
        _HEADER + _WIFI.replace("15000", "5000"), recording_ref="b/recon-00001.csv"
    )
    assert first.recording_ref == "a/recon-00001.csv"
    assert second.recording_ref == "b/recon-00001.csv"
    assert first.rows == second.rows == 1
    assert first.uptime_decreases == second.uptime_decreases == 0


def test_empty_and_missing_clocks_never_supply_an_epoch_or_precision():
    empty = read_phone_survey(_HEADER, recording_ref="empty")
    assert empty.rows == 0
    assert empty.precision_ms is None
    survey = read_phone_survey(_HEADER + _BLE.replace("15000", ""), recording_ref="missing")
    assert survey.missing_uptime_rows == survey.rows == 1
    assert survey.clock_basis == "Unknown"
    assert survey.precision_ms is None
    assert any("lack a save time" in note for note in survey.time_uncertainty)


def test_decreases_across_gaps_and_wraps_are_ambiguous():
    clocks = ["4294967295", "0", "15000", "", "5000", "5000"]
    data = _HEADER + "".join(_BLE.replace("15000", clock) for clock in clocks)
    survey = read_phone_survey(data, recording_ref="mixed")
    assert survey.ble_rows == 6
    assert survey.missing_uptime_rows == 1
    assert survey.uptime_decreases == 2
    assert survey.precision_ms == 1
    assert any("reset" in note and "wrap" in note for note in survey.time_uncertainty)


def test_companion_claims_are_never_resolved_or_paired(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected filesystem access")

    claim = "../private/companion.pcap"
    data = _HEADER + _WIFI.replace("one, two", claim)
    with monkeypatch.context() as guard:
        guard.setattr(builtins, "open", forbidden)
        guard.setattr(io, "open", forbidden)
        guard.setattr(os, "open", forbidden)
        guard.setattr(os, "stat", forbidden)
        survey = read_phone_survey(data, recording_ref="a/recon-00001.csv")
        with pytest.raises(ValueError, match="header"):
            read_phone_survey(
                _HEADER.replace("evidence", "companion") + _WIFI, recording_ref=claim
            )
    assert survey.rows == 1
    assert claim not in str(asdict(survey))
    assert any("shared clock" in note for note in survey.time_uncertainty)
    assert survey.recording_ref not in repr(survey)


@pytest.mark.parametrize("data,reason", [
    ("", "header"),
    ("time,event,recording\n15000,start,private.wav\n", "header"),
    (_WIFI, "header"),
    (_HEADER + _WIFI + _HEADER, "fields"),
    (_HEADER + _WIFI + _BLE.rstrip(), "unfinished"),
    (_HEADER + _WIFI + "private,short\n", "row"),
    (_HEADER + _WIFI.replace('two"', 'two",private'), "row"),
    (_HEADER + _WIFI.replace('two"', 'two'), "CSV"),
    (_HEADER + _WIFI.replace('two"', 'two"oops'), "CSV"),
    (_HEADER + _WIFI.replace("WiFi", "GPS"), "fields"),
    (_HEADER + _WIFI.replace("AB:01", "XX:01"), "fields"),
    (_HEADER + _WIFI.replace(",0,6,", ",256,6,"), "fields"),
    (_HEADER + _WIFI.replace(",0,6,", ",0,x,"), "fields"),
    (_HEADER + _WIFI.replace("-54", "-128"), "fields"),
    (_HEADER + _WIFI.replace(",1,", ",4,"), "fields"),
    (_HEADER + _WIFI.replace("15000", "4294967296"), "uptime"),
    (_HEADER + _WIFI.replace("15000", "-1"), "uptime"),
    (_HEADER + _WIFI.replace("15000", "1.5"), "uptime"),
    (_HEADER + _WIFI.replace("15000", "１２"), "uptime"),
    (_HEADER + _WIFI.replace("private", "\0"), "row"),
    (_HEADER + _WIFI.replace("private", "a\rb"), "row"),
    ((_HEADER + _WIFI).encode().replace(b"private", b"\xff"), "UTF-8"),
    (_HEADER + _WIFI.replace("private", "\ud800"), "UTF-8"),
    (_HEADER + _WIFI.replace("private", "x" * 640), "too long"),
])
def test_refuses_unsupported_or_damaged_data_privately(data, reason):
    with pytest.raises(ValueError, match=reason) as error:
        read_phone_survey(data, recording_ref="private session")
    for value in ("private", "02:00", "15000", "one, two", "Example"):
        assert value not in str(error.value)


@pytest.mark.parametrize("ref", ["", "  ", "private\n", "private" * 40, None])
def test_requires_a_bounded_reference(ref):
    with pytest.raises(ValueError, match="recording reference") as error:
        read_phone_survey(_HEADER + _BLE, recording_ref=ref)
    assert "private" not in str(error.value)


def test_byte_and_row_limits_refuse_the_whole_file(monkeypatch):
    data = _HEADER + _WIFI
    monkeypatch.setattr(phone_survey, "_BYTE_LIMIT", len(data))
    assert read_phone_survey(data, recording_ref="test").rows == 1
    for oversized in (data.replace("private", "privaté"), data.encode() + b"x"):
        with pytest.raises(ValueError, match="size limit"):
            read_phone_survey(oversized, recording_ref="test")
    monkeypatch.setattr(phone_survey, "_BYTE_LIMIT", len(data + _BLE))
    monkeypatch.setattr(phone_survey, "_ROW_LIMIT", 1)
    with pytest.raises(ValueError, match="row limit"):
        read_phone_survey(data + _BLE, recording_ref="test")
