"""Compare the map index with direct passes over synthetic projected rows."""

import json
import math
from collections import Counter, defaultdict
from concurrent.futures import CancelledError
from dataclasses import dataclass, replace
from itertools import chain

import pytest

from src.core.geo.place_index import PlaceIndex
from src.core.geo.place_privacy import MapAccess, MapProjection
from src.core.geo.place_record import Place

ACCESS = MapAccess(user="user", session="session", document="review", revision=3,
                   audience="private", role="operator", local=True)
WORLD = (-90, -180, 90, 180)


def sample(i, lon=0, lat=0, stamp=0, kind="wifi", role="receiver", state="placed"):
    row = dict(id=f"{i:064x}", kind=kind, role=role, state=state)
    if state != "withheld":
        row["observedUtcMs"] = stamp
    if state == "placed":
        row["geometry"] = dict(type="Point", coordinates=[lon, lat])
    return row


@dataclass
class SyntheticProjection:
    rows: list

    def project(self, access, context):
        assert access == ACCESS and context == "revealed"
        return dict(context=context, count=len(self.rows), rows=self.rows)


def build(rows):
    index = PlaceIndex(ACCESS, current=lambda: ACCESS)
    index.append(ACCESS, SyntheticProjection(rows))
    return index


def pages(index, rev, total, **kwargs):
    result = []
    for offset in range(0, total, 200):
        page = index.page(ACCESS, rev, offset=offset, **kwargs)
        assert page["total"] == total and page["revision"] == rev
        assert len(page["rows"]) == min(200, total - offset)
        result.extend(row["id"] for row in page["rows"])
    return result


def mixed(i):
    session, n = divmod(i, 50_000)
    stamp = n if n < 35_000 else n - 20_000
    kind, role = (("wifi", "receiver"), ("mesh", "reported_subject"),
                  ("ble", "receiver"))[i % 3]
    state = {0: "withheld", 1: "no_fix"}.get(i % 23, "placed")
    lon = (i * 137 % 36000) / 100 - 180
    lat = (i * 71 % 16000) / 100 - 80
    if n % 5 == 0:
        lon, lat = 179.5, 12
    if n % 23 == 2:
        lat = 89
    return sample(session * 100_000 + n, lon, lat, stamp, kind, role, state)


