import json

import pytest

from src.core.toolkit.skid_settings import preview_skid_settings


DISPLAY = {
    "light": False,
    "mode": 3,
    "brightness": 47,
    "saturation": 192,
    "color": 0x448822,
    "color2": 0x112233,
    "cycle": 45,
}
MOTION = {"speed": 77, "reverse": True, "palette": 4}
EFFECTS = {"effectMs": 950, "nightFloor": 12, "strobeDuty": 31}
SECRET = "synthetic-private-marker"


def test_unversioned_2_1_0_export_shows_only_display_fields():
    expected = DISPLAY | MOTION | EFFECTS | {"mode": 21}
    rule = {
        "enabled": False, "buzzer": True, "pattern": 2, "brightness": 120,
        "confidence": 1, "color": 9, "color2": 17, "duration": 6, "cooldown": 77,
        "period": 800, "frequency": 440, "whilePresent": False,
    }
    export = {
        **expected,
        "alerts": [rule] * 26,
        "survey": True,
        "channel": 7,
        "buzzer": True,
        "power": 375,
        "minRssi": -67,
        "deauthThreshold": 56,
        "board": "xiao_s3",
        "chip": "esp32s3",
        "private": SECRET,
        SECRET: {"brightness": 100},
    }
    original = json.dumps(export, indent=2)
    data = original.encode()
    assert preview_skid_settings(data) == expected
    assert data.decode() == original


@pytest.mark.parametrize("options", [{}, MOTION, EFFECTS, {"reverse": False}, {"nightFloor": 0}])
def test_missing_options_are_never_filled_from_defaults(options):
    export = DISPLAY | options
    assert preview_skid_settings(json.dumps(export)) == export


@pytest.mark.parametrize("key, value", [
    ("version", "2.1.0"), ("version", "9.9.9"), ("schemaVersion", 5),
    ("settings_version", None), ("firmwareVersion", SECRET),
])
def test_tagged_files_have_no_verified_serializer(key, value):
    with pytest.raises(ValueError, match="unversioned") as exc:
        preview_skid_settings(json.dumps(DISPLAY | {key: value}))
    assert SECRET not in str(exc.value)


@pytest.mark.parametrize("key, low, high", [
    ("mode", 0, 21), ("brightness", 0, 255), ("saturation", 0, 255),
    ("color", 0, 16777215), ("color2", 0, 16777215), ("cycle", 2, 3600),
    ("speed", 1, 100), ("palette", 0, 5), ("effectMs", 200, 60000),
    ("nightFloor", 0, 100), ("strobeDuty", 5, 90),
])
def test_integer_options_are_bounded_and_never_coerced(key, low, high):
    for value in (low, high):
        assert preview_skid_settings(json.dumps(DISPLAY | {key: value}))[key] == value
    for bad in (low - 1, high + 1, True, float(low), str(low), None, [], {SECRET: 1}):
        with pytest.raises(ValueError, match=key) as exc:
            preview_skid_settings(json.dumps(DISPLAY | {key: bad}))
        assert SECRET not in repr(exc.value)


@pytest.mark.parametrize("key", ["light", "reverse"])
@pytest.mark.parametrize("bad", [1, 0, None, "false", SECRET])
def test_switches_require_booleans(key, bad):
    with pytest.raises(ValueError, match=key) as exc:
        preview_skid_settings(json.dumps(DISPLAY | {key: bad}))
    assert SECRET not in repr(exc.value)


@pytest.mark.parametrize("key", DISPLAY)
def test_incomplete_display_is_refused(key):
    with pytest.raises(ValueError, match="Missing"):
        preview_skid_settings(json.dumps({k: v for k, v in DISPLAY.items() if k != key}))


@pytest.mark.parametrize("extra", [
    r'"br\u0069ghtness": 75', '"private":{"x":1,"x":2}', '"x":NaN', '"x":Infinity',
])
def test_reject_ambiguous_json_even_in_discarded_fields(extra):
    data = json.dumps(DISPLAY | {"hidden": SECRET})[:-1] + "," + extra + "}"
    with pytest.raises(ValueError, match="JSON") as exc:
        preview_skid_settings(data)
    assert SECRET not in repr(exc.value)
    assert exc.value.__context__ is None


@pytest.mark.parametrize("data", [
    "[]", "null", "", '{"settings":' + json.dumps(DISPLAY) + "}",
    '{"' + SECRET + '":', b'"\xff"', "\ud800", "[" * 4000 + "]" * 4000,
    '{"x":' + "9" * 6000 + "}", SECRET.encode() + b"\xff",
])
def test_invalid_input_cannot_expose_original_decoder_errors(data):
    with pytest.raises(ValueError) as exc:
        preview_skid_settings(data)
    assert SECRET not in repr(exc.value)
    assert exc.value.__context__ is None


def test_limit_counts_utf8_bytes_before_parsing():
    data = json.dumps(DISPLAY | {"extra": "é"}, ensure_ascii=False)
    data += " " * (10_000 - len(data.encode()))
    assert preview_skid_settings(data) == DISPLAY
    for invalid in (data + " ", data.encode() + b" "):
        with pytest.raises(ValueError, match="10,000"):
            preview_skid_settings(invalid)
