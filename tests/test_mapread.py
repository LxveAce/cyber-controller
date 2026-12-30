from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from flask import Flask
from werkzeug.exceptions import Conflict, RequestEntityTooLarge

from src.core.drive import front as fronts
from src.core.drive.checks import homes
from src.core.drive.checks import map as map_check
from src.core.drive.front import Front
from src.core.drive.store import SessionStore
from src.core.field import survey_area, survey_rows
from src.core.field.streams import ALERTS, OBSERVATIONS, TRACK
from src.core.field.survey_keep import CheckResult, Difference
from src.core.field.surveydb import SurveyUnavailable
from src.core.geo.layers import KINDS
from src.ui.web import geo_api
from src.ui.web.workspace.handlers import wire_map, wire_trip
from tests import drive_folders
from tests.test_check_homes import WORLD, paired
from tests.test_folder_checks import importer, protection, stage
from tests.test_place_drive import DOC, observation, track
from tests.test_surveydb_write import alert, ap, fix, make

__all__ = ["importer", "protection"]

MAP_DIFFERENCE = CheckResult((Difference("map", "folder", None, None, None),))


def context(front):
    services = {"survey": front, "drive_store": front.folders}
    return SimpleNamespace(requires_auth=lambda view: view, service=services.get)


def geo(front):
    app = Flask(__name__)
    geo_api.register(app, context(front))
    return app.test_client()


def command(front, name, record):
    services = SimpleNamespace(field=context(front))
    access = SimpleNamespace(user="local", revision=1)
    call = SimpleNamespace(user=access.user, document_id="map", request={"record": record},
                           document=SimpleNamespace(revision=access.revision, objects=()))
    app = Flask(__name__)
    app.extensions["cc_places"] = SimpleNamespace(access=lambda doc: access)
    with app.app_context():
        module = wire_map if name == "map.coverage" else wire_trip
        return module.bind(services)[name](call)


def test_layers_list_a_database_only_drive(importer):
    saved = make(importer.survey, state="stopped")
    client = geo(Front(importer.store, importer.survey, ""))
    assert client.get("/api/geo/layers").json["sessions"] == [
        {"id": saved.id, "state": "stopped"}]


def saved(store, rows, fixes):
    drive = store.create("live", "Trip")
    store.append(drive.id, "observations", rows)
    store.append(drive.id, "track", fixes)
    store.save(replace(drive, state="stopped", stopped_at=drive.started_at,
                       row_policy="full", counts={"rows": len(rows)}))
    return drive.id


@pytest.mark.parametrize("home", ["folder", "database", "both", "mixed", "unavailable"])
def test_each_reader_uses_the_selected_home(tmp_path, importer, home):
    store = importer.store
    sid = saved(store, [observation(1)], [track(10)])
    store.write_snapshot(sid, "aircraft", [
        dict(icao="ABC123", lat=22, lon=33, pos_time=3, position_valid=True,
             closest=dict(lat=20, lon=31, time_utc=1), furthest=dict(lat=21, lon=32, time_utc=2))])
    ids = {sid}
    if home == "unavailable":
        ctx = SimpleNamespace(service={"drive_store": store}.get, app_version="1")
        with (patch.object(fronts.install, "drive_dir", return_value=tmp_path),
              patch.object(fronts, "open_survey", side_effect=SurveyUnavailable("damaged"))):
            front = fronts.build(ctx)
        assert front.database is None and front.unavailable
    elif home == "folder":
        front = Front(store, importer.survey, "")
    else:
        db = stage(importer, store.session_dir(sid)).store
        if home in {"database", "mixed"}:
            store = SessionStore(tmp_path / "other")
        else:
            store.append(sid, "observations", [observation(2)])
            store.append(sid, "track", [track(11)])
        if home == "mixed":
            with patch("time.time", return_value=100):
                ids.add(saved(store, [observation(1)], [track(10)]))
        front = Front(store, db, "")

    client = geo(front)
    sessions = client.get("/api/geo/layers").json["sessions"]
    assert sorted(s["id"] for s in sessions) == sorted(ids)
    assert sorted(command(front, "map.coverage", "")["records"]) == sorted(ids)
    assert client.get("/api/geo/points?kinds=wifi").json["total"] == len(ids)
    assert sorted(t["session"] for t in client.get("/api/geo/tracks").json["tracks"]) == sorted(ids)
    for key in ids:
        assert client.get(f"/api/geo/points?session={key}&kinds=wifi").json == {
            "total": 1, "merged": 0, "bounds": [0, -20, 0, -20],
            "points": [dict(kind="wifi", session=key, lat=0, lon=-20, time=10.125,
                            count=1, label="private-name")]}
        route, = client.get(f"/api/geo/tracks?session={key}").json["tracks"]
        assert route["points"] == [dict(time=10, lat=2, lon=0)]
        assert command(front, "map.coverage", key)["samples"] == 1
        assert command(front, "drive.positions", key)["placed"] == 1
        page, = DOC.session_pages(front, key, "observations")
        assert page.damaged == 0 and len(page.rows) == 1
    plane, = client.get(f"/api/geo/tracks?session={sid}&icao=abc123").json["tracks"]
    assert plane["snapshot_only"] and [p["lat"] for p in plane["points"]] == [20, 21, 22]


