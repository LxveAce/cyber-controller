"""Offline Bluetooth classification evidence from synthetic advertisements."""

import pytest

from src.core.alerts.classify import assess_ble, classify_ble
from src.core.field.observation import Observation
from src.core.field.source import SourceRef


SOURCE = SourceRef("host_wifi", "test", "", None, False)


def sighting(advertisement_hex=None, name="", mfgr_id=None):
    return Observation(
        kind="ble", address="AA:BB:CC:00:00:01", address_type="random", name=name,
        name_hex=None, auth="", auth_raw=None, channel=None, frequency_mhz=None,
        band="", rssi=None, rssi_estimated=False, flags=None, mfgr_id=mfgr_id,
        rcois="", heard_at=1.0, received_at=1.0, lat=None, lon=None,
        alt_m=None, accuracy_m=None, source=SOURCE, session_id=None, seq=None,
        advertisement_hex=advertisement_hex,
    )


def field(kind, body):
    return (bytes([len(body) + 1, kind]) + body).hex()


def service(number):
    return field(3, number.to_bytes(2, "little"))


def maker(number, body=b""):
    return field(255, number.to_bytes(2, "little") + body)


def long_service(value):
    return field(7, bytes.fromhex(value))


def service_data(number, body):
    return field(0x16, number.to_bytes(2, "little") + body)


@pytest.mark.parametrize("family,positive,lookalike,category,confidence", [
    ("body camera", maker(0x034D), maker(0x034E), "axon", "high"),
    ("battery", maker(0x09C8), maker(0x09C9), "flock", "low"),
    ("camera", maker(0x0C19), maker(0x0C1A), "camera", "high"),
    ("glasses", service(0xFD5F) + maker(0x01AB), service(0xFD5E) + maker(0x01AC), "glasses", "medium"),
    ("raven", "".join(service(n) for n in (0x3100, 0x3200, 0x3300, 0x3400, 0x3500)), service(0x3600), "raven", "high"),
    ("adult service", service(0x1900), service(0x1901), "adult", "medium"),
    ("smart tag", service(0xFD5A), service(0xFD5B), "samsung_tag", "high"),
    ("chipolo", service(0xFE33), service(0xFE34), "google_tag", "medium"),
    ("tile", service(0xFEED), service(0xFEEE), "tile", "high"),
    ("find my", service(0xFD44), service(0xFD45), "airtag", "medium"),
    ("flipper", service(0x3081), service(0x3084), "hacker", "high"),
    ("sonos", service(0xFE07), service(0xFE08), "listener", "medium"),
    ("serial", service(0x1101), service(0x1102), "skimmer", "low"),
    ("remote id", service(0xFFFA), service(0xFFFB), "drone", "low"),
    ("accessory", long_service("6F2E17DF1418E59FA846329538BBCCE8"),
     long_service("6F2E17DF1418E59FA846329538BBCCE9"), "flock", "high"),
    ("google frame", service_data(0xFEAA, b"\x40" + bytes(20)),
     service_data(0xFEAA, b"\x42" + bytes(20)), "google_tag", "high"),
    ("apple away frame", maker(0x004C, b"\x12\x19" + bytes(27)),
     maker(0x004C, b"\x12\x18" + bytes(27)), "airtag", "high"),
    ("beacon", maker(0x004C, b"\x02\x15" + bytes(21)),
     maker(0x004C, b"\x02\x14" + bytes(21)), "ibeacon", "high"),
    ("snap glasses", service(0xFE45) + maker(0x03C2),
     service(0xFE46) + maker(0x03C3), "glasses", "medium"),
    ("toy service", long_service("F000BB0304514000B000000000000000"),
     long_service("F000BB0304514000B000000000000001"), "adult", "medium"),
    ("maker payload", maker(0x026C, b"\xff\x21"),
     maker(0x026C, b"\xff\x22"), "adult", "medium"),
])
def test_labeled_payload_and_lookalike(family, positive, lookalike, category, confidence):
    hit, = classify_ble(sighting(positive))
    assert (hit.category, hit.confidence) == (category, confidence), family
    assert hit.evidence and any(word in hit.evidence for word in
                                ("unverified", "unknown", "possible", "benign"))
    miss = assess_ble(sighting(lookalike))
    assert not miss.verdicts and miss.reason, family


@pytest.mark.parametrize("payload,reason", [
    ("05FF4D03", "truncated"),
    ("04035AFD00", "truncated"),
    ("020106", "generic"),
    (service(0x1234), "Ambiguous"),
])
def test_incomplete_generic_and_ambiguous_samples_have_reasons(payload, reason):
    result = assess_ble(sighting(payload))
    assert not result.verdicts
    assert reason.lower() in result.reason.lower()


def test_name_alone_remains_a_spoofable_hint():
    result = assess_ble(sighting(name="AirTag"))
    hit, = result.verdicts
    assert hit.confidence == "low" and "spoofable" in result.reason
    assert "no payload" in result.reason
