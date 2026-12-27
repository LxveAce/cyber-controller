import json
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import blake2s

import pytest

from src.core.field.aircraft import Aircraft, AircraftPoint
from src.core.field.alert import Alert
from src.core.field.codec import Page, csv_field
from src.core.field.drive import DrivePart, DriveSession, DriveWarning
from src.core.field.geo import Fix, FixHistory, TrackPoint, freshness, placement_accuracy
from src.core.field.hub import FieldHub
from src.core.field.mesh import LoraOperator, MeshMessage, MeshPacket, MeshPeer, MeshPoint
from src.core.field.node import HubMember, NodeHealth, NodePlan, ScannerNode
from src.core.field.observation import FrameEvent, Observation
from src.core.field.radio_units import band_of, channel_to_mhz, mhz_to_channel
from src.core.field.sdr import (
    DecoderJob,
    DecoderRecord,
    Receiver,
    Recording,
    SpectrumBin,
    SpectrumResult,
)
from src.core.field.source import FileKind, SourceFile, SourceRef

SOURCE = SourceRef("host_wifi", "adapter", via="", hops=None, air=False)
ADDRESS = "02:00:11:22:33:44"
FIX = Fix(100.0, 1.0, -2.0, None, 3.0, None, 0.4, None, "3d", 6, "gpsd", True)
FRAME = FrameEvent("probe", ADDRESS, None, 1, 2412, -50, 1, {"tier": 2}, 100.0, SOURCE)
BLE = Observation("ble", ADDRESS, "public", "", None, "", None, None, None, "", -65,
                  False, None, None, "", 100, 101, None, None, None, None,
                  SourceRef("host_ble", "adapter", via="", hops=None, air=False), None, 1)


def test_field_records_round_trip_through_json():
    stem = datetime.fromtimestamp(100, timezone.utc).strftime("%Y%m%d-%H%M%S")
    part = DrivePart(1, "part.csv", FileKind.WIGLE, 1, 20, "a" * 64, "complete", 100)
    file = SourceFile(part.filename, part.kind, part.sha256, 20, "WigleWifi-1.6",
                      {"app": "CC"}, 101, "upload", "", 1, 0, ("checked",))
    warning = DriveWarning("time", "Clock offset", 100, False, True)
    health = NodeHealth(10, 2, None, 3, 1, 0, 0, 0, 0, 1, "accepted", 100, "idle", "",
                        {"plan": {"result": "ok", "detail": "", "at": 100}})
    receiver = Receiver("rtlsdr:index0", "rtlsdr", 0, "", "USB", "", "", None, 0, None,
                        {"at": 101, "ok": True, "detail": "", "sample_loss": None})
    peak = SpectrumBin(1000000, 100, -20)
    point = AircraftPoint(100, 1, 2, 1000, 80, 90, None, "1200", -23, 4, False)
    best = MeshPoint(-90, 4, 1, None, None, None, 100)
    records = [
        SOURCE, file, part, warning, health, receiver, peak, point, best, FRAME, FIX,
        Page([FRAME.to_json()], 1, 0),
        Observation("wifi", ADDRESS, "", "abc", "616263", "[ESS]",
                    {"auth": 0, "pairwise": 0, "group": 0}, 1, 2412, "2.4", -50, False,
                    None, None, "", 100, 101, None, None, None, None, SOURCE, stem, 1),
        TrackPoint(100, 1, 2, None, None, None),
        DriveSession(stem, "drive", "import", "stopped", 100, 101, "full", (SOURCE,),
                     {"rows": 1}, (part,), (file,), (warning,), "1"),
        ScannerNode("abcdef123456", "node", "c3", "1", "2", "c3", 4, 0, ("wifi",), "US",
                    False, False, None, False, False, "ready", "", "", None, None, 101, "usb", health),
        NodePlan(1, "US", 1, 0, 10, 20, 50, False, (1,)),
        HubMember("abcdef123456", "pending", 1, -63, "", 1, False, 100),
        DecoderJob("job", "rtl_power", receiver.id, {"gain": "auto"}, "running", 100, None,
                   "", 1, 0, "rtl_power 1"),
        DecoderRecord(1, 100, "job", None, None, None, "", "", {"temperature": 20.5}),
        SpectrumResult("scan", receiver.id, 990000, 1010000, 100, ((100, (peak,)),), (peak,), "ended", ""),
        Recording("sample.wav", 100, 1000000, "fm", 1, 200, 8000, True),
        Aircraft("ABC123", "", "1200", "A1", 100, 101, 2, -23, -30, None, 1000, 80, 90,
                 None, None, 1, 2, 100, True, "import", point, None),
        MeshPeer("meshtastic", "ab12cd34", "", "", "", "", 100, 101, 2, best, None, None,
                 {"lat": 1, "lon": 2, "time": 100}, "air", False),
        MeshPacket(1, 100, "lorawan", 915000000, 7, 125000, -90, 4, 8, None, "uplink",
                   {"net_id": "abcdef"}, None),
        MeshMessage("mine-1", "meshcore", 0, "", None, "hello", 100, True, "queued", 0, ""),
        LoraOperator("abcdef", "test", True, 100, 101, 2, -90, True),
        Alert("a", 101, "test", "label", "low", ("seen",), "wifi", ADDRESS, "", "", -50, 1,
              100, 101, (SOURCE,), None, 1, "new", "", stem),
    ]
    for record in records:
        data = json.loads(json.dumps(record.to_json(), allow_nan=False))
        assert type(record).from_json(dict(data, extra=True)) == record


