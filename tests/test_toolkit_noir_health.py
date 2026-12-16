import json

import pytest

from src.core.toolkit.noir_health import MAX_RECORD_BYTES, ComponentReading, review_noir_health


_CLOCK = dict(recorded_at_ms=800, now_ms=1000, max_age_ms=200)
_HEALTH = dict(version="0.6.0", exclusiveModes=True, cameraReady=True, sd=False)
_STATUS = dict(supported=True, exclusiveModes=True, mode="field", wifiReady=False)


def _line(fields, **changes):
    return (json.dumps({**fields, **changes}, ensure_ascii=False) + "\n").encode()


def test_health_keeps_reported_flags_and_counts_separate_from_observations():
    raw = _line(
        _HEALTH, cameraDecodeErrors=3, sdFree=0, logErrors=2, fix=False, gpsGood=42,
        gpsFail=0, buzzer=True, muted=True, irPaused=True, rec=False, detected=True,
        irDet=True, wd=True, wdWifiLogged=7, recent=[{"src": "private"}],
        radioAlert={"name": "private"}, lat=12.345, lon=67.89, wave=[8, 11],
        time="nofix+501s", uptime=501,
    )
    result = review_noir_health(raw, **_CLOCK)
    assert (result.reply, result.age_ms, result.freshness) == ("health", 200, "fresh")
    assert result.current == (
        ComponentReading("camera", "cameraReady", True),
        ComponentReading("camera", "cameraDecodeErrors", 3),
        ComponentReading("storage", "sd", False),
        ComponentReading("storage", "sdFree", 0),
        ComponentReading("storage", "logErrors", 2),
        ComponentReading("gps", "fix", False),
        ComponentReading("gps", "gpsGood", 42),
        ComponentReading("gps", "gpsFail", 0),
        ComponentReading("audio", "buzzer", True),
        ComponentReading("audio", "muted", True),
        ComponentReading("infrared", "irPaused", True),
        ComponentReading("recorder", "rec", False),
    )
    assert result.unknown_fields == ()
    assert "private" not in repr(result)
    assert "12.345" not in repr(result)


@pytest.mark.parametrize("mode", ["field", "dashboard"])
def test_status_never_promotes_activity_or_support_to_readiness(mode):
    data = _line(
        _STATUS, mode=mode, bleScanning=True, wifiScanning=False, logErrors=1,
        freeHeap=100, target="private", watch="private", events=13, profile="private",
    )
    result = review_noir_health(data.decode(), firmware_version="0.6.0", **_CLOCK)
    assert result.reply == "status"
    assert ComponentReading("ble", "bleReady", None) in result.reported
    assert result.current == (
        ComponentReading("wifi", "wifiReady", False),
        ComponentReading("wifi", "wifiScanning", False),
        ComponentReading("ble", "bleScanning", True),
        ComponentReading("capture", "logErrors", 1),
        ComponentReading("memory", "freeHeap", 100),
    )
    assert result.unknown_fields == ()
    assert "private" not in repr(result)


def test_absent_components_stay_unknown_even_with_observations_and_embedded_status():
    data = _line(
        dict(version="0.6.0", exclusiveModes=True, detected=True, wdTotal=20),
        name=_line(_STATUS, bleReady=True).decode(), alprAlert={"sd": True, "cameraReady": True},
        gpsPrivate=1, gpsExtra=2, sdLabel="private", cameraNote="private",
    )
    result = review_noir_health(data, **_CLOCK)
    assert result.reported and all(item.value is None for item in result.reported)
    assert not result.current
    assert dict(result.unknown_fields) == {"camera": 1, "gps": 2, "storage": 1, "other": 1}
    assert "private" not in repr(result).lower()


@pytest.mark.parametrize(("recorded", "age", "freshness"), [(799, 201, "stale"), (None, None, "unknown")])
def test_only_capture_time_can_make_a_reading_current(recorded, age, freshness):
    data = _line(_HEALTH, time="2026-01-01T00:00:00Z", uptime=0)
    result = review_noir_health(data, recorded_at_ms=recorded, now_ms=1000, max_age_ms=200)
    assert (result.age_ms, result.freshness) == (age, freshness)
    assert ComponentReading("camera", "cameraReady", True) in result.reported
    assert not result.current


