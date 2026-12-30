import gzip
import json
from dataclasses import replace
from unittest.mock import patch

import pytest
from werkzeug.exceptions import Conflict

from src.core.drive import exports, report
from src.core.drive.checks import exports as export_check
from src.core.drive.checks import homes, untouched
from src.core.drive.checks import report as report_check
from src.core.drive.front import Front, Home
from src.core.drive.store import SessionStore
from src.core.field.files import BoundedTable
from src.core.field.streams import AIRCRAFT, MESH_NODES
from src.core.field.survey_keep import Difference
from src.ui.web.workspace.handlers import wire_comparison
from tests import drive_folders as drives
from tests.test_check_homes import STAGED, paired
from tests.test_drive_report import saved, sighting
from tests.test_drive_snapshot_rows import LimitedDate
from tests.test_folder_checks import importer, protect, protection
from tests.test_folder_import import wigle

__all__ = ["importer", "protection"]

FORMATS = ("wigle", "summary", "csv", "kml", "gpx", "geojson", "json")


def test_database_only_report_and_damaged_downloads(tmp_path, importer):
    path = drives.refused_row(tmp_path)
    key = path.name
    pair = paired(importer, path)
    folder = Front(importer.store, None, "")
    database = Front(SessionStore(tmp_path / "empty"), pair.staged.store, "")
    assert database.home(key) is Home.DATABASE
    assert not database.folders.list()
    with protect(path):
        result = report.build_report(database, key)
        assert result == report.build_report(folder, key)
        assert (result["state"], result["rows"], result["damaged_rows"]) == ("damaged", 3, 1)
        for fmt in FORMATS:
            answer = exports.export(folder, key, fmt)
            assert answer == exports.export(database, key, fmt)
            assert answer[3] == (2 if fmt in ("json", "geojson", "kml") else 1)
        for front in (folder, database):
            with pytest.raises(ValueError, match="^unknown WiGLE part$"):
                exports.export(front, key, "wigle", 1)
            assert report.build_report(front, key, 1) == {
                "state": "missing", "message": "WiGLE part not found."}


@pytest.mark.parametrize("when, bad", [(32535215999, False), (32535216000, True)])
def test_adjacent_parts_keep_their_rows(tmp_path, importer, when, bad):
    path = wigle(tmp_path)
    key = path.name
    store = importer.store
    session = store.load(key)
    store.save(replace(session, parts=(replace(session.parts[0], rows=2), session.parts[1])))
    rows = [sighting(1, heard_at=when), dict(sighting(2), address="bad"),
            sighting(3, lat=None, lon=None), sighting(4), sighting(5)]
    data = b"".join(json.dumps(r).encode() + b"\n" for r in rows)
    (path / "observations.jsonl").write_bytes(data)
    pair = paired(importer, path)
    with protect(path):
        for front in homes(pair):
            _, first, _, count = exports.export(front, key, "wigle", 1)
            _, second, _, clean = exports.export(front, key, "wigle", 2)
            assert count == (1 if bad else None) and clean is None
            assert (b"02:00:00:00:00:01" in first) is not bad
            assert b"02:00:00:00:00:04" in first and b"02:00:00:00:00:05" not in first
            assert b"02:00:00:00:00:05" in second and b"02:00:00:00:00:04" not in second
            assert exports.export(front, key, "wigle")[3] == 1 + bad
            assert exports.export(front, key, "summary")[3] == 1 + bad
            assert exports.export(front, key, "csv")[3] == 1
            assert exports.export(front, key, "gpx")[3] == 0
        assert export_check.check(pair).differences == ()


def test_empty_and_all_bad_streams(tmp_path):
    front = Front(SessionStore(tmp_path), None, "")
    key = saved(front.folders)
    for fmt in FORMATS:
        assert exports.export(front, key, fmt)[3] == 0
    for stream in ("track", "observations"):
        front.folders.append(key, stream, [{}])
    for fmt in FORMATS:
        assert exports.export(front, key, fmt) is None
    assert report.build_report(front, key)["damaged_rows"] == 1