def test_aircraft_airspeed_and_total_placements_survive_storage():
    legacy = {
        "icao": "ABC123", "callsign": "", "category": "A1", "source": "import",
        "first_seen": 100, "last_seen": 120, "messages": 12, "gs_kt": 80, "position_valid": False,
    }
    restored = Aircraft.from_json(legacy)
    assert restored.airspeed_kt is None and restored.placements is None

    for speed, count in ((0.0, 0), (94.5, 10)):
        aircraft = replace(restored, airspeed_kt=speed, placements=count)
        assert Aircraft.from_json(json.loads(json.dumps(aircraft.to_json()))) == aircraft

    for change in ({"airspeed_kt": -1}, {"airspeed_kt": float("nan")},
                   {"placements": -1}, {"placements": 1.5}, {"placements": True}):
        with pytest.raises(ValueError):
            Aircraft.from_json(legacy | change)


@pytest.mark.parametrize("kind", ["ble", "bt"])
def test_label_only_bluetooth_reports_keep_a_stable_key_without_a_mac(kind):
    report = replace(BLE, kind=kind, address=None, address_type="", label="Sensor α")
    row = json.loads(json.dumps(report.to_json()))
    assert row["address"] is None
    assert Observation.from_json(row) == report
    assert report.key.startswith(f"{kind}:label:")
    assert Observation.from_json(dict(row, address="", rssi=-90, seq=12, name="new")).key == report.key
    assert replace(report, label="Sensor β").key != report.key
    assert replace(report, label=None, name=report.label).key == report.key
    assert replace(report, address=ADDRESS).key == ADDRESS


def test_bluetooth_keys_keep_unpaired_surrogates_distinct():
    report = replace(BLE, address=None, label=None, name="\ud800")
    digest = blake2s(b"\xed\xa0\x80", digest_size=16).hexdigest()
    assert report.key == f"ble:label:{digest}"
    assert len({report.key, replace(report, name="\ud801").key,
                replace(report, name="\udc00").key}) == 3
    assert replace(report, address=ADDRESS).key == ADDRESS
    plain = blake2s(b"sensor", digest_size=16).hexdigest()
    assert replace(report, name="sensor").key == f"ble:label:{plain}"


def test_observation_identity_requires_a_mac_or_a_bluetooth_label():
    legacy = BLE.to_json()
    legacy.pop("label")
    assert Observation.from_json(legacy) == BLE
    assert BLE.key == ADDRESS
    for change in ({"address": None}, {"address": "", "name": " "},
                   {"address": None, "label": "x" * 65}, {"address": "bad", "label": "sensor"},
                   {"kind": "wifi", "address": None, "label": "sensor"}):
        with pytest.raises(ValueError):
            Observation.from_json(legacy | change)
    with pytest.raises(ValueError):
        FrameEvent.from_json(dict(FRAME.to_json(), address=None))


@pytest.mark.parametrize("record, field, limit", [
    (FRAME, "frame_hex", 1024),
    (BLE, "advertisement_hex", 255),
])
def test_optional_evidence_survives_old_rows_and_full_size_pages(record, field, limit):
    legacy = record.to_json()
    assert legacy.pop(field) is None
    assert type(record).from_json(legacy) == record

    evidence = "aF" * limit
    enriched = replace(record, **{field: evidence})
    page = Page([enriched.to_json()], 1, 0)
    row = Page.from_json(json.loads(json.dumps(page.to_json()))).rows[0]
    assert row[field] == evidence
    assert type(record).from_json(row) == enriched

    for bad in ("a", "zz", "00 11", 12, evidence + "00"):
        with pytest.raises(ValueError):
            replace(record, **{field: bad})
        with pytest.raises(ValueError):
            type(record).from_json(legacy | {field: bad})