def test_split_reply_including_multibyte_text_and_escaped_newline():
    raw = _line(_STATUS, target='ø\n"[[[[[[[[[[[' + _line(_HEALTH).decode(), bleReady=True)
    chunks = [raw[i:i + 1] for i in range(len(raw))]
    result = review_noir_health(chunks, firmware_version="0.6.0", **_CLOCK)
    assert result == review_noir_health(raw, firmware_version="0.6.0", **_CLOCK)
    assert ComponentReading("ble", "bleReady", True) in result.current
    assert all(item.category != "camera" for item in result.reported)


@pytest.mark.parametrize(("data", "version"), [
    (_line(_HEALTH, version="0.7.0"), None),
    (_line(_HEALTH, version=None), "0.6.0"),
    (_line(_HEALTH), "0.5.0"),
    (_line(_STATUS), None),
    (_line(_STATUS), "0.5.0"),
    (_line(_STATUS, version="future"), "0.6.0"),
])
def test_requires_evidence_for_the_supported_build(data, version):
    with pytest.raises(ValueError, match="version"):
        review_noir_health(data, firmware_version=version, **_CLOCK)


@pytest.mark.parametrize(("key", "value"), [
    ("cameraReady", 1), ("sd", "false"), ("fix", None), ("gpsGood", True),
    ("sdTotal", -1), ("logErrors", 2**32), ("cameraFrames", 1.5), ("irEn", {}),
])
def test_rejects_wrong_types_and_ranges(key, value):
    with pytest.raises(ValueError, match=key):
        review_noir_health(_line(_HEALTH, **{key: value}), **_CLOCK)


@pytest.mark.parametrize("data", [
    b"", b"private.csv\n", b"[]\n", b"\xff\n", b"{}\n", _line(_HEALTH)[:-1],
    _line(_HEALTH) + _line(_STATUS), _line({"name": _line(_HEALTH).decode()}),
    _line({"version": "0.6.0", "firmware": "private"}),
    _line({"version": "0.6.0", "exclusiveModes": True}),
    _line(_HEALTH, wifiReady=True), _line(_STATUS, mode="private"),
    _line(_STATUS, supported=1), _line(_HEALTH, exclusiveModes=False),
    _line(_HEALTH, name=float("nan")), _line(_HEALTH)[:-2] + b',"n":1e999}\n',
    _line(_HEALTH)[:-2] + b',"sd":true}\n',
    _line(_HEALTH)[:-2] + b',"private":' + b"[" * 8 + b"]" * 8 + b"}\n",
])
def test_rejection_is_atomic_and_does_not_echo_input(data):
    original = [_line(_HEALTH)]
    before = review_noir_health(original, **_CLOCK)
    rejected = [data[:3], data[3:]]
    with pytest.raises(ValueError) as error:
        review_noir_health(rejected, firmware_version="0.6.0", **_CLOCK)
    assert str(error.value) and "private" not in str(error.value)
    assert rejected == [data[:3], data[3:]]
    assert review_noir_health(original, **_CLOCK) == before


def test_size_limit_counts_all_bytes_across_chunks_including_terminator():
    padding = MAX_RECORD_BYTES - len(_line(_HEALTH, extra=""))
    raw = _line(_HEALTH, extra="x" * padding)
    assert review_noir_health(raw, **_CLOCK).current
    with pytest.raises(ValueError, match="large"):
        review_noir_health([raw[:-1], b" \n"], **_CLOCK)


def test_deeply_nested_unknown_fields_are_rejected_before_decoding():
    raw = _line(_HEALTH)[:-2] + b',"extra":' + b"[" * 2000 + b"]" * 2000 + b"}\n"
    with pytest.raises(ValueError, match="nesting"):
        review_noir_health(raw, **_CLOCK)


@pytest.mark.parametrize("changes", [
    {"now_ms": True}, {"recorded_at_ms": -1}, {"recorded_at_ms": 1001},
    {"max_age_ms": -1}, {"now_ms": 10.5},
])
def test_invalid_clock_metadata_is_rejected(changes):
    with pytest.raises(ValueError):
        review_noir_health(_line(_HEALTH), **{**_CLOCK, **changes})
