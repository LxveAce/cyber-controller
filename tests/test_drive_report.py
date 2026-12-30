from dataclasses import replace

import pytest

from src.core.drive import report
from src.core.drive.front import Front
from src.core.drive.store import SessionStore
from src.core.field import files
from src.core.field.drive import DrivePart
from src.core.field.observation import Observation
from src.core.field.source import FileKind, SourceRef


def sighting(device=1, seconds=0, **changes):
    obs = Observation(
        kind="wifi", address=f"02:00:00:00:00:{device:02X}", address_type="", name="Lab",
        name_hex=None, auth="[WPA2-PSK-CCMP][WPS]", auth_raw=None, channel=1,
        frequency_mhz=2412, band="2.4", rssi=-80, rssi_estimated=False, flags=None,
        mfgr_id=None, rcois="", heard_at=1200 + seconds, received_at=1200 + seconds,
        lat=40, lon=-75, alt_m=None, accuracy_m=None,
        source=SourceRef("import", "fixture", via="", hops=None, air=False), session_id=None, seq=None,
    )
    return replace(obs, **changes).to_json()


def saved(store, *rows, parts=()):
    session = store.create("import", "Test drive")
    store.append(session.id, "observations", list(rows))
    store.save(replace(session, state="stopped", parts=parts, counts={"rows": len(rows)}))
    return session.id


def test_first_classification_peak_signal_and_typed_counts(tmp_path):
    store = SessionStore(tmp_path)
    front = Front(store, None, "")
    id = saved(store, sighting(), sighting(seconds=3, lat=40.00004, rssi=-50, auth="[ESS]"),
               sighting(2, 10, lat=40.001, auth="[WPA2-EAP]", frequency_mhz=5955),
               sighting(1, 30, lat=40.003, kind="ble"), sighting(1, 30, kind="bt"))
    data = report.build_report(front, id)
    assert data["state"] == "ok"
    assert data["overview"] == dict(wifi=2, bluetooth=2, ble=1, bt=1, devices=4)
    assert data["wigle"]["networks"] == 2
    assert (data["score"], data["grade"]) == (80, "B")
    assert [row["count"] for row in data["signal"]["bins"]] == [1, 0, 0, 1, 0, 0]
    assert [row["band"] for row in data["signal"]["bands"]] == ["2.4", "6"]
    journey = data["journey"]
    assert journey["distance_km"] == pytest.approx(0.3336, abs=0.001)
    assert journey["moving_s"] == 30
    assert journey["top_kmh"] == pytest.approx(40, abs=0.1)
    assert journey["per_minute"] == 8
    assert journey["busiest_minute"] == dict(time_utc=1200, count=4)


def test_an_unknown_label_is_counted_apart_from_open(tmp_path):
    store = SessionStore(tmp_path)
    front = Front(store, None, "")
    labels = ("[ESS]", "", "garbage", "WPA2_PSK")
    sid = saved(store, *(sighting(i, auth=label) for i, label in enumerate(labels, 1)))
    data = report.build_report(front, sid)
    assert [(row["mode"], row["count"]) for row in data["security"]] == [
        ("Open", 1), ("WEP", 0), ("WPA", 0), ("WPA2", 1), ("WPA2/3", 0),
        ("WPA3", 0), ("OWE", 0), ("EAP", 0), ("WAPI", 0),
        ("Protected (method unknown)", 0), ("Unknown", 2),
    ]
    assert data["findings"][:2] == [
        "Open or legacy Wi-Fi · 1 network", "Unknown security label · 2 networks",
    ]
    assert (data["score"], data["grade"]) == (18, "F")


def test_part_uses_export_offsets_and_only_placed_rows(tmp_path):
    store = SessionStore(tmp_path)
    front = Front(store, None, "")
    parts = tuple(DrivePart(i, f"{i}.csv", FileKind.WIGLE, 1, 0, None, "complete", 1200)
                  for i in range(2))
    id = saved(store, sighting(lat=None, lon=None), sighting(), sighting(2, kind="ble"), parts=parts)
    assert report.build_report(front, id, 0)["score"] == 60
    data = report.build_report(front, id, 1)
    assert data["rows"] == 1 and data["grade"] is None
    assert data["journey"]["per_km"] is data["journey"]["per_minute"] is None
    assert report.build_report(front, id, 2)["state"] == "missing"


def test_empty_damaged_and_cancelled_reads(tmp_path):
    store = SessionStore(tmp_path)
    front = Front(store, None, "")
    id = saved(store)
    assert report.build_report(front, id)["state"] == "empty"
    store.append(id, "observations", [{}])
    assert report.build_report(front, id)["state"] == "damaged"
    store.append(id, "observations", [sighting()])
    assert report.build_report(front, id)["damaged_rows"] == 1
    files.append_bytes(store.session_dir(id) / "observations.jsonl", b'{"torn"')
    data = report.build_report(front, id)
    assert (data["state"], data["rows"], data["damaged_rows"]) == ("damaged", 1, 2)
    assert report.build_report(front, id, cancelled=lambda: True)["state"] == "cancelled"
    live = store.create("live", "Recording")
    assert report.build_report(front, live.id)["state"] == "active"
    assert report.build_report(front, id)["state"] == "busy"


def test_comparison_keeps_band_losses_and_uses_first_times(tmp_path):
    store = SessionStore(tmp_path)
    front = Front(store, None, "")
    a = saved(store, sighting(), sighting(2, 120), sighting(2, 240), sighting(3, 5, frequency_mhz=5955))
    b = saved(store, sighting(), sighting(4, 10), sighting(5, 15), sighting(3, 5, frequency_mhz=None))
    result = report.compare(front, a, b)
    low, _, high = result["bands"]
    assert (low["union"], low["shared"], low["shared_fraction"]) == (4, 1, 0.5)
    assert (low["a_per_minute"], low["b_per_minute"]) == (1, 3)
    assert result["regression"] and high["regression"]
    assert (high["a"], high["b"]) == (1, 0)


def test_page_cancellation_and_cache_after_a_complete_read(tmp_path, monkeypatch):
    store = SessionStore(tmp_path)
    front = Front(store, None, "")
    id = saved(store, *([sighting()] * 2000), sighting(2))
    cursors = []
    read = store.read

    def counted(session, stream, cursor, limit):
        cursors.append(cursor)
        return read(session, stream, cursor, limit)

    monkeypatch.setattr(store, "read", counted)
    assert report.build_report(front, id, cancelled=lambda: bool(cursors))["state"] == "cancelled"
    assert cursors == [0]
    assert report.build_report(front, id)["rows"] == 2001
    whole = list(cursors)
    assert whole[1] == 0
    assert report.build_report(front, id)["overview"]["devices"] == 2
    assert cursors == whole