def test_full_pass_over_two_sessions_with_reversed_clocks_and_coincident_points():
    rows = [mixed(i) for i in reversed(range(100_000))]
    index = build(rows)
    summary = index.select(ACCESS)
    rev = summary["revision"]
    placed = {r["id"]: r for r in rows if r["state"] == "placed"
              and abs(r["geometry"]["coordinates"][1]) <= 85.05112878}
    assert summary["total"] == 100_000
    assert summary["points"] == len(placed)
    assert summary["withheld"] == sum(r["state"] == "withheld" for r in rows)
    assert summary["unplaced"] == sum(r["state"] == "no_fix" for r in rows)
    assert summary["clipped"] == sum(r["state"] == "placed" for r in rows) - len(placed)
    assert pages(index, rev, len(rows)) == sorted(r["id"] for r in rows)
    ids = []
    for chunk in index.chunks(ACCESS, rev):
        assert chunk["revision"] == rev and chunk["offset"] == len(ids)
        assert 0 < len(chunk["points"]) <= 200
        for point in chunk["points"]:
            row = placed[point["id"]]
            assert [point["lon"], point["lat"]] == row["geometry"]["coordinates"]
            assert point["kind"] == row["kind"] and point["role"] == row["role"]
            ids.append(point["id"])
    assert ids == sorted(placed)

    view = index.view(ACCESS, rev, WORLD, zoom=16)
    assert view["overflow"] and view["count"] == len(placed)
    assert 1 < len(view["cells"]) <= 2000
    expected = defaultdict(list)
    size = 1 << view["level"]
    for row in placed.values():
        lon, lat = row["geometry"]["coordinates"]
        x = int((lon + 180) / 360 * size)
        y = int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * size)
        expected[x, y].append(row)
    assert len(view["cells"]) == len(expected)
    for cell in view["cells"]:
        group = expected[cell["x"], cell["y"]]
        assert cell["count"] == len(group)
        counts = Counter((r["kind"], r["role"]) for r in group)
        assert {(g["kind"], g["role"]): g["count"] for g in cell["groups"]} == counts
        times = [r["observedUtcMs"] for r in group]
        assert cell["time"] == [min(times), max(times)]
        lons, lats = zip(*(r["geometry"]["coordinates"] for r in group))
        assert cell["bounds"] == [min(lats), min(lons), max(lats), max(lons)]
        assert pages(index, rev, len(group), cell=cell["id"]) == sorted(r["id"] for r in group)

    filtered = index.select(ACCESS, kinds={"wifi", "mesh"}, start=12_345, end=21_000)
    subset = sorted(k for k, r in placed.items() if r["kind"] != "ble"
                    and 12_345 <= r["observedUtcMs"] <= 21_000)
    rev = filtered["revision"]
    assert [p["id"] for c in index.chunks(ACCESS, rev) for p in c["points"]] == subset
    leaves = []
    for start in range(0, len(subset), 200):
        leaves.extend(index.resolve(ACCESS, rev, subset[start:start + 200])["rows"])
    assert [r["id"] for r in leaves] == subset
    box = (-20, 170, 20, -170)
    expected_ids = []
    for key in subset:
        lon, lat = placed[key]["geometry"]["coordinates"]
        if abs(lon) >= 170 and abs(lat) <= 20:
            expected_ids.append(key)
    canvas = index.view(ACCESS, rev, box, zoom=12, canvas=True)
    assert canvas["count"] == len(expected_ids)
    assert len(canvas["cells"]) <= 2000
    assert sorted(chain.from_iterable(pages(index, rev, c["count"], cell=c["id"])
                                      for c in canvas["cells"])) == expected_ids


def test_full_point_budget_and_refusal_without_partial_append():
    index = build([sample(i) for i in range(100_000)])
    rev = index.select(ACCESS)["revision"]
    with pytest.raises(ValueError):
        index.append(ACCESS, SyntheticProjection([sample(100_000)]), cursor=100_000)
    assert sum(len(c["points"]) for c in index.chunks(ACCESS, rev)) == 100_000
    with pytest.raises(ValueError):
        next(index.chunks(ACCESS, rev))
    view = index.view(ACCESS, rev, WORLD, zoom=19)
    cell, = view["cells"]
    assert cell["count"] == 100_000
    assert pages(index, rev, 100_000, cell=cell["id"]) == [f"{i:064x}" for i in range(100_000)]


def test_wrap_edges_canvas_and_stale_cell_handles():
    rows = [sample(i, x) for i, x in enumerate([-180, 180, -179, 179, 0])]
    index = build(rows)
    rev = index.select(ACCESS)["revision"]
    assert not index.view(ACCESS, rev, WORLD, zoom=3)["cells"]
    first = index.view(ACCESS, rev, (-1, 179, 1, -179), zoom=5, canvas=True)
    assert first["count"] == 4 and sum(c["count"] for c in first["cells"]) == 4
    for west, east in ((179, 180), (-180, -179)):
        assert index.view(ACCESS, rev, (-1, west, 1, east), zoom=4)["count"] == 3
    with pytest.raises(ValueError):
        index.page(ACCESS, rev, cell=first["cells"][0]["id"])
    assert index.view(ACCESS, rev, WORLD, zoom=0)["count"] == 5