def test_map_reads_only_the_selected_cells_and_the_latest_alert(importer):
    db = importer.survey
    sid = make(db).id
    db.append(sid, OBSERVATIONS, [ap(i, lat=y, lon=x) for i, (y, x) in enumerate(
        [(1, 1), (1, 1), (1, 2), (2, 2), (2, 1), (3, 3)])])
    db.append(sid, ALERTS, [alert("one", label="old"), alert("one", label="latest")])
    client = geo(Front(importer.store, db, ""))
    marker, = client.get("/api/geo/points?kinds=alert").json["points"]
    assert marker["label"] == "latest"
    path = f"/api/geo/points?session={sid}&kinds=wifi&kinds=ble,bt&limit=4&bbox="
    with patch.object(survey_rows, "object_of", wraps=survey_rows.object_of) as decode:
        assert client.get(path + "5,5,6,6").json == dict(points=[], bounds=None, total=0, merged=0)
        decode.assert_not_called()
        result = client.get(path + "1,1,2,2").json
        assert decode.call_count == 4
    assert (result["total"], result["merged"], result["bounds"]) == (5, 1, [1, 1, 2, 2])
    assert [(p["label"], p["count"]) for p in result["points"]] == [
        ("net 0", 2), ("net 2", 1), ("net 3", 1), ("net 4", 1)]


def test_map_query_errors_and_route_endpoints(importer):
    db = importer.survey
    sid = make(db).id
    db.append(sid, TRACK, [fix(i) for i in range(3002)])
    client = geo(Front(importer.store, db, ""))
    route, = client.get("/api/geo/tracks").json["tracks"]
    assert route["total"] == 3002 and len(route["points"]) <= 2000
    assert [route["points"][i]["time"] for i in (0, -1)] == [0, 3001]
    for query in ("layers?limit=501", "points?bbox=1,2,3", "points?bbox=1,2,3,4,5",
                  "points?bbox=0,0,0,0", "points?kinds=bad", "tracks?icao=abcd"):
        assert client.get("/api/geo/" + query).status_code == 400
    for query in ("points", "tracks"):
        assert client.get(f"/api/geo/{query}?session=20000101-000000").status_code == 404


def test_refused_rows_disable_fixes_without_shifting_places(tmp_path, importer):
    path = drive_folders.refused_row(tmp_path)
    pair = paired(importer, path)
    for front in homes(pair):
        trip = wire_trip._reconstruct(front, pair.projected)
        assert (trip["damaged"], trip["damagedTrack"], trip["placed"]) == (1, 1, 0)
        coverage = wire_map._saved(front, pair.projected)
        assert (coverage.damaged, coverage.trail_points) == (2, 0)
        for stream in ("observations", "track"):
            pages = list(DOC.session_pages(front, path.name, stream, page_size=1))
            assert [p.damaged for p in pages] == [0, 1, 0, 0]
            assert [row.ordinal for p in pages for row in p.rows] == [1, 3, 4]


def test_damage_and_exclusions_keep_distinct_counts_and_positions(importer):
    store = importer.store
    sid = saved(store, [observation(1), {"bad": True}, observation(3, withheld=True),
                        observation(4, session_id="other"), observation(5, heard_at=12)],
                [track(10), dict(time_utc=12, quality="none"), track(13, receiver="second")])
    path = store.session_dir(sid)
    lines = path / "observations.jsonl"
    lines.write_bytes(b"{\n" + lines.read_bytes())
    store.save(replace(store.load(sid), counts={"rows": 8, "dropped": 3}, state="incomplete"))
    for front in homes(paired(importer, path)):
        trip = command(front, "drive.positions", sid)
        assert [(r["row"], r["reason"]) for r in trip["rows"]] == [
            (1, "placed"), (5, "no_position")]
        assert trip["rows"][1]["lat"] is trip["rows"][1]["lon"] is None
        assert trip["damagedTrack"] == 0
        coverage = command(front, "map.coverage", sid)
        assert coverage["samples"] == 1 and coverage["trailPoints"] == 3
        for report in (trip, coverage):
            assert report["recordingInterrupted"]
            counts = ("damaged", "withheld", "missing", "dropped")
            assert [report[k] for k in counts] == [2, 2, 2, 3]
        pages = list(DOC.session_pages(front, sid, "observations", page_size=1))
        assert [p.next_cursor for p in pages] == [1, 2, 3, 4, 5, 6]
        assert [p.damaged for p in pages] == [1, 0, 1, 0, 0, 0]
        assert pages[4].dropped_spans == (range(5, 6),)
        points = [p for page in pages for p in page.places]
        assert [p.source.ordinal for p in points] == [2, 4, 6]
        assert points[1].position.state == "withheld" and points[1].position.geometry is None
        assert points[2].time.breakReason == "dropped"


