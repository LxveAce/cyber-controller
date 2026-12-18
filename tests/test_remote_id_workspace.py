"""Synthetic Remote ID samples. No radio framing or device is involved."""

import json
from io import BytesIO

import pytest

from src.core.remote_id import decode_remote_id
from src.ui.web.offline_metadata_api import remote_id_summary, summarize_response


BASIC = b"\x02\x12DEMO-47".ljust(25, b"\0")
LOCATION = bytes.fromhex("12 20 00 2a 00 20bcbe00 c08782fe").ljust(25, b"\0")
SYSTEM = bytes.fromhex("42 00 c00e1602 20352bfd").ljust(25, b"\0")
OPERATOR = b"\x52\x00PILOT-03".ljust(25, b"\0")
PACK = b"\xf2\x19\x04" + BASIC + LOCATION + SYSTEM + OPERATOR
REPORT = json.dumps(dict(mac="02:00:00:00:00:41", basic_id="SENSOR-91", drone_lat=6.5,
                         drone_long=7.25, speed_mps=0, pilot_lat=-8.25, pilot_long=9.25,
                         operator_id="OP-41", rssi=-51, drone_altitude=102))


def test_complete_pack_decodes_fields_without_correlating_independent_samples():
    decoded = decode_remote_id(PACK)
    assert decoded.messages == ("Basic ID", "Location/Vector", "System", "Operator ID")
    assert decoded.basic_id == "DEMO-47"
    assert decoded.position == (1.25, -2.5)
    assert decoded.speed_mps == 10.5
    assert decoded.operator_id == "PILOT-03"
    assert decoded.operator_position == (3.5, -4.75)
    assert decode_remote_id(OPERATOR).basic_id is None
    assert decode_remote_id(BASIC).position is None


@pytest.mark.parametrize("flags,code,expected", [(0, 0, 0), (0, 255, 63.75), (1, 2, 65.25),
                                                  (1, 255, None)])
def test_speed_scales_and_unknown_fix(flags, code, expected):
    message = bytes([0x11, flags, 0, code]).ljust(25, b"\0")
    sample = decode_remote_id(message)
    assert sample.position is None
    assert sample.speed_mps == expected
    equator = message[:9] + LOCATION[9:]
    assert decode_remote_id(equator).position == (0, -2.5)


@pytest.mark.parametrize("bad", [
    b"", BASIC[:-1], LOCATION + b"\0", PACK[:-1], PACK + b"\0", b"\xf2\x19\x00",
    b"\xf2\x18\x01" + BASIC, b"\xf2\x19\x02" + BASIC + BASIC,
    b"\xf1\x19\x01" + BASIC, BASIC[:3] + b"\0" + BASIC[4:],
    LOCATION[:5] + bytes.fromhex("01e9a435") + LOCATION[9:],
])
def test_broken_samples_never_expose_a_partial_result(bad):
    with pytest.raises(ValueError):
        decode_remote_id(bad)
    reply = remote_id_summary(bad.hex(), shared=False)
    assert reply["status"] == "invalid" and "summary" not in reply


@pytest.mark.parametrize("message", [b"\x32", b"\x19", b"\x02\x30", b"\x52\x01"])
def test_unsupported_message_version_or_identifier(message):
    assert decode_remote_id(message.ljust(25, b"\0")) is None


@pytest.mark.parametrize("text", [REPORT, PACK.hex(), "Pilot: https://maps.google.com/?q=6.5,7.25"])
def test_shared_summary_masks_ids_and_both_locations_in_response_bytes(text):
    data = text.encode()
    status, body, headers = summarize_response(
        content_type="application/vnd.cc.remote-id", content_length=len(data),
        read_body=BytesIO(data).read, summarize=None)
    assert status == 200 and headers["Cache-Control"] == "no-store"
    summary = json.loads(body)["summary"]
    assert summary["Aircraft information"] == "Self-reported and unverified"
    assert summary["Operator position"] == "Masked"
    for key in ("Basic ID", "Operator ID", "Drone position", "MAC", "Altitude (m)"):
        assert summary.get(key, "Unknown") in ("Masked", "Unknown")
    assert all(secret not in body.decode() for secret in (
        "DEMO-47", "PILOT-03", "1.25", "-2.5", "3.5", "-4.75",
        "02:00:", "SENSOR-91", "OP-41", "6.5", "7.25", "-8.25", "9.25"))


def test_report_does_not_supply_missing_values_from_raw_or_guess_a_fix():
    report = json.dumps({"mac": "02:00:00:00:00:41", "drone_lat": 8, "raw": PACK.hex()})
    fields = remote_id_summary(report, shared=False)["summary"]
    assert fields["Source"] == "Reported by sensor"
    assert fields["Drone position"] == fields["Basic ID"] == fields["Operator ID"] == "Unknown"
    assert fields["Horizontal speed (m/s)"] == "Unknown"