def test_only_revealed_projection_fields_and_current_access_reach_readers():
    row = Place(scope_key=b"document", event="private-event",
                source=dict(ordinal=1, family="survey", revision="v1", stream="private-stream"),
                position=dict(role="receiver", state="placed",
                              geometry=dict(type="Point", coordinates=[1, 2])),
                links=dict(session="private-session"), time=dict(basis="gps", observedUtcMs=5),
                handling=dict(scope="local"), seen=dict(kind="wifi"))
    projection = MapProjection(ACCESS, [row])
    current = [ACCESS]
    index = PlaceIndex(ACCESS, current=lambda: current[0])
    other = replace(ACCESS, document="other")
    foreign = MapProjection(other, [row])
    foreign.reveal(other, confirmed=True)
    with pytest.raises(PermissionError):
        index.append(ACCESS, foreign)
    with pytest.raises(PermissionError):
        index.append(ACCESS, projection)
    projection.reveal(ACCESS, confirmed=True)
    data = projection.project(ACCESS, "revealed")
    index.append(ACCESS, projection)
    rev = index.select(ACCESS)["revision"]
    chunk, = index.chunks(ACCESS, rev)
    point, = chunk["points"]
    assert point == dict(id=data["rows"][0]["id"], kind="wifi", role="receiver",
                         lon=1, lat=2, observedUtcMs=5)
    wire = json.dumps([chunk, index.page(ACCESS, rev), index.resolve(ACCESS, rev, [point["id"]])])
    assert "private" not in wire and row.id not in wire
    for field in ("session", "user", "audience", "document", "role", "local", "revision"):
        with pytest.raises(PermissionError):
            index.page(replace(ACCESS, **{field: "changed"}), rev)
    current[0] = None
    with pytest.raises(PermissionError):
        index.resolve(ACCESS, rev, [point["id"]])
    index.close()
    current[0] = ACCESS
    with pytest.raises(PermissionError):
        index.select(ACCESS)


def test_omissions_time_boundaries_and_member_limits():
    rows = [sample(0, stamp=None), sample(1, stamp=42), sample(2, state="no_fix"),
            sample(3, lat=-86), sample(4, state="withheld"), sample(5, role="aggregate")]
    index = build(rows)
    rev = index.select(ACCESS)["revision"]
    page = index.page(ACCESS, rev)
    assert [r["state"] for r in page["rows"]] == [
        "placed", "placed", "no_fix", "clipped", "withheld", "aggregate"]
    assert "lon" not in page["rows"][3] and "observedUtcMs" not in page["rows"][4]
    for key in [r["id"] for r in rows[2:]] + ["missing"]:
        with pytest.raises(ValueError):
            index.resolve(ACCESS, rev, [rows[0]["id"], key])
    for bad in (0, 201, True):
        with pytest.raises(ValueError):
            index.page(ACCESS, rev, limit=bad)
    with pytest.raises(ValueError):
        index.resolve(ACCESS, rev, [rows[0]["id"]] * 201)
    assert index.select(ACCESS, start=42, end=42)["total"] == 1
    assert index.select(ACCESS, roles={"reported_subject"})["total"] == 0
    with pytest.raises(PermissionError):
        index.page(ACCESS, rev)


def test_append_counts_lost_spans_and_invalidates_in_flight_reads():
    index = build([sample(i) for i in range(401)])
    rev = index.select(ACCESS)["revision"]
    chunks = index.chunks(ACCESS, rev)
    next(chunks)
    with pytest.raises(ValueError):
        index.append(ACCESS, SyntheticProjection([sample(1)]), cursor=401)
    with pytest.raises(ValueError):
        index.append(ACCESS, SyntheticProjection([sample(402)]), cursor=400)
    index.append(ACCESS, SyntheticProjection([sample(402)]), cursor=405, next_cursor=410,
                 dropped=3)
    with pytest.raises(PermissionError):
        next(chunks)
    summary = index.select(ACCESS)
    assert summary["cursor"] == 410 and summary["dropped"] == 7 and summary["total"] == 402
    with pytest.raises(PermissionError):
        index.view(ACCESS, rev, WORLD, zoom=0)