@pytest.mark.parametrize("table, fmt", [(AIRCRAFT, "aircraft"), (MESH_NODES, "mesh")])
def test_snapshot_members_and_unread_counts(tmp_path, importer, table, fmt):
    path = drives.clean_full(tmp_path)
    file = path / (table.name + ".jsonl")
    file.write_bytes(file.read_bytes() + b"bad\n{}\n")
    pair = paired(importer, path)
    with protect(path):
        for front in homes(pair):
            files, damaged = exports.snapshot_files(front, path.name, fmt)
            assert damaged == 2
            assert set(files) == {f"quartermaster_{path.name}.{fmt}.{ext}"
                                  for ext in ("csv", "json.gz")}
            assert all(isinstance(content, bytes) and content for content in files.values())
        assert export_check.check(pair).differences == ()


def test_imported_aircraft_download_keeps_rows_past_the_recorder_limit(tmp_path):
    front = Front(SessionStore(tmp_path), None, "")
    key = saved(front.folders)
    plane = dict(callsign="", category="", first_seen=10, last_seen=10, messages=1,
                 position_valid=False, source="import")
    rows = [dict(plane, icao=f"{i:06X}") for i in range(20_001)]
    front.folders.write_snapshot(key, AIRCRAFT.name, rows)

    files, damaged = exports.snapshot_files(front, key, "aircraft")
    stem = f"quartermaster_{key}.aircraft"
    assert damaged == 0
    assert len(files[stem + ".csv"].splitlines()) - 1 == len(rows)
    snapshot = json.loads(gzip.decompress(files[stem + ".json.gz"]))
    assert len(snapshot["aircraft"]) == len(rows)


@pytest.mark.parametrize("table, fmt, module", [
    (AIRCRAFT, "aircraft", "aircraft"), (MESH_NODES, "mesh", "lora"),
])
def test_snapshot_counts_a_date_the_system_cannot_write(tmp_path, monkeypatch, table, fmt, module):
    path = drives.clean_full(tmp_path)
    front = Front(SessionStore(tmp_path), None, "")
    monkeypatch.setattr(f"src.core.{module}.files.datetime", LimitedDate)
    good = json.loads((path / f"{table.name}.jsonl").read_bytes())
    bad = dict(good, last_seen=170000000000)
    with patch("time.time", return_value=1700000500):
        expected, _ = exports.snapshot_files(front, path.name, fmt)
        front.folders.write_snapshot(path.name, table.name, [bad, good])
        assert exports.snapshot_files(front, path.name, fmt) == (expected, 1)


def test_empty_snapshot_and_all_bad_snapshot_are_distinct(tmp_path):
    store = SessionStore(tmp_path)
    key = saved(store)
    front = Front(store, None, "")
    with pytest.raises(FileNotFoundError):
        exports.snapshot_files(front, key, "aircraft")
    store.write_snapshot(key, "aircraft", [{}])
    assert exports.snapshot_files(front, key, "aircraft") is None


@pytest.mark.parametrize("make", STAGED)
def test_projected_reports_and_downloads_match_without_writes(tmp_path, importer, make):
    path = make(tmp_path)
    with protect(path):
        pair = paired(importer, path)
        assert export_check.check(pair).differences == ()
        assert report_check.check(pair).differences == ()
        assert untouched.inventory(path, pair.staged.files) == ()


def test_each_changed_download_is_named_without_its_contents(tmp_path, importer, monkeypatch):
    path = wigle(tmp_path)
    pair = paired(importer, path)
    download = exports.export

    def changed(front, key, fmt, part=None):
        answer = download(front, key, fmt, part)
        if front.database is None:
            return answer
        name, data, mime, count = answer
        if part == 1:
            raise ValueError("private")
        if part == 2:
            return name, data, mime, 2
        if fmt == "summary":
            return "private", data, mime, count
        if fmt == "csv":
            return name, data, "private", count
        return name, data + b"private", mime, count

    monkeypatch.setattr(exports, "export", changed)
    with protect(path):
        found = export_check.check(pair).differences
        assert set(found) == {Difference("exports", name, None, None, None)
                              for name in (*FORMATS, "part-1", "part-2")}
        assert not report_check.check(pair).differences


def test_only_the_staged_report_changes(tmp_path, importer, monkeypatch):
    path = wigle(tmp_path)
    pair = paired(importer, path)
    scan = report._scan

    def changed(front, session, target, part, cancelled):
        result = scan(front, session, target, part, cancelled)
        if front.database is not None and part != 2:
            result["name"] = "private"
        return result

    monkeypatch.setattr(report, "_scan", changed)
    with protect(path):
        assert report_check.check(pair).differences == (
            Difference("report", "session.json", None, None, None),
            Difference("report", "part-1", None, None, None))
        assert not export_check.check(pair).differences