def test_advertisements_are_bluetooth_only_and_detail_stays_short():
    assert replace(BLE, kind="bt", advertisement_hex="00").advertisement_hex == "00"
    with pytest.raises(ValueError):
        replace(BLE, kind="wifi", advertisement_hex="00")
    with pytest.raises(ValueError):
        FrameEvent.from_json(dict(FRAME.to_json(), detail={"raw": "aa" * 81}))
    with pytest.raises(ValueError):
        Page.from_json(Page([{"note": "a" * 161}], 1, 0).to_json())


@pytest.mark.parametrize("network", ["meshtastic", "meshcore"])
def test_mesh_message_text_survives_storage_and_paging(network):
    message = MeshMessage("heard-1", network, 0, "", None, "a" * 160, 100, False, "heard", 0, "")
    assert MeshMessage.from_json(message.to_json()) == message

    full = replace(message, text="é" * 240)
    page = Page([full.to_json()], 1, 0)
    row = Page.from_json(json.loads(json.dumps(page.to_json()))).rows[0]
    assert MeshMessage.from_json(row) == full
    with pytest.raises(ValueError):
        MeshMessage.from_json(dict(row, text=full.text + "!"))
    with pytest.raises(ValueError):
        MeshMessage.from_json(dict(row, detail="a" * 161))


def test_invalid_and_missing_values_are_refused():
    for change in ({"rssi": -128}, {"count": True}, {"rule": "other"}, {"address": "xx"},
                   {"detail": {"tier": []}}, {"detail": {str(i): i for i in range(17)}},
                   {"source": {"family": "board"}}, {"heard_at": float("nan")}):
        with pytest.raises(ValueError):
            FrameEvent.from_json(FRAME.to_json() | change)
    with pytest.raises(ValueError):
        Page.from_json({"rows": [], "dropped": 0})
    with pytest.raises(ValueError):
        SourceRef.from_json(SOURCE.to_json() | {"id": "x" * 65})
    assert csv_field("=1") == "'=1"


def test_fix_history_and_placement_uncertainty():
    history = FixHistory(limit=2)
    history.add(FIX)
    history.add(replace(FIX, time_utc=102))
    history.add(replace(FIX, time_utc=104))
    history.add(replace(FIX, sure=False))
    assert history.nearest(100).time_utc == 102
    assert history.nearest(145) is None
    assert freshness(FIX, 105) == "fresh"
    assert freshness(FIX, 106) == "stale"
    assert freshness(replace(FIX, sure=False), 100) == "rejected"
    assert freshness(None, 100) == "missing"
    assert placement_accuracy(FIX, 98, air=True) == 58.5
    axes = Fix.from_json(dict(FIX.to_json(), epx=3.5, epy=4.5))
    assert placement_accuracy(axes, 100, air=False) == 4.5
    assert placement_accuracy(replace(FIX, hdop=None), 100, air=True) is None


def test_wifi_centers_and_transition_mode():
    for band, channel, mhz in (("2.4", 1, 2412), ("2.4", 14, 2484), ("5", 36, 5180),
                               ("6", 1, 5955), ("6", 2, 5935), ("6", 233, 7115)):
        assert channel_to_mhz(channel, band) == mhz
        assert (band_of(mhz), mhz_to_channel(mhz)) == (band, channel)
    assert channel_to_mhz(15, "2.4") is None
    assert mhz_to_channel(2413) is None
    from src.core.field.security import SecurityLabel

    assert SecurityLabel.from_esp_auth(7, 4, wps=True).text == "[WPA2-PSK-CCMP][RSN-SAE-CCMP][WPS][ESS]"


def test_hub_delivers_to_remaining_subscribers_after_failure(caplog):
    hub = FieldHub()
    received = []

    def fail_once(item):
        unsubscribe()
        raise RuntimeError

    unsubscribe = hub.subscribe("frame", fail_once)
    hub.subscribe("frame", received.append)
    hub.publish("frame", FRAME)
    unsubscribe()
    hub.publish("frame", FRAME)
    assert received == [FRAME, FRAME]
    assert "fail_once failed on frame" in caplog.text
    assert hub.callback_errors == 0
    with pytest.raises(ValueError):
        hub.publish("observation", FRAME)
