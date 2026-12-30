"""Offline projections of synthetic drive records and kept trail bytes."""

import json
from dataclasses import replace

import pytest

from src.core import map_trails
from src.core.drive import summary_csv
from src.core.drive.front import Front
from src.core.drive.store import SessionStore
from src.core.field.observation import Observation
from src.core.geo.place_drive import DriveProjection
from src.core.geo.place_record import Handling, Place
from src.core.geo.position import PositionService

DOC = DriveProjection(scope_key=b"synthetic-doc", revision="v3", receiver="r1")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Recorded evidence must never consult a position service")

    for method in ("current", "nearest", "start", "status"):
        monkeypatch.setattr(PositionService, method, forbidden)


@pytest.fixture
def drive(tmp_path):
    store = SessionStore(tmp_path)
    session = store.create("live", "private-session")
    return store, session.id, Front(store, None, "")


def observation(seq, board="private-board", **changes):
    return dict(
        kind="wifi", address="02:00:00:00:00:01", name="private-name", auth="", rcois="",
        address_type="", band="2.4", channel=6, frequency_mhz=2437, rssi=-64,
        rssi_estimated=False, heard_at=10.125, received_at=10.375, seq=seq,
        lat=0, lon=-20, alt_m=12, accuracy_m=4,
        source=dict(family="board", id=board, via="private-relay", air=False),
    ) | changes


def track(time, **changes):
    return dict(time_utc=time, lat=2, lon=0, speed_mps=5, accuracy_m=3) | changes


def places(pages):
    return [p for page in pages for p in page.places]


@pytest.mark.parametrize("size", [1, 2, 3, 4, 4096])
def test_partial_stream_keeps_physical_slots_and_breaks_across_pages(drive, size):
    store, sid, front = drive
    store.append(sid, "track", [track(1), track(2)])
    path = store.session_dir(sid) / "track.jsonl"
    with path.open("ab") as out:
        out.write(b"broken\n[]\n")
    store.append(sid, "track", [track(3), track(4, lat=91), track(5), track(6)])
    with path.open("ab") as out:
        out.write(b'\xff\n{"time_utc":7}')
    original = path.read_bytes()
    pages = list(DOC.session_pages(front, sid, "track", page_size=size))
    assert pages[0].cursor == 0 and pages[-1].next_cursor == 10
    assert sum(page.dropped for page in pages) == 5
    assert [i for page in pages for span in page.dropped_spans for i in span] == [3, 4, 6, 9, 10]
    points = places(pages)
    assert [p.source.ordinal for p in points] == [1, 2, 5, 7, 8]
    assert [p.time.breakReason for p in points] == [None, None, "dropped", "dropped", None]
    assert [p.time.gapBefore for p in points] == [False, False, True, True, False]
    assert len({p.time.segment for p in points}) == 3
    assert points == places(DOC.session_pages(front, sid, "track", page_size=1))
    assert path.read_bytes() == original


def test_no_decodable_line_is_still_a_counted_page(drive):
    store, sid, front = drive
    (store.session_dir(sid) / "track.jsonl").write_bytes(b"[]\nnull\n{")
    page, = DOC.session_pages(front, sid, "track")
    assert page.dropped_spans == (range(1, 4),)
    assert page.dropped == 3 and not page.places
    assert list(DOC.session_pages(front, sid, "observations")) == []


