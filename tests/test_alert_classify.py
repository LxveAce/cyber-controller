from src.core.alerts.categories import load_categories
from src.core.alerts.classify import (
    GRADES, classify_ble, classify_frame, classify_operator, classify_wifi,
)
from src.core.field.mesh import MeshPacket
from src.core.field.observation import FrameEvent, Observation
from src.core.field.source import SourceRef


SOURCE = SourceRef("host_wifi", "test", via="", hops=None, air=False)


def observation(kind="wifi", address="00:25:DF:12:34:56", name="", **changes):
    values = dict(kind=kind, address=address, address_type="public", name=name,
                  name_hex=None, auth="", auth_raw=None, channel=None,
                  frequency_mhz=None, band="", rssi=None, rssi_estimated=False,
                  flags=None, mfgr_id=None, rcois="", heard_at=1.0,
                  received_at=1.0, lat=None, lon=None, alt_m=None,
                  accuracy_m=None, source=SOURCE, session_id=None, seq=None)
    values.update(changes)
    return Observation(**values)


def test_catalog_and_grades():
    rows = load_categories()
    assert len(rows) == 22
    assert {row["key"] for row in rows if row["default"]} == {
        "flock", "axon", "glasses", "mine", "karr"
    }
    assert GRADES == {"none": 0, "low": 1, "medium": 2, "high": 3}


def test_wifi_name_and_address_evidence():
    named = classify_wifi(observation(name="Flock Camera"))[0]
    assert (named.category, named.confidence) == ("flock", "medium")
    maker = classify_wifi(observation())[0]
    assert (maker.category, maker.confidence) == ("axon", "medium")
    assert "IEEE registration" in maker.evidence
    own = classify_wifi(observation(address="AA:BB:CC:12:34:56", name="Flock-123456"))[0]
    assert (own.category, own.confidence) == ("flock", "medium")
    assert classify_wifi(observation(address="02:25:DF:12:34:56", name="")) == []


def test_ble_company_and_random_address():
    hit = classify_ble(observation("ble", "AA:BB:CC:00:00:01", "Penguin-1234567890",
                                   mfgr_id=0x09C8))[0]
    assert (hit.category, hit.confidence) == ("flock", "medium")
    assert "unverified" in hit.evidence
    assert "no payload" in hit.evidence
    assert classify_ble(observation("ble", "02:25:DF:12:34:56", "",
                                    address_type="random")) == []


def test_ble_advertisement_signatures_and_refusals():
    axon = classify_ble(observation("ble", "AA:BB:CC:00:00:01", "",
                                    advertisement_hex="03FF4D03"))[0]
    assert (axon.category, axon.confidence) == ("axon", "high")
    assert "no payload" not in axon.evidence
    tag = classify_ble(observation("ble", "AA:BB:CC:00:00:01", "",
                                   advertisement_hex="03035AFD"))[0]
    assert (tag.category, tag.confidence) == ("samsung_tag", "high")
    assert classify_ble(observation("ble", "AA:BB:CC:00:00:01", "Axon",
                                    advertisement_hex="05FF4D03")) == []
    assert classify_ble(observation("ble", "AA:BB:CC:00:00:01", "",
                                    advertisement_hex="04035AFD00")) == []


def test_frames_and_operator():
    frame = FrameEvent("deauth", "AA:BB:CC:00:00:01", None, None, None,
                       None, 4, {}, 1.0, SOURCE)
    assert classify_frame(frame)[0].category == "deauth"
    assert "no payload" in classify_frame(frame)[0].evidence
    malformed = FrameEvent("deauth", "AA:BB:CC:00:00:01", None, None, None,
                           None, 1, {}, 1.0, SOURCE, frame_hex="0000")
    assert classify_frame(malformed) == []
    marker = b'{"pwnd_tot":true}'
    beacon = b"\x80\x00" + bytes(34) + bytes([221, len(marker)]) + marker
    pwn = FrameEvent("addr2", "AA:BB:CC:00:00:01", None, None, None,
                     None, 1, {}, 1.0, SOURCE, frame_hex=beacon.hex())
    assert (classify_frame(pwn)[0].category, classify_frame(pwn)[0].confidence) == ("hacker", "high")
    drone = FrameEvent("drone", "AA:BB:CC:00:00:01", None, None, None,
                       None, 1, {"remote_id_json": '{"mac":"aa:bb:cc:00:00:01","basic_id":"TEST"}'},
                       1.0, SOURCE)
    assert classify_frame(drone)[0].confidence == "high"
    packet = MeshPacket(1, 1.0, "lorawan", 868000000, 7, 125000,
                        -70.0, 5.0, 14, None, "uplink",
                        {"net_id": "000013", "operator": "The Things Network", "exact": True}, None)
    verdict = classify_operator(packet)[0]
    assert (verdict.category, verdict.confidence) == ("lorawan", "high")
    assert classify_operator(MeshPacket.from_json({**packet.to_json(), "network": "meshtastic"})) == []
