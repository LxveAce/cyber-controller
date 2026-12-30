import json
from contextlib import closing
from dataclasses import replace
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from flask import Flask

from src.core import install
from src.core.drive import front as fronts
from src.core.drive.folder_import import FolderImporter
from src.core.drive.front import Front, Home
from src.core.drive.recorder import recover
from src.core.drive.store import SessionStore
from src.core.field import streams
from src.core.field.codec import Page
from src.core.field.observation import Observation
from src.core.field.streams import ALERTS, EVIDENCE, OBSERVATIONS, TRACK
from src.core.field.survey_area import Area, Bounds, Point
from src.core.field.surveydb import SurveyUnavailable, open_survey
from src.core.geo import layers
from src.security import win_acl
from src.ui.web.field_wiring import FieldContext, register_field_routes
from tests import drive_folders as drives
from tests.test_folder_checks import passes
from tests.test_folder_import import wigle

UNKNOWN = "20200101-000000"
WORLD = Bounds(*layers.WORLD)
# What a folder keeps as rows of its own, in files the store reads.
SOURCES = tuple(entry for entry in streams.declared()
                if entry is not EVIDENCE and getattr(entry, "of", None) is None)
STOPPED = (drives.clean_representative, drives.clean_full, drives.part_removed,
           drives.damaged_middle, drives.missing_part_file, drives.missing_track,
           drives.imported_wigle, drives.refused_row)
CRASHED = (drives.crash_after_part_file, drives.crash_after_snapshots, drives.crash_after_journal,
           drives.crash_after_appends, drives.crash_after_manifest, drives.torn_partial,
           drives.torn_whole, drives.board_totals, drives.journal_not_json, drives.journal_conflict)
REFUSED = (drives.damaged_middle, drives.imported_wigle, drives.crash_after_part_file,
           drives.crash_after_snapshots, drives.journal_not_json)
UNFINISHED = {2: (ValueError, "Incomplete drive part.", [2])}
# The parts a folder refuses and the database gives: why, and which of the drive's rows are theirs.
ONLY_IN_THE_DATABASE = {
    drives.missing_part_file: {1: (FileNotFoundError, "No such file", [0, 1])},
    wigle: {1: (ValueError, "Incomplete drive part.", [1]),
            2: (ValueError, "Incomplete drive part.", [3])},
    drives.crash_after_journal: UNFINISHED, drives.crash_after_appends: UNFINISHED,
    drives.crash_after_manifest: UNFINISHED, drives.torn_partial: UNFINISHED,
    drives.torn_whole: UNFINISHED, drives.board_totals: UNFINISHED,
}


@pytest.fixture(autouse=True)
def protection(monkeypatch):
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)


@pytest.fixture
def store(tmp_path):
    return SessionStore(tmp_path, app_version="1")


@pytest.fixture
def both(tmp_path, store, monkeypatch):
    passes(monkeypatch)
    with closing(open_survey(tmp_path, app_version="1")) as survey:
        yield Front(store, survey, "")


def move(front, id):
    importer = FolderImporter(front.database, front.folders)
    try:
        return importer.import_folder(id)
    finally:
        importer.close()


def told(ask):
    try:
        return ask()
    except (OSError, ValueError) as error:
        return type(error), str(error)


def as_area(found):
    points = tuple(Point(p["lat"], p["lon"], p["time"], p["kind"], p["session"], p["count"],
                         p["label"], True) for p in found["points"])
    return Area(points, found["total"], found["merged"],
                Bounds(*found["bounds"]) if found["bounds"] else None)


def whole(store, id, name):
    rows, cursor = [], 0
    while (page := store.read(id, name, cursor, 4096)).rows:
        rows += page.rows
        cursor = page.next_cursor
    return rows