def test_mixed_boards_and_identical_labels_keep_individual_evidence(drive):
    store, sid, front = drive
    label = dict(kind="ble", address=None, label="private-label", band="", channel=None,
                 frequency_mhz=None, name="", rssi=None, lat=None, lon=None, alt_m=None,
                 accuracy_m=None)
    store.append(sid, "observations", [
        observation(11), observation(12, "second-board", rssi=-41),
        observation(13, **label), observation(14, **label),
        observation(15, session_id="different-session"), observation(16, lat=None),
        observation(19, source=dict(family="import", id="private-file", via="", air=False)),
    ])
    store.append(sid, "track", [track(10.125)])
    pages = list(DOC.session_pages(front, sid, "observations", page_size=2))
    assert [(r.ordinal, r.seq) for page in pages for r in page.rows] == [
        (1, 11), (2, 12), (3, 13), (4, 14), (7, 19)]
    assert sum(page.dropped for page in pages) == 2
    observations = places(pages)
    first, other, a, b, imported = observations
    assert len({p.id for p in observations}) == 5
    assert [p.position.state for p in observations] == ["placed"] * 2 + ["no_position"] * 2 + ["placed"]
    assert first.source.device != other.source.device
    assert first.source.via == other.source.via and first.source.via
    assert first.links.subject == other.links.subject and first.links.subject
    assert a.links.subject is b.links.subject is None
    assert a.position.geometry is None and a.seen["signal"] is None
    assert all(p.source.receiver == "r1" and p.position.role == "receiver" for p in observations)
    assert first.time.basis == "host"
    assert (first.time.observedUtcMs, first.time.receivedUtcMs) == (10125, 10375)
    assert first.position.geometry.coordinates == (-20, 0)
    assert first.position.method == "unknown" and first.position.fixUtcMs is None
    assert first.position.accuracyM == 4 and first.position.errorBasis == "unknown"
    assert first.seen["channel"] == 6 and first.seen["band"] == "2.4"
    assert first.seen["frequencyMHz"] == 2437 and other.seen["signal"] == -41
    assert imported.source.file and imported.time.basis == "imported_utc"
    assert imported.time.breakReason == "dropped"
    point, = places(DOC.session_pages(front, sid, "track"))
    assert point.id not in {p.id for p in observations}
    assert point.links.session == first.links.session
    for p in observations:
        wire = json.dumps(p.to_json())
        assert "private-" not in wire and sid not in wire and "02:00:" not in wire
        assert Place.from_json(json.loads(wire), scope_key=DOC.scope_key) == p


def test_track_uses_recorded_times_and_never_connects_across_breaks(drive):
    store, sid, front = drive
    store.append(sid, "track", [
        track(4.125), track(5), track(3), track(34), track(35, gap_before=True),
        track(36, receiver="private-second"), track(37, receiver="private-second"),
    ])
    points = places(DOC.session_pages(front, sid, "track", track_basis="gps", page_size=2))
    assert [p.time.breakReason for p in points] == [
        None, None, "reversal", "gap", "recorded", "receiver_change", None]
    assert len({p.time.clockRun for p in points}) == 2
    assert len({p.time.segment for p in points}) == 5
    assert points[0].time.observedUtcMs == points[0].position.fixUtcMs == 4125
    assert points[0].time.basis == "gps" and points[0].time.receivedUtcMs is None
    assert points[0].seen == {"kind": "track", "speedMps": 5}
    assert points[0].position.geometry.coordinates == (0, 2)
    assert points[-1].source.receiver != "private-second"


def test_append_preserves_identity_and_scope_separates_documents(drive):
    store, sid, front = drive
    store.append(sid, "observations", [observation(1)])
    first, = places(DOC.session_pages(front, sid, "observations"))
    store.append(sid, "observations", [observation(4)])
    prior, later = places(DOC.session_pages(front, sid, "observations"))
    assert first == prior and later.time.breakReason == "sequence"
    another = replace(DOC, scope_key=b"other-document")
    other = places(another.session_pages(front, sid, "observations"))[0]
    assert first.id != other.id and first.source.device != other.source.device
    assert first.links.session != other.links.session
    with pytest.raises(ValueError):
        list(DOC.session_pages(front, sid, "alerts"))