def test_cancellation_during_read_does_not_cache_a_partial_scan(tmp_path, monkeypatch):
    front = Front(SessionStore(tmp_path), None, "")
    key = saved(front.folders, *([sighting()] * 4100))
    added = 0
    add = report._Report.add

    def count(target, obs):
        nonlocal added
        added += 1
        add(target, obs)

    monkeypatch.setattr(report._Report, "add", count)
    assert report.build_report(front, key, cancelled=lambda: added > 10)["state"] == "cancelled"
    assert 10 < added < 4100
    assert report.build_report(front, key)["rows"] == 4100


def test_cache_is_specific_to_the_store_and_revision(tmp_path, importer):
    path = drives.clean_full(tmp_path)
    key = path.name
    folder = Front(importer.store, None, "")
    with patch.object(report, "_scan", wraps=report._scan) as scan:
        original = report.build_report(folder, key)
        original["overview"].clear()
        assert report.build_report(folder, key)["overview"]
        assert scan.call_count == 1
        copy = Front(importer.store, paired(importer, path).staged.store, "")
        assert report.build_report(copy, key)["name"] == original["name"]
        copy.database.rename(key, "renamed")
        assert report.build_report(copy, key)["name"] == "renamed"
        assert scan.call_count == 3
        other = Front(SessionStore(tmp_path / "other"), None, "")
        assert drives.clean_full(other.folders.root).name == key
        other.folders.save(replace(other.session(key), name="other"))
        with patch.object(Front, "revision", return_value=folder.revision(key)):
            assert report.build_report(other, key)["name"] == "other"
            assert report.build_report(folder, key)["name"] == original["name"]
        assert scan.call_count == 4


@pytest.mark.parametrize("stamps", [(1, 2), ((None, None), (None, None))])
def test_changed_or_missing_stamp_is_not_cached(tmp_path, stamps):
    front = Front(SessionStore(tmp_path), None, "")
    key = saved(front.folders, sighting())
    with (patch.object(Front, "revision", side_effect=stamps),
          patch.object(report._cache, "put") as put):
        assert report.build_report(front, key)["rows"] == 1
        put.assert_not_called()


@pytest.fixture
def comparison(tmp_path):
    front = Front(SessionStore(tmp_path), None, "")
    key = saved(front.folders, sighting())
    cache = BoundedTable(4, retire_first=lambda entry: (entry["at"],))
    return front, {"session": key, "part": -1}, cache


def test_comparison_does_not_cache_counts_under_a_stale_stamp(comparison):
    front, request, cache = comparison
    key = request["session"]
    stamp = report._stamp(front, key, None)
    front.folders.append(key, "observations", [sighting(2)])
    source = wire_comparison._evidence(front, front.session(key), None, stamp, cache, lambda: False)
    assert source["rows"] == 2
    assert cache.rows() == []


def test_comparison_rejects_a_drive_that_changes_during_the_report(comparison, monkeypatch):
    front, request, cache = comparison
    build = report.build_report

    def change_drive(*args, **kwargs):
        result = build(*args, **kwargs)
        front.folders.append(request["session"], "observations", [sighting(2)])
        return result

    monkeypatch.setattr(report, "build_report", change_drive)
    with pytest.raises(Conflict, match="A saved drive changed during the read"):
        wire_comparison._read(front, request, cache, lambda: False)


def test_comparison_waits_for_recording_to_stop(comparison):
    front, request, cache = comparison
    front.folders.create("live", "Recording")
    assert wire_comparison._read(front, request, cache, lambda: False) == {
        "state": "busy", "message": "Wait for recording to stop before reading saved drives."}
    assert cache.rows() == []


def test_comparison_returns_independent_copies_of_cached_counts(comparison):
    front, request, cache = comparison
    for cached in (False, True, True):
        result = wire_comparison._read(front, request, cache, lambda: False)
        source = result["sources"]["A"]
        assert source["cached"] is cached
        assert source["kinds"] == {"wifi": 1}
        source["kinds"].clear()


