"""Offline Bluetooth classification evidence from synthetic advertisements."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from src.core.alerts.categories import load_categories
from src.core.alerts.classify import assess_ble, classify_ble
from src.core.alerts.drive_watch import DriveWatch
from src.core.ble_analyzer import BleAnalyzerModel
from src.core.ble_numbers import lookup_company
from src.core.field.hub import FieldHub
from src.core.field.observation import Observation
from src.core.field.source import SourceRef
from src.core.observe.store import ObservationStore


SOURCE = SourceRef("import", "test", via="", hops=None, air=False)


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
    ("apple away frame", maker(0x004C, b"\x12\x19\x10" + bytes(24)),
     maker(0x004C, b"\x12\x18\x10" + bytes(24)), "airtag", "high"),
    ("beacon", maker(0x004C, b"\x02\x15" + bytes(21)),
     maker(0x004C, b"\x02\x14" + bytes(21)), "ibeacon", "high"),
    ("snap glasses", service(0xFE45) + maker(0x03C2),
     service(0xFE46) + maker(0x03C3), "glasses", "medium"),
    ("toy service", long_service("F000BB0304514000B000000000000000"),
     long_service("F000BB0304514000B000000000000001"), "adult", "medium"),
    ("maker payload", maker(0x026C, b"\xff\x21"),
     maker(0x026C, b"\xff\x22"), "adult", "medium"),
    ("body camera marker", maker(0xFFFF, b"BWCDEVICE"), maker(0xFFFF, b"BWCDEVIC"), "axon", "high"),
    ("reversed marker", service_data(0x1234, b"ECIVEDCWB"),
     service_data(0x1234, b"ECIVEDCWX"), "axon", "high"),
    ("fox test beacon", field(0x21, bytes.fromhex("904B5AC6445F268E2B451471010004DD01")),
     field(0x21, bytes.fromhex("904B5AC6445F268E2B451471010004DD02")), "hacker", "low"),
    ("remote id data", service_data(0xFFFA, b"\x0d" + bytes(26)),
     service_data(0xFFFA, b"\x0e" + bytes(26)), "drone", "medium"),
    ("biscuit", field(9, b"Biscuit") + long_service("4B9131C3C9C5CC8F9E45B51F01C2AF4F"),
     long_service("4B9131C3C9C5CC8F9E45B51F01C2AF4F"), "hacker", "medium"),
    ("service prefix", long_service("53564C0E92A6D5BBD44B000000000000"),
     long_service("53564C0E92A6D5BBD44A000000000000"), "adult", "high"),
    ("maker prefix", maker(0x00FF, bytes.fromhex("6DB643CE97FE427C")),
     maker(0x00FF, bytes.fromhex("6DB643CE97FE427D")), "adult", "high"),
    ("SVA", maker(0x0027, b"SVA"), maker(0x0027, b"SVB"), "adult", "medium"),
    ("unpaired", maker(76, b"\x07\x19\x05\x00\x55" + bytes(22)),
     maker(76, b"\x07\x19\x05\x00\x54" + bytes(22)), "airtag", "medium"),
    ("near owner", maker(76, b"\x12\x02\x00\x00"), maker(76, b"\x12\x01\x00"), "airtag", "low"),
    ("voice assistant", maker(76, b"\x08\x07\x00\x07" + bytes(5)),
     maker(76, b"\x08\x07\x00\x06" + bytes(5)), "listener", "high"),
    ("DULT", long_service("852A9F57C52AED8826C2F41201001915"),
     long_service("852A9F57C52AED8826C2F41201001914"), "airtag", "medium"),
    ("partial Raven", service(0x3100), service(0x3101), "raven", "medium"),
    ("shared service", service(0xFEAA), service(0xFEAB), "google_tag", "low"),
    ("glasses service alone", service(0xFE45), service(0xFE46), "glasses", "low"),
    ("Axon service", service(0xFC81), service(0xFC82), "axon", "high"),
    ("battery and name", maker(0x09C8) + field(9, b"FS Ext Battery"),
     maker(0x09C9) + field(9, b"FS Ext Battery"), "flock", "medium"),
])
def test_labeled_payload_and_lookalike(family, positive, lookalike, category, confidence):
    assert len(positive) <= 62, family
    result = assess_ble(sighting(positive))
    hit, = result.verdicts
    assert (hit.category, hit.confidence) == (category, confidence), family
    assert result.reason == hit.evidence
    assert any(word in hit.evidence for word in
               ("unverified", "unknown", "possible", "benign", "self-reported"))
    miss = assess_ble(sighting(lookalike))
    assert miss.confidence == "none" and miss.reason, family


def test_a_separated_tag_frame_as_the_firmware_builds_it_is_graded():
    frame = (bytes([0x1E, 0xFF, 0x4C, 0x00, 0x12, 0x19, 0x10])
             + bytes(range(0xA0, 0xB6)) + bytes([0x01, 0x00]))
    assert len(frame) == 31
    result = assess_ble(sighting(frame.hex()))
    hit, = result.verdicts
    assert (hit.category, hit.confidence) == ("airtag", "high")
    assert result.reason == "Apple Find My away frame; owner and device identity unverified"


# The top two bits are the battery and change nothing about the kind.
FIND_MY_KINDS = [
    (0x00, "Apple device or homemade tag", "medium"),
    (0xC0, "Apple device or homemade tag", "medium"),
    (0x10, "AirTag", "high"),
    (0xD0, "AirTag", "high"),
    (0x20, "Find My accessory", "high"),
    (0x64, "Find My accessory", "high"),
    (0x30, "Find My headphones", "medium"),
    (0xB0, "Find My headphones", "medium"),
]


def away_frame(status):
    return maker(76, bytes([0x12, 0x19, status]) + bytes(range(0xA0, 0xB6)) + b"\x01\x00")


@pytest.mark.parametrize("status,label,grade", FIND_MY_KINDS)
def test_the_status_byte_names_what_sends_a_separated_frame(status, label, grade):
    hit, = classify_ble(sighting(away_frame(status)))
    assert (hit.category, hit.label, hit.confidence) == ("airtag", label, grade)
    assert "unverified" in hit.evidence
    assert label == "AirTag" or label in hit.evidence and "AirTag" not in hit.evidence


@pytest.mark.parametrize("status,label,grade", FIND_MY_KINDS)
def test_a_near_owner_frame_is_named_by_the_same_bits(status, label, grade):
    hit, = classify_ble(sighting(maker(76, bytes([0x12, 0x02, status, 0]))))
    assert (hit.category, hit.label, hit.confidence) == ("airtag", label, "low")


def test_the_category_name_covers_every_kind_and_saved_choices_still_hold(tmp_path):
    row, = (row for row in load_categories() if row["key"] == "airtag")
    assert row == {"key": "airtag", "label": "AirTag / Find My", "priority": 10, "default": False}
    pairing, = classify_ble(sighting(maker(76, b"\x07\x19\x05\x00\x55" + bytes(22))))
    assert pairing.label == "AirTag"
    for saved, notices in ((["airtag"], 1), (["tile"], 0), ([], 0)):
        watch = DriveWatch(FieldHub(), dict, tmp_path)
        watch._settings = {"categories": saved}
        watch._evidence = []
        for when in (100.0, 101.0):
            watch._process("observation", replace(sighting(away_frame(0x30)), heard_at=when))
        assert len(watch.feed().rows) == notices, saved


def test_a_tracker_service_alone_is_not_called_an_airtag():
    dult = long_service("852A9F57C52AED8826C2F41201001915")
    for payload in (service(0xFD44), service(0xFCB2), dult):
        hit, = classify_ble(sighting(payload))
        assert (hit.category, hit.label, hit.confidence) == ("airtag", "Tracker tag", "medium")


@pytest.mark.parametrize("status,label,grade", FIND_MY_KINDS)
def test_every_kind_that_can_be_hidden_raises_a_drive_notice(tmp_path, status, label, grade):
    watch = DriveWatch(FieldHub(), dict, tmp_path)
    watch._settings = {"categories": ["airtag"]}
    watch._evidence = []
    heard = sighting(away_frame(status))
    for when in (100.0, 101.0):
        watch._process("observation", replace(heard, heard_at=when, received_at=when))
    row, = watch.feed().rows
    assert (row["state"], row["label"], row["confidence"]) == ("new", label, grade)


@pytest.mark.parametrize("payload,reason", [
    ("05FF4D03", "truncated"),
    ("04035AFD00", "truncated"),
    ("020106", "generic"),
    (service(0x1234), "Ambiguous"),
    (maker(76, b"\x12\x02"), "truncated"),
    (maker(76, b"\x12\x19" + bytes(24)), "truncated"),
    (maker(76, b"\x07\x19" + bytes(4) + b"\x55"), "truncated"),
    (maker(76, b"\x07\x19\x01\x0e\x20\x00\x55" + bytes(20)), "Ambiguous"),
    (maker(76, b"\x08\x07\x00\x07"), "truncated"),
    (maker(76, b"\x02\x15" + bytes(20)), "truncated"),
    (service_data(0xFEAA, b"\x41" + bytes(19)), "incomplete"),
    (service_data(0xFFFA, b"\x0d" + bytes(25)), "truncated"),
    (service(0xFEED) + service(0xFD5A), "ambiguous"),
    (service(0xFD5A) + service(0xFEED), "ambiguous"),
    (maker(76, b"\x12\x02\x00\x00") + maker(76), "ambiguous"),
    (maker(0x0C19) + maker(0x02F2), "ambiguous"),
    (service_data(0xFEAA, b"a") + service_data(0xFEAA, b"b"), "ambiguous"),
    (service(0xFD5A) + "0001", "malformed"),
])
def test_incomplete_generic_and_ambiguous_samples_have_reasons(payload, reason):
    result = assess_ble(sighting(payload))
    assert not result.verdicts
    assert reason.lower() in result.reason.lower()
    assert classify_ble(sighting(payload)) == []


def test_name_alone_remains_a_spoofable_hint():
    result = assess_ble(sighting(name="AirTag"))
    hit, = result.verdicts
    assert hit.confidence == "low" and "spoofable" in result.reason
    assert "no payload" in result.reason


def test_extra_markers_do_not_promote_a_test_beacon():
    beacon = long_service("904B5AC6445F268E2B451471010004DD")
    hit, = classify_ble(sighting(beacon + service(0xFD5A)))
    assert hit.confidence == "low" and "hint only" in hit.evidence


@pytest.mark.parametrize("payload,category,grade", [
    (field(9, b"Bodyworn"), "axon", "low"),
    (service(0xFD5F) + maker(0x01AC), "glasses", "low"),
    (maker(0x09C8) + field(9, b"Battery"), "flock", "low"),
    (maker(76, b"\x02\x15" + bytes(22)), "ibeacon", "low"),
    (service_data(0xFEAA, b"\x41" + bytes(33)), "google_tag", "high"),
])
def test_confidence_tracks_the_available_fields(payload, category, grade):
    hit, = classify_ble(sighting(payload))
    assert (hit.category, hit.confidence) == (category, grade)


def test_report_never_combines_new_bytes_with_an_old_name_or_hint():
    analyzer = BleAnalyzerModel()
    event = {"mac": "02:00:00:00:00:01"}
    analyzer.observe(event | {"name": "FS Ext Battery"}, 1)
    device = analyzer.observe(event | {"advertisement_hex": maker(0x09C8)}, 2)
    assert device.to_dict()["assessment"]["confidence"] == "low"
    assert device.to_dict()["vendor"].startswith("ID hint")
    for raw in ("05ff4d03", "x", "00" * 256, True):
        row = analyzer.observe(event | {"advertisement_hex": raw}, 3).to_dict()
        assert not row["vendor"] and row["assessment"]["confidence"] == "none"
        assert row["assessment"]["reason"]
        assert not row["kind"] and not row["tracker"]
    assert "assessment" not in analyzer.observe(event, 4).to_dict()


def report(desk, company):
    event = SimpleNamespace(event_type="ble_found", data={
        "mac": "02:00:00:00:00:01", "advertisement_hex": maker(company),
    })
    desk.field.ingestor._notify_observers(event, "USB-1")


def test_refresh_reports_shows_only_the_current_advertised_company():
    from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
    from tests.workspace.test_wire_ble_reports import NEWEST, PAGE, READ, device, heard
    from tests.workspace.test_wire_fleet import desktop

    with desktop(ports=()) as desk:
        client = desk.client
        store = client.application.extensions["cc_observed"] = ObservationStore()
        _, boot, _ = bootstrap(client, PAGE)
        assert not boot["capabilities"].get("fixture")
        call = dict(id=READ, documentId=boot["documentId"], revision=boot["revision"],
                    registryRevision=client.get(COMMANDS).json["revision"], request=NEWEST)
        for company in (0x0C19, 0x02F2):
            report(desk, company)
            store.take(device(1, company=company), heard(1))
            reply = client.post(INVOKE, headers=desk.headers, json=call)
            assert reply.status_code == 200
            row, = reply.json["result"]["devices"]["rows"]
            assert lookup_company(company) and row["vendor"] == lookup_company(company)
            assert row["name"] == "" and "advertisement_hex" not in row
            saved, = client.get("/api/analyzers").json["ble"]["rows"]
            assert saved["assessment"]["category"] == "camera"
            assert saved["assessment"]["confidence"] == "high"
            assert "unknown" in saved["assessment"]["reason"]
        reply = client.post(INVOKE, headers=desk.headers, json=call | {"documentId": "expired"})
        assert reply.status_code == 409 and reply.json["refused"] and "result" not in reply.json
