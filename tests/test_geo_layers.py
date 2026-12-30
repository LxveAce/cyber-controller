from types import SimpleNamespace

import pytest
from flask import Flask

from src.core.drive.front import Front
from src.core.drive.store import SessionStore
from src.core.geo import layers
from src.core.map_tiles import lonlat_to_tile_frac
from src.ui.web import geo_api


def test_dense_view_counts_every_point_including_edges(tmp_path):
    store = SessionStore(tmp_path)
    sid = store.create("live", "Survey").id
    for start in range(0, 50000, 5000):
        store.append(sid, "observations", [
            dict(kind="wifi", lat=(i // 250) / 2 - 50, lon=i % 250 - 125, heard_at=i)
            for i in range(start, start + 5000)
        ])
    view = layers.points(store, layers.WORLD, ["wifi"], sid, 9000)
    assert 1 < len(view["points"]) <= 2000
    assert sum(p["count"] for p in view["points"]) == view["total"] == 50000
    assert view["merged"] == 50000 - len(view["points"])
    assert lonlat_to_tile_frac(66.51326044311186, -90, 2) == pytest.approx((1, 1))


def test_layers_keep_only_placed_rows_and_do_not_join_sessions(tmp_path):
    store = SessionStore(tmp_path)
    a = store.create("live", "One").id
    b = store.create("live", "Two").id
    store.append(a, "observations", [
        dict(kind="ble", lat=0, lon=0, name="<img>", heard_at=10),
        dict(kind="wifi", lat=None, lon=None), dict(kind="bt", lat=False, lon=1),
    ])
    store.write_snapshot(a, "mesh_nodes", [dict(name="Peer", reported=dict(lat=1, lon=1, time=3))])
    store.append(b, "alerts", [dict(receiver=dict(lat=2, lon=2), label="Alert")])
    for sid in (a, b):
        store.append(sid, "track", [dict(time_utc=i, lat=i, lon=i) for i in (0, 1)])
    view = layers.points(store, (0, 0, 1, 1), [], None)
    assert [p["label"] for p in view["points"]] == ["<img>", "Peer"]
    assert layers.points(store, layers.WORLD, ["alert"], a)["total"] == 0
    assert layers.points(store, layers.WORLD, ["alert"], None)["total"] == 1
    routes = layers.tracks(Front(store, None, ""), None)["tracks"]
    assert {r["session"] for r in routes} == {a, b}
    assert all([p["time"] for p in r["points"]] == [0, 1] for r in routes)


def test_an_alert_is_one_marker_at_its_last_revision(tmp_path):
    store = SessionStore(tmp_path)
    sid = store.create("live", "Alerts").id

    def alert(time, label, **fields):
        return dict(time_utc=time, label=label, receiver=dict(lat=time, lon=-time), **fields)

    store.append(sid, "alerts", [
        alert(1, "First", id="a"), alert(2, "Unnumbered"), alert(3, "Moved", id="a"),
        alert(4, "Second", id="b"), alert(5, "Also unnumbered"), alert(6, "Last", id="a"),
        alert(7, "Empty", id=""), alert(8, "Empty again", id=""),
        alert(9, "Number", id=1), alert(10, "Number again", id=1),
    ])
    view = layers.points(store, layers.WORLD, ["alert"], sid)
    assert view["total"] == 8
    first, *others = view["points"]
    assert (first["lat"], first["lon"], first["time"], first["label"]) == (6, -6, 6, "Last")
    assert [point["label"] for point in others] == [
        "Unnumbered", "Second", "Also unnumbered", "Empty", "Empty again", "Number", "Number again",
    ]


def test_alert_revisions_across_pages_leave_one_marker_at_the_last_position(tmp_path):
    store = SessionStore(tmp_path)
    sid = store.create("live", "Alerts").id
    store.append(sid, "alerts", [
        dict(id="a", receiver=dict(lat=1, lon=2), time_utc=i, label="First page")
        for i in range(layers._BATCH)
    ])
    store.append(sid, "alerts", [
        dict(id="a", receiver=dict(lat=3, lon=4), time_utc=layers._BATCH, label="Moved"),
    ])
    view = layers.points(store, layers.WORLD, ["alert"], sid)
    assert view["total"] == 1
    point, = view["points"]
    assert (point["lat"], point["lon"], point["time"], point["label"]) == (3, 4, layers._BATCH, "Moved")


def test_alert_is_excluded_when_its_last_revision_moves_out_of_bounds(tmp_path):
    store = SessionStore(tmp_path)
    sid = store.create("live", "Alerts").id
    store.append(sid, "alerts", [
        dict(id="a", receiver=dict(lat=1, lon=2), label="Old position"),
        dict(id="b", receiver=dict(lat=3, lon=4), label="Still inside"),
        dict(id="a", receiver=dict(lat=11, lon=2), label="Moved outside"),
    ])
    view = layers.points(store, (0, 0, 10, 10), ["alert"], sid)
    assert [point["label"] for point in view["points"]] == ["Still inside"]


def test_non_dict_alert_rows_keep_separate_unplaced_markers():
    page = SimpleNamespace(rows=[None, {"label": "Middle"}, []], next_cursor=3)
    store = SimpleNamespace(read=lambda *args: page)
    assert list(layers._markers(store, "one", {"alert"})) == [
        ("alert", None, None, None),
        ("alert", None, None, "Middle"),
        ("alert", None, None, None),
    ]


def test_aircraft_query_returns_only_recorded_samples(tmp_path):
    store = SessionStore(tmp_path)
    sid = store.create("live", "Air").id
    store.write_snapshot(sid, "aircraft", [
        dict(icao="ABC123", lat=20, lon=40, position_valid=True, pos_time=2,
             closest=dict(lat=19, lon=40, time_utc=1)),
        dict(icao="ABC456", lat=1, lon=2, position_valid=False),
    ])
    assert layers.points(store, layers.WORLD, ["aircraft"], sid)["total"] == 1
    route, = layers.tracks(Front(store, None, ""), sid, "abc123")["tracks"]
    assert route["snapshot_only"]
    assert [p["lat"] for p in route["points"]] == [19, 20]


def test_map_state_reports_cache_directory_without_creating_it(tmp_path, monkeypatch):
    cache = tmp_path / "tiles"
    monkeypatch.setenv("CC_MAP_TILE_DIR", str(cache))
    app = Flask(__name__)
    geo_api.register(app, SimpleNamespace(requires_auth=lambda f: f))
    client = app.test_client()
    state = client.get("/api/geo/state").json
    assert state == {"kinds": list(layers.KINDS), "tile_cache_present": False}
    cache.mkdir()
    assert client.get("/api/geo/state").json["tile_cache_present"] is True


def test_routes_use_shared_store_and_reject_bad_queries(tmp_path):
    app = Flask(__name__)
    store = SessionStore(tmp_path)
    sid = store.create("live", "Trip").id
    ctx = SimpleNamespace(requires_auth=lambda f: f, service={"survey": Front(store, None, "")}.get)
    geo_api.register(app, ctx)
    client = app.test_client()
    assert client.get("/api/geo/layers").json["sessions"][0]["id"] == sid
    assert client.get(f"/api/geo/points?session={sid}&bbox=-1,-1,1,1").json["total"] == 0
    for query in ("points?bbox=nan,0,1,2", "points?bbox=0,2,1,1", "points?kinds=unknown",
                  "points?limit=0", "tracks?session=../", "tracks?icao=XYZ"):
        assert client.get("/api/geo/" + query).status_code == 400
    ctx.service = lambda name: None
    assert client.get("/api/geo/tracks").status_code == 503