def test_cancellation_during_append_query_view_and_delivery():
    index = build([sample(i) for i in range(3000)])
    rev = index.select(ACCESS)["revision"]
    extra = SyntheticProjection([sample(i) for i in range(3000, 6000)])
    for operation in (
        lambda stop: index.append(ACCESS, extra, cursor=3000, cancelled=stop),
        lambda stop: index.select(ACCESS, cancelled=stop),
        lambda stop: index.view(ACCESS, rev, WORLD, zoom=7, cancelled=stop),
    ):
        checks = iter([False, False, True])
        with pytest.raises(CancelledError):
            operation(lambda: next(checks))
        assert index.page(ACCESS, rev)["total"] == 3000
    stopped = False
    chunks = index.chunks(ACCESS, rev, cancelled=lambda: stopped)
    next(chunks)
    stopped = True
    with pytest.raises(CancelledError):
        next(chunks)


def test_newer_request_supersedes_a_slow_query_and_a_slow_pan():
    index = build([sample(i) for i in range(4)])
    initial = index.select(ACCESS)["revision"]
    newer = {}

    def change_filter():
        if not newer:
            newer.update(index.select(ACCESS, kinds={"wifi"}))
        return False

    with pytest.raises(CancelledError):
        index.select(ACCESS, kinds={"ble"}, cancelled=change_filter)
    rev = newer["revision"]
    assert rev != initial and index.page(ACCESS, rev)["total"] == 4
    latest = {}

    def pan():
        if not latest:
            latest.update(index.view(ACCESS, rev, WORLD, zoom=5, canvas=True))
        return False

    with pytest.raises(CancelledError):
        index.view(ACCESS, rev, WORLD, zoom=3, cancelled=pan)
    assert index.page(ACCESS, rev, cell=latest["cells"][0]["id"])["total"] == 4


def test_fresh_authorization_required_before_each_chunk_and_after_computation():
    access = [ACCESS]
    index = PlaceIndex(ACCESS, current=lambda: access[0])
    source = [sample(i) for i in range(401)]
    index.append(ACCESS, SyntheticProjection(source))
    source[0]["geometry"]["coordinates"] = [8, 9]
    rev = index.select(ACCESS)["revision"]
    chunks = index.chunks(ACCESS, rev)
    assert next(chunks)["points"][0]["lon"] == 0
    access[0] = replace(ACCESS, revision=4)
    with pytest.raises(PermissionError):
        next(chunks)
    access[0] = ACCESS
    with pytest.raises(PermissionError):
        index.page(ACCESS, rev)

    index = PlaceIndex(ACCESS, current=lambda: access[0])
    index.append(ACCESS, SyntheticProjection(source))
    rev = index.select(ACCESS)["revision"]

    def revoke():
        access[0] = None
        return False

    with pytest.raises(PermissionError):
        index.view(ACCESS, rev, WORLD, zoom=5, cancelled=revoke)


def test_exact_symbol_threshold_and_projection_limits():
    edge = 85.05112878
    rows = [sample(i, lat=edge if i % 2 else -edge) for i in range(2000)]
    index = build(rows)
    rev = index.select(ACCESS)["revision"]
    view = index.view(ACCESS, rev, WORLD, zoom=19)
    assert view["count"] == 2000 and not view["overflow"] and not view["cells"]
    index.append(ACCESS, SyntheticProjection([sample(2000)]), cursor=2000)
    rev = index.select(ACCESS)["revision"]
    view = index.view(ACCESS, rev, WORLD, zoom=19)
    assert view["count"] == 2001 and view["overflow"]
    assert sorted(c["count"] for c in view["cells"]) == [1, 1000, 1000]
    for box in [(0, 1, 1, 1), (0, 180, 1, -180), (1, -1, 0, 1), (0, -181, 1, 1)]:
        with pytest.raises(ValueError):
            index.view(ACCESS, rev, box, zoom=5)