def test_report_and_comparison_check_only_accepted_rows_for_withholding(tmp_path):
    front = Front(SessionStore(tmp_path), None, "")
    key = saved(front.folders, dict(sighting(), withheld=True),
                sighting(2, session_id="20000101-000000"), {"withheld": True})
    assert report.build_report(front, key) == {
        "state": "withheld", "withheld": 2,
        "message": "Withheld or unrelated rows prevent a reliable report."}
    result = wire_comparison._read(front, {"session": key, "part": -1}, {}, lambda: False)
    assert result["state"] == "withheld" and result["withheld"] == 2
    assert "sources" not in result and "result" not in result


def test_comparison_checks_the_class_and_message_of_refusals(tmp_path, importer, monkeypatch):
    path = drives.clean_full(tmp_path)
    pair = paired(importer, path)
    download = exports.export

    def changed(front, key, fmt, part=None):
        if front.database is not None:
            if part == 1:
                raise OSError("unknown WiGLE part")
            if part == 2:
                raise ValueError("private")
        return download(front, key, fmt, part)

    monkeypatch.setattr(exports, "export", changed)
    with protect(path):
        assert export_check.check(pair).differences == (
            Difference("exports", "part-1", None, None, None),
            Difference("exports", "part-2", None, None, None))


def test_each_changed_member_is_named_by_table(tmp_path, importer, monkeypatch):
    path = drives.clean_full(tmp_path)
    pair = paired(importer, path)
    snapshots = exports.snapshot_files

    def changed(front, key, fmt, **kwargs):
        files, damaged = snapshots(front, key, fmt, **kwargs)
        if front.database is not None:
            name = next(name for name in files if name.endswith(".gz"))
            if fmt == "aircraft":
                files[name] += b"private"
            else:
                files["private"] = files.pop(name)
        return files, damaged

    monkeypatch.setattr(exports, "snapshot_files", changed)
    with protect(path):
        assert export_check.check(pair).differences == (
            Difference("exports", "aircraft.jsonl", None, None, None),
            Difference("exports", "mesh_nodes.jsonl", None, None, None))


@pytest.mark.parametrize("check, name", [(export_check, "exports"), (report_check, "report")])
def test_changed_revision_during_check_refuses_the_copy(tmp_path, importer, monkeypatch, check, name):
    path = drives.clean_full(tmp_path)
    pair = paired(importer, path)
    revision = pair.staged.store.revision
    calls = 0

    def changing(key):
        nonlocal calls
        calls += 1
        return revision(key) + (calls > 2)

    monkeypatch.setattr(pair.staged.store, "revision", changing)
    with protect(path):
        assert check.check(pair).differences == (Difference(name, "folder", None, None, None),)


@pytest.mark.parametrize("fmt", ["aircraft", "mesh"])
def test_comparison_members_are_the_download_written_at_that_instant(tmp_path, fmt):
    path = drives.clean_full(tmp_path)
    front = Front(SessionStore(tmp_path), None, "")
    at = 1700000500.5
    with patch("time.time", return_value=at):
        expected = exports.snapshot_files(front, path.name, fmt)
    with patch("time.time", return_value=at + 500):
        assert exports.snapshot_files(front, path.name, fmt, at=at) == expected


def test_last_removed_part_number_is_not_reissued_in_json(tmp_path, importer):
    path = drives.clean_full(tmp_path)
    key = path.name
    store = importer.store
    store.save(replace(store.load(key), next_part=9))
    for front in homes(paired(importer, path)):
        payload = exports.export(front, key, "json")[1]
        assert json.loads(payload)["session"]["next_part"] == 9


def test_unreadable_wigle_folder_and_all_bad_dates(tmp_path):
    path = wigle(tmp_path)
    front = Front(SessionStore(tmp_path), None, "")
    key = path.name
    data = [sighting(1, heard_at=32535216000), sighting(2)]
    (path / "observations.jsonl").write_text("".join(json.dumps(r) + "\n" for r in data))
    assert exports.export(front, key, "wigle", 1) is None
    assert exports.export(front, key, "wigle", 2)[3] is None
    with patch.object(Front, "kept", side_effect=OSError):
        assert report.build_report(front, key, 1) == {
            "state": "unreadable", "message": "Cannot read the saved session."}