def test_withholding_survives_all_four_reads(drive):
    store, sid, front = drive
    restricted = replace(DOC, handling=Handling(scope="local", withheld=("geometry",)))
    sample = observation(1)
    store.append(sid, "observations", [sample])
    store.append(sid, "track", [track(1)])
    summary = summary_csv.summarize([Observation.from_json(sample)]).encode()
    trail = json.dumps(map_trails.to_geojson([(1, 2), (3, 4)])).encode()
    pages = [
        *restricted.session_pages(front, sid, "observations"),
        *restricted.session_pages(front, sid, "track"),
        *restricted.summary_pages(summary),
        restricted.legacy_trail(trail),
    ]
    assert len(places(pages)) == 5
    for p in places(pages):
        assert p.position.state == "withheld"
        assert p.position.geometry is p.position.altM is p.position.accuracyM is None
        assert p.handling.withheld == ("geometry",)


def test_summary_keeps_extrema_isolated_and_loss_at_its_original_ordinal():
    samples = [Observation.from_json(row) for row in [
        observation(1, heard_at=11, rssi=-80), observation(2, heard_at=13, rssi=-30, lon=2),
        observation(3, address="02:00:00:00:00:02", rssi=None),
    ]]
    header, pair, empty = summary_csv.summarize(samples).splitlines(keepends=True)
    data = (header + pair + "bad\n" + empty + pair + "unfinished").encode()
    pages = list(DOC.summary_pages(data, writer_utc=True, page_size=2))
    assert [page.dropped for page in pages] == [1, 0, 1]
    assert [r.ordinal for page in pages for r in page.rows] == [1, 3, 4]
    strong, weak, none, again, last = places(pages)
    assert len({p.id for p in places(pages)}) == 5
    assert all(p.position.role == "aggregate" and p.time.segment is None for p in places(pages))
    assert strong.position.method == "strongest" and weak.position.method == "weakest"
    assert strong.seen["signal"] == -30 and weak.seen["signal"] == -80
    assert strong.seen["count"] == weak.seen["count"] == 2
    assert strong.time.validFromUtcMs == weak.time.observedUtcMs == 11000
    assert weak.time.validToUtcMs == strong.time.observedUtcMs == 13000
    assert none.position.state == "no_position" and none.time.observedUtcMs is None
    assert again.position == strong.position and last.position == weak.position
    assert all(p.time.observedUtcMs is None for p in places(DOC.summary_pages(data)))


def test_legacy_lines_remain_separate_untimed_reference_shapes():
    doc = map_trails.to_geojson([(1, 2), (3, 4)])
    feature, = doc["features"]
    feature["properties"]["time"] = 1234
    doc["features"].extend([
        {"geometry": {"type": "LineString", "coordinates": [[1, 2], [0, 95], [3, 4]]}},
        map_trails.to_geojson([(5, 6), (7, 8)])["features"][0],
        {"geometry": {"type": "MultiLineString",
                      "coordinates": [[[0, 1], [1, 2]], [[3, 4], [4, 5]]]}},
    ])
    page = DOC.legacy_trail(b"\xef\xbb\xbf" + json.dumps(doc).encode())
    first, second, multi = page.places
    assert page.dropped_spans == (range(2, 3),)
    assert first.position.geometry.coordinates == ((2, 1), (4, 3))
    assert second.position.geometry.coordinates == ((6, 5), (8, 7))
    assert multi.position.geometry.coordinates == (((0, 1), (1, 2)), ((3, 4), (4, 5)))
    for p in page.places:
        assert p.position.role == p.seen["kind"] == "reference"
        assert p.time.basis == "unknown" and p.time.observedUtcMs is None
        assert p.time.segment is None and p.links.query


@pytest.mark.parametrize("data", [
    b" " * (map_trails.MOST_BYTES + 1), b"{}", b"not json",
    json.dumps(map_trails.to_geojson([(1, 2)] * (map_trails.MOST_POINTS + 1))).encode(),
], ids=["too-many-bytes", "empty", "malformed", "too-many-points"])
def test_legacy_trail_limits(data):
    with pytest.raises(ValueError):
        DOC.legacy_trail(data)