def answers(front, id):
    """Every question about one drive, in an order both homes can be asked it."""
    session = front.session(id)
    parts = [part.index for part in session.parts]
    middle = {entry: len(list(front.rows(id, entry))) // 2 for entry in SOURCES}
    return dict(
        # The database writes the next part's number down, where a folder may leave it to be found.
        session=replace(session, next_part=session.next_index()),
        pages=[front.page(id, entry, after, limit) for entry in SOURCES
               for after in (0, middle[entry], 1000) for limit in (1, 2000, 4096)],
        rows=[list(front.rows(id, entry)) for entry in SOURCES],
        parts={part: told(lambda: list(front.rows(id, OBSERVATIONS, part=part)))
               for part in parts},
        no_part=[told(lambda: list(front.rows(id, entry, part=part)))
                 for entry in SOURCES[1:] for part in (1, 99, 0, "1")]
        + [told(lambda: list(front.rows(id, OBSERVATIONS, part=part))) for part in (99, 0, "1")],
        area=[front.area(WORLD, layers=kinds, session=id, limit=limit)
              for kinds in (None, frozenset({"wifi"}), frozenset({"alert", "mesh"}))
              for limit in (2000, 2)],
    )


@pytest.mark.parametrize("opened", [False, True])
@pytest.mark.parametrize("make", [*STOPPED, *CRASHED])
def test_a_folder_answers_as_the_store_does(tmp_path, store, make, opened):
    id = make(tmp_path).name
    survey = open_survey(tmp_path, app_version="1") if opened else None
    front = Front(store, survey, "")
    try:
        assert front.home(id) is Home.FOLDER
        assert front.session(id) == store.load(id)
        assert front.sessions() == store.list() != []
        assert front.catalogue() == store.catalogue()
        for entry in SOURCES:
            for after in (0, 1, 1000):
                for limit in (2000, 4096):
                    assert front.page(id, entry, after, limit) == store.read(
                        id, entry.name, after, limit)
            assert list(front.rows(id, entry)) == whole(store, id, entry.name)
        for part in store.load(id).parts:
            if part.index:
                assert told(lambda: list(front.rows(id, OBSERVATIONS, part=part.index))) == told(
                    lambda: store.part_rows(id, part))
        for limit in (2000, 2):
            for session in (None, id):
                for kinds in (None, frozenset({"wifi"})):
                    assert front.area(WORLD, layers=kinds, session=session, limit=limit) == as_area(
                        layers.points(store, layers.WORLD, kinds, session, limit))
    finally:
        front.close()


@pytest.mark.parametrize("make", [*STOPPED, *CRASHED, wigle])
def test_a_moved_drive_answers_as_its_folder_did(tmp_path, store, both, make):
    id = make(tmp_path).name
    # The app recovers a crashed drive as it starts, before anyone can ask for it.
    store.recover_interrupted(recover)
    folder, listed = answers(both, id), both.sessions()
    assert both.home(id) is Home.FOLDER

    result = move(both, id)

    if make in REFUSED:
        assert both.home(id) is Home.FOLDER
        assert answers(both, id) == folder
        assert both.sessions() == listed
        return
    assert result == both.database.session(id)
    assert both.home(id) is Home.DATABASE
    moved = answers(both, id)
    differing = ONLY_IN_THE_DATABASE.get(make, {})
    rows = folder["rows"][SOURCES.index(OBSERVATIONS)]
    for part, answer in folder["parts"].items():
        if part in differing:
            kind, why, places = differing[part]
            assert answer[0] is kind and why in answer[1]
            assert moved["parts"][part] == [rows[place] for place in places]
        else:
            assert moved["parts"][part] == answer != []
    del folder["parts"], moved["parts"]
    assert moved == folder
    assert [drive.id for drive in both.sessions()] == [id]
    assert both.catalogue() == (both.sessions(), {})
    assert both.area(WORLD) == as_area(layers.points(store, layers.WORLD, None, None))


def test_a_refused_row_is_counted_and_the_good_ones_stay(tmp_path, both):
    id = drives.refused_row(tmp_path).name
    for home in Home:
        assert both.home(id) is home
        for stream, good in ((OBSERVATIONS, 3), (TRACK, 3)):
            rows = list(both.rows(id, stream))
            found = both.records(id, stream)
            kept = list(found)
            assert len(rows) == good + 1
            assert all(isinstance(one, stream.record) for one in kept)
            assert (len(kept), found.damaged) == (good, 1), home
        first, second = (both.records(id, OBSERVATIONS, part=part) for part in (1, 2))
        assert [[one.seq for one in part] for part in (first, second)] == [[1], [3, 4]]
        assert (first.damaged, second.damaged) == (1, 0)
        with pytest.raises(ValueError, match="evidence has no record"):
            both.records(id, EVIDENCE)
        if home is Home.FOLDER:
            move(both, id)


@pytest.mark.parametrize("make", [drives.damaged_middle, drives.torn_partial])
def test_a_line_that_is_no_row_is_counted_with_the_refused(tmp_path, store, both, make):
    id = make(tmp_path).name
    store.recover_interrupted(recover)
    lost = both.page(id, OBSERVATIONS).dropped
    rows = len(list(both.rows(id, OBSERVATIONS)))
    assert lost == 1
    found = both.records(id, OBSERVATIONS)
    assert (len(list(found)), found.damaged) == (rows, lost)
    move(both, id)
    assert both.home(id) is (Home.FOLDER if make in REFUSED else Home.DATABASE)
    found = both.records(id, OBSERVATIONS)
    assert (len(list(found)), found.damaged) == (rows, lost)


@pytest.mark.parametrize("opened", [False, True])
@pytest.mark.parametrize("ask", [
    lambda front, id: front.home(id),
    lambda front, id: front.session(id),
    lambda front, id: front.revision(id),
    lambda front, id: front.page(id, TRACK),
    lambda front, id: front.rows(id, TRACK),
    lambda front, id: front.rows(id, OBSERVATIONS, part=1),
    lambda front, id: front.records(id, TRACK),
    lambda front, id: front.area(WORLD, session=id),
], ids="home session revision page rows part records area".split())
def test_an_unknown_drive_is_refused_alike(store, both, ask, opened):
    front = both if opened else Front(store, None, "")
    with pytest.raises(FileNotFoundError, match="^unknown session$"):
        ask(front, UNKNOWN)
    # What is no id at all stays the bad request it is today.
    for id in ("../x", "", ["a"]):
        with pytest.raises(ValueError):
            ask(front, id)


@pytest.mark.parametrize("home", Home)
def test_a_revision_changes_with_the_drive_and_not_with_a_reading(tmp_path, store, both, home):
    path = drives.clean_full(tmp_path)
    id = path.name
    row = store.read(id, "observations", 0, 1).rows[0]
    if home is Home.DATABASE:
        folder = both.revision(id)
        move(both, id)
        assert both.revision(id) != folder
    before = both.revision(id)
    list(both.records(id, OBSERVATIONS))
    assert both.revision(id) == before

    if home is Home.DATABASE:
        both.database.append(id, OBSERVATIONS, [Observation.from_json(row)])
    else:
        store.append(id, "observations", [row])
    longer = both.revision(id)
    if home is Home.DATABASE:
        both.database.rename(id, "renamed")
    else:
        store.save(replace(store.load(id), name="renamed"))
    assert both.home(id) is home
    assert len({before, longer, both.revision(id)}) == 3


def test_a_folder_without_sightings_has_a_revision(store):
    drive = store.create("live", "new")
    front = Front(store, None, "")
    first = front.revision(drive.id)
    assert front.revision(drive.id) == first
    store.append(drive.id, "observations", [{}])
    assert front.revision(drive.id) != first


def test_a_map_of_every_drive_gives_each_home_half(tmp_path, store, both):
    moved, kept = (drives.clean_full(tmp_path).name for _ in range(2))
    before = both.area(WORLD, limit=10)
    move(both, moved)
    with (patch.object(layers, "points", wraps=layers.points) as folders,
          patch.object(fronts.survey_area, "area", wraps=fronts.survey_area.area) as database):
        found = both.area(WORLD, limit=10)
        assert folders.call_args.args[-1] == 5
        assert database.call_args.kwargs["limit"] == 5
        assert both.area(WORLD, session=moved, limit=10).total == before.total // 2
        assert database.call_args.kwargs["limit"] == 10
        both.area(WORLD, session=kept, limit=10)
        assert folders.call_args.args[-1] == 10
    assert (found.total, found.bounds) == (before.total, before.bounds)
    assert found.merged == found.total - len(found.points)
    assert {point.session for point in found.points} == {moved, kept}
    assert all(point.settled for point in found.points)
    assert sum(point.count for point in found.points) == found.total


@pytest.mark.parametrize("lat, lon, covered", [
    (10.0, 20.0, Bounds(10.0, -73.0, 40.0, 20.0)),
    (50.0, -100.0, Bounds(40.0, -100.0, 50.0, -73.0))])
def test_a_map_joins_what_the_two_homes_cover(tmp_path, store, both, lat, lon, covered):
    moved = drives.clean_full(tmp_path).name
    move(both, moved)
    id = drives.clean_full(tmp_path).name
    file = store.folder(id) / "observations.jsonl"
    rows = [json.loads(line) for line in file.read_bytes().splitlines()]
    file.write_text("".join(json.dumps(dict(row, lat=lat, lon=lon)) + "\n" for row in rows))
    assert both.area(WORLD, layers=frozenset({"wifi"})).bounds == covered
    assert both.area(Bounds(0, 0, 1, 1)) == Area((), 0, 0, None)


@pytest.mark.parametrize("others", [0, 1])
def test_a_drive_that_moves_during_a_map_question_is_counted_once(tmp_path, both, others):
    held, moving = (drives.clean_full(tmp_path).name for _ in range(2))
    for _ in range(others):
        drives.clean_full(tmp_path)
    move(both, held)
    before = both.area(WORLD)
    ask = fronts.survey_area.area

    def moves_first(*args, **kwargs):
        if both.home(moving) is Home.FOLDER:
            move(both, moving)
        return ask(*args, **kwargs)

    with patch.object(fronts.survey_area, "area", moves_first):
        found = both.area(WORLD)
    assert both.home(moving) is Home.DATABASE
    assert (found.total, found.bounds) == (before.total, before.bounds)
    assert sorted(map(repr, found.points)) == sorted(map(repr, before.points))


@pytest.mark.parametrize("limit", [1, 2, 3, 5])
def test_a_map_of_both_homes_keeps_to_its_limit(tmp_path, both, limit):
    moved, _ = (drives.clean_full(tmp_path).name for _ in range(2))
    before = both.area(WORLD, limit=limit)
    move(both, moved)
    found = both.area(WORLD, limit=limit)
    assert 1 <= len(found.points) <= limit
    assert (found.total, found.bounds) == (before.total, before.bounds)
    assert sum(point.count for point in found.points) == found.total
    assert found.merged == found.total - len(found.points)


@pytest.mark.parametrize("moment", ["after the folders", "before the database"])
def test_a_drive_that_moves_during_the_question_is_listed_once(tmp_path, both, moment):
    id = drives.clean_full(tmp_path).name
    first = moment == "after the folders"
    home = both.folders if first else both.database
    question = "list" if first else "sessions"
    listing = getattr(home, question)

    def moving():
        found = listing() if first else None
        if both.home(id) is Home.FOLDER:
            move(both, id)
        return found if first else listing()

    with patch.object(home, question, moving):
        assert [drive.id for drive in both.sessions()] == [id]
    assert both.home(id) is Home.DATABASE


def test_an_unreadable_folder_is_named_until_its_drive_has_moved(tmp_path, both):
    moved, broken = (drives.clean_full(tmp_path) for _ in range(2))
    move(both, moved.name)
    for path in (moved, broken):
        (path / "session.json").write_bytes(b"{")
    listed, unreadable = both.catalogue()
    assert [drive.id for drive in listed] == [moved.name]
    assert unreadable == {broken.name: "damaged"}


def test_sessions_of_both_homes_come_newest_first(tmp_path, store, both):
    made = [drives.clean_full(tmp_path).name for _ in range(4)]
    for later, id in enumerate(made):
        drive = store.load(id)
        store.save(replace(drive, started_at=drive.started_at + later))
    for id in made[::2]:
        move(both, id)
    assert [drive.id for drive in both.sessions()] == made[::-1]


def test_rows_of_a_drive_that_is_still_recording(store, tmp_path):
    drive = store.create("live", "now")
    store.append(drive.id, "track", [dict(n=n) for n in range(5200)])
    front = Front(store, None, "")
    assert front.page(drive.id, TRACK, 5000, 100) == Page(
        [dict(n=n) for n in range(5000, 5100)], 5100, 0)
    assert len(list(front.rows(drive.id, TRACK))) == 5200


def context(store):
    return SimpleNamespace(app_version="1", service={"drive_store": store}.get)


@pytest.mark.parametrize("fault", [SurveyUnavailable("damaged"), OSError("private path")])
def test_folders_still_read_where_the_database_does_not_open(tmp_path, store, monkeypatch, fault):
    monkeypatch.setattr(install, "drive_dir", lambda: tmp_path)
    monkeypatch.setattr(fronts, "open_survey", Mock(side_effect=fault))
    made = [make(tmp_path).name for make in STOPPED]
    front = fronts.build(context(store))
    assert front.database is None
    assert front.unavailable.endswith(".") and "private" not in front.unavailable
    for id in made:
        assert front.home(id) is Home.FOLDER
        assert front.session(id) == store.load(id)
        assert list(front.rows(id, ALERTS)) == whole(store, id, "alerts")
    assert front.sessions() == store.list()
    front.close()


def test_the_front_does_not_start_without_the_folders():
    with pytest.raises(RuntimeError):
        fronts.build(context(None))


def test_the_database_waits_until_it_is_asked_for(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "drive_dir", lambda: tmp_path)
    real = {"src.core.drive.store", "src.core.drive.front"}
    monkeypatch.setattr("src.ui.web.field_wiring.import_module", lambda name: (
        import_module(name) if name in real else SimpleNamespace(build=lambda ctx: Mock())))
    ctx = FieldContext(
        requires_auth=lambda view: view, requires_csrf=lambda view: view,
        requires_csrf_header=lambda view: view, audit=Mock(), limited=Mock(), starting=Mock(),
        local_only=True, behind_proxy=False, load_settings=dict, patch_settings=Mock(),
        device_manager=None, event_bus=None, ingestor=None, gps_tracker=None, health=Mock(),
        vault=Mock(), work_dispatch=Mock(), app_version="test", hub=None,
    )
    register_field_routes(Flask(__name__), ctx)
    store = ctx.service("drive_store")
    assert ctx.loaded_service("survey") is None
    assert not list(tmp_path.rglob("survey*"))

    front = ctx.service("survey")
    assert front.folders is store and front.unavailable == ""
    assert (tmp_path / "survey" / "survey.db").is_file()
    ctx.stop_all()
    assert front.sessions() == []
    ctx.close_all()
    with pytest.raises(OSError):
        front.sessions()