def test_coverage_rechecks_the_drive_even_if_the_manifest_is_unchanged(importer):
    db = importer.survey
    drive = make(db, state="stopped")
    front = Front(importer.store, db, "")
    read = db.page

    def changed(*args):
        page = read(*args)
        if args[1] == TRACK:
            db.append(drive.id, TRACK, [fix(11)])
        return page

    with patch.object(db, "page", changed), pytest.raises(Conflict):
        command(front, "map.coverage", drive.id)


def test_coverage_refuses_and_trip_stops_at_the_page_limit(importer):
    store = importer.store
    sid = saved(store, [observation(i) for i in range(1, 4098)], [track(10)])
    for front in homes(paired(importer, store.session_dir(sid))):
        with pytest.raises(RequestEntityTooLarge):
            command(front, "map.coverage", sid)
        trip = command(front, "drive.positions", sid)
        assert trip["truncated"] and len(trip["rows"]) == trip["rows"][-1]["row"] == 4096


def test_map_compares_the_recovered_folder_with_the_staged_copy(tmp_path, importer):
    pair = paired(importer, drive_folders.crash_after_journal(tmp_path))
    assert map_check.check(pair) == CheckResult(())


def changed_index(importer, count, ordinal, **changes):
    rows = [observation(i, lat=1 + i % 2, lon=1 + i % 3) for i in range(1, count + 1)]
    sid = saved(importer.store, rows, [track(10)])
    columns_of = survey_rows.columns_of

    def changed(source, row, number=None):
        columns = columns_of(source, row, number)
        if source is OBSERVATIONS and row["seq"] == ordinal:
            return columns._replace(**changes)
        return columns

    with patch.object(survey_rows, "columns_of", changed):
        return paired(importer, importer.store.session_dir(sid))


def test_map_refuses_a_changed_time_hidden_by_the_tight_grid(importer):
    pair = changed_index(importer, 12, 12, at=5.0)
    assert map_check.check(pair) == MAP_DIFFERENCE


def test_map_refuses_a_changed_layer_hidden_by_the_world_grid(importer):
    pair = changed_index(importer, 2500, 2400, layer="ble")
    folder, staged = homes(pair)
    session = pair.staged.session
    assert folder.area(WORLD, session=session) == staged.area(WORLD, session=session)
    for kind, totals in (("wifi", (2500, 2499)), ("ble", (0, 1))):
        assert tuple(home.area(WORLD, layers=frozenset({kind}), session=session).total
                     for home in (folder, staged)) == totals
    assert map_check.check(pair) == MAP_DIFFERENCE


@pytest.mark.parametrize("kind", KINDS)
def test_map_refuses_a_wrong_total_for_one_filter(importer, kind):
    sid = saved(importer.store, [observation(1)], [track(10)])
    pair = paired(importer, importer.store.session_dir(sid))
    area = survey_area.area

    def changed(db, box, **options):
        result = area(db, box, **options)
        if options.get("layers") == {kind}:
            return replace(result, total=result.total + 1)
        return result

    with patch.object(survey_area, "area", changed):
        assert map_check.check(pair) == MAP_DIFFERENCE


def test_map_refuses_a_revision_change_even_when_the_points_agree(tmp_path, importer):
    pair = paired(importer, drive_folders.clean_full(tmp_path))
    area = survey_area.area

    def changed(db, box, **options):
        result = area(db, box, **options)
        if box == WORLD:
            db.rename(pair.staged.session, "Renamed")
        return result

    with patch.object(survey_area, "area", changed):
        assert map_check.check(pair) == MAP_DIFFERENCE


def test_map_refuses_a_changed_cell_even_when_the_total_agrees(importer, monkeypatch):
    store = importer.store
    rows = [observation(i, lat=y, lon=x) for i, (y, x) in enumerate(
        [(1, 1), (1, 1), (1, 2), (2, 2), (2, 1), (2, 2)], 1)]
    sid = saved(store, rows, [track(10)])
    pair = paired(importer, store.session_dir(sid))
    area = survey_area.area
    assert map_check.check(pair) == CheckResult(())

    def changed(db, box, **options):
        assert db is pair.staged.store
        result = area(db, box, **options)
        if not options.get("layers") and result.merged and len(result.points) > 1:
            first, *rest = result.points
            return replace(result, points=(replace(first, count=first.count + 1), *rest))
        return result

    monkeypatch.setattr(survey_area, "area", changed)
    assert map_check.check(pair) == MAP_DIFFERENCE
