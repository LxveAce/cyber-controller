"""A drive's evidence and its latest alerts, read and written in the home that holds the drive."""

import json
import os
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from queue import Queue
from threading import Event, Thread
from types import SimpleNamespace

import pytest

from src.core.alerts import evidence_log
from src.core.alerts.drive_watch import DriveWatch
from src.core.alerts.evidence_log import EvidenceLog
from src.core.drive import folder_import
from src.core.drive.checks import alerts as alert_check
from src.core.drive.checks import evidence as evidence_check
from src.core.drive.checks import homes
from src.core.drive.front import Front, Home
from src.core.drive.recorder import DriveRecorder, drive_evidence, latest_alerts
from src.core.drive.store import SessionStore
from src.core.field import streams
from src.core.field.alert import Alert
from src.core.field.drive import DriveSession
from src.core.field.hub import FieldHub
from src.core.field.lines import Line
from src.core.field.streams import ALERTS, EVIDENCE
from tests import drive_folders as drives
from tests.test_check_homes import paired
from tests.test_drive_front import both, move, protection, store
from tests.test_drive_recorder import sighting
from tests.test_folder_checks import importer, passes
from tests.test_folder_import import wigle
from tests.workspace.test_dispatch import INVOKE
from tests.workspace.test_wire_drive_live import opened
from tests.workspace.test_wire_evidence import event, read

__all__ = ["both", "importer", "protection", "store"]

SETTINGS = {"alerts": {"watch": ["test"]}}
FILE = "evidence.jsonl"
LATEST = streams._LATEST_ALERTS


def alert(session, number=0, **values):
    at = 1700000000.0 + number
    return replace(Alert.from_json(dict(
        id=f"event-{number}", time_utc=at, category="camera", label="Camera", confidence="medium",
        evidence=["seen"], transport="dragon", key="key", name="", vendor="", count=1,
        first_seen=at, last_seen=at, sources=[], priority=1, state="new", incident="",
        session_id=session)), **values)


def row(session, number=0, **values):
    return json.dumps(dict(alert(session, number).to_json(), **values)).encode() + b"\n"


class Watched:
    """A lock that tells when a thread finds it taken."""

    def __init__(self, lock, told):
        self._lock, self._told = lock, told

    def __enter__(self):
        if not self._lock.acquire(blocking=False):
            self._told.put("waits")
            self._lock.acquire()

    def __exit__(self, *_):
        self._lock.release()


def telling(told, step):
    """A thread that does this step and then tells that it is past every lock."""
    def run():
        try:
            step()
        finally:
            told.put("past")
    return Thread(target=run)


def ended(watch):
    watch.stop()
    # A stop gives up on a worker that is slow to save.
    watch._worker.join(60)
    assert not watch._worker.is_alive()


def heard(front, root, id, *times):
    """The app's own watch hears these sightings while nothing records."""
    hub = FieldHub()
    watch = DriveWatch(hub, lambda: SETTINGS, root / "alerts", front=front)
    assert watch.start(id)["ok"]
    for at in times:
        hub.publish("observation", sighting(at))
    ended(watch)
    assert not hub.callback_errors
    return watch


@contextmanager
def desk(root, front):
    with opened(root) as (client, headers, field, _):
        field._services.update(drive_store=front.folders, survey=front)
        yield client, headers
        # The app closes what it still holds when it ends, and the drive is asked again after.
        del field._services["survey"]


def shown(root, front, id):
    """The page's answer. No drive moves while its app is open, which protects no folder in tests."""
    with desk(root, front) as (client, headers):
        return read(client, headers, id)


def spoiled(session):
    """Each kind of line the page judges, with the last one cut off."""
    twice = row(session, 3).replace(b'{"id"', b'{"id":"other","id"', 1)
    assert twice.count(b'"id"') == 2
    return [row(session), b"\xff\n", row(session, 1, withheld=True), twice, b"\n", b"[]\n",
            row("different", 4), row(session, 5).replace(b"\n", b"\r\n"),
            row(session, 6), row(session, 7)[:40]]


def lines_of(front, id):
    return list(drive_evidence(front, id).lines())


def test_a_drive_keeps_its_evidence_where_the_drive_is(tmp_path, both):
    path = drives.clean_full(tmp_path)
    heard(both, tmp_path, path.name, 1700000200, 1700000260)
    before = shown(tmp_path, both, path.name)
    lines = lines_of(both, path.name)
    assert len(lines) == 2 and [line.ord for line in lines] == [1, 2]
    assert isinstance(move(both, path.name), DriveSession)
    assert both.home(path.name) is Home.DATABASE
    kept = (path / FILE).read_bytes()
    assert lines_of(both, path.name) == lines
    assert shown(tmp_path, both, path.name) == before

    watch = heard(both, tmp_path, path.name, 1700000320)
    assert (watch.status()["evidence_saved"], watch.status()["evidence_missed"]) == (1, 0)
    after = shown(tmp_path, both, path.name)
    assert (path / FILE).read_bytes() == kept
    assert not (tmp_path / "alerts").exists()
    reports = [[one for one in found["history"]["rows"] if one["kind"].startswith("Report")]
               for found in (before, after)]
    assert [len(found) for found in reports] == [2, 3]
    assert reports[1][0]["time"] == 1700000320 and reports[1][1:] == reports[0]
    assert after["gaps"] == before["gaps"]


def test_the_page_judges_each_line_alike_in_both_homes(tmp_path, both):
    path = drives.clean_full(tmp_path)
    (path / FILE).write_bytes(b"".join(spoiled(path.name)))
    before = shown(tmp_path, both, path.name)
    lines = lines_of(both, path.name)
    assert isinstance(move(both, path.name), DriveSession)
    assert lines_of(both, path.name) == lines
    assert shown(tmp_path, both, path.name) == before
    gaps = before["gaps"]
    # Not text, a key given twice, an empty line, a list and the line that was cut off.
    assert (gaps["damaged"], gaps["withheld"], gaps["truncated"]) == (5, 2, [])
    assert sum(one["kind"] == "Dragon report" for one in before["history"]["rows"]) == 3


@pytest.mark.parametrize("extra, verdict", [(0, "damaged"), (1, "truncated")])
def test_a_line_over_the_bound_ends_the_reading_in_both_homes(tmp_path, both, extra, verdict):
    path = drives.clean_full(tmp_path)
    room = 65538 - len(row(path.name, 1, label=""))
    (path / FILE).write_bytes(row(path.name) + row(path.name, 1, label="x" * (room + extra))
                              + row(path.name, 2))
    found = []
    for home in Home:
        if home is Home.DATABASE:
            assert isinstance(move(both, path.name), DriveSession)
        assert both.home(path.name) is home
        found.append((shown(tmp_path, both, path.name), lines_of(both, path.name)))
    assert found[0] == found[1]
    page, lines = found[0]
    assert (page["gaps"]["damaged"], page["gaps"]["truncated"]) == (
        (1, []) if verdict == "damaged" else (0, ["reports"]))
    # The line behind it keeps its number, whether or not the page reads that far.
    assert [line.ord for line in lines] == [1, 2, 3]
    assert (lines[1].text is None) == bool(extra)


def test_a_file_is_read_whole_across_its_pieces(tmp_path, monkeypatch):
    monkeypatch.setattr(evidence_log, "_PIECE", 7)
    log = EvidenceLog(tmp_path / FILE)
    assert list(log.lines()) == []
    log.path.write_bytes(b'{"a":1}\n\n{"b":"\xc3\xa9"}\r\n[]\n{"c":3}')
    assert list(log.lines()) == [
        Line(1, '{"a":1}'), Line(2, None, b""), Line(3, '{"b":"\u00e9"}\r'),
        Line(4, None, b"[]"), Line(5, None, b'{"c":3}', False)]


def test_an_unprotected_database_neither_keeps_nor_shows_evidence(tmp_path, both):
    path = drives.clean_full(tmp_path)
    heard(both, tmp_path, path.name, 1700000200)
    assert isinstance(move(both, path.name), DriveSession)
    kept = (path / FILE).read_bytes()
    database = both.database
    database.opened = replace(database.opened, private=False)
    log = drive_evidence(both, path.name)
    assert log.append(alert(path.name)) is False
    assert (log.saved, log.dropped, log.errors) == (0, 0, 1)
    say = log.last_error
    assert say.count(".") == 1 and say.endswith(".") and "restart" in say
    with pytest.raises(PermissionError) as refused:
        log.lines()
    assert str(refused.value) == say
    assert heard(both, tmp_path, path.name, 1700000300).status()["evidence_missed"] == 1
    assert len(list(database.lines(path.name, EVIDENCE))) == 1
    assert (path / FILE).read_bytes() == kept
    assert not (tmp_path / "alerts").exists()
    with desk(tmp_path, both) as (client, headers):
        reply = client.post(INVOKE, headers=headers, json=event(client, path.name))
        assert reply.status_code == 503
        assert reply.json["refused"] and reply.json["error"] == say


@pytest.mark.parametrize("home", Home)
def test_a_log_counts_what_it_could_not_keep(tmp_path, both, monkeypatch, home):
    path = drives.clean_full(tmp_path)
    if home is Home.DATABASE:
        assert isinstance(move(both, path.name), DriveSession)
    log = drive_evidence(both, path.name)
    assert log.append(alert(path.name))
    assert log.append(alert(path.name, label="x" * 65536)) is False
    assert (log.saved, log.dropped, log.errors) == (1, 0, 1)
    assert log.last_error == "evidence line too large"
    with monkeypatch.context() as full:
        full.setattr(evidence_log.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
        assert log.append(alert(path.name)) is False
    assert (log.saved, log.dropped, log.errors) == (1, 1, 1)
    if home is Home.DATABASE:
        both.database.opened = replace(both.database.opened, read_only="It can only be read.")
        assert log.append(alert(path.name)) is False
        assert (log.errors, log.last_error) == (2, "It can only be read.")
    assert len(lines_of(both, path.name)) == 1


def test_a_recorder_and_its_watch_share_one_log(tmp_path, both, monkeypatch):
    monkeypatch.setattr("src.core.drive.recorder.Thread", lambda **_: SimpleNamespace(
        start=lambda: None))
    drive = both.database.create(name="Walk", origin="live", sources=[], row_policy="full")
    live = DriveRecorder(both.folders, drive, None, {}, None, survey=both.database)
    hub = FieldHub()
    watch = DriveWatch(hub, lambda: SETTINGS, tmp_path / "alerts", front=both)
    assert watch.start(drive.id)["ok"]
    assert watch._evidence is live.evidence
    hub.publish("observation", replace(sighting(1700000200), session_id=drive.id))
    ended(watch)
    assert (live.evidence.saved, live.evidence.errors, live.evidence.dropped) == (1, 0, 0)
    assert live.finish(True).warnings == ()
    assert len(lines_of(both, drive.id)) == 1
    assert not (tmp_path / "sessions" / drive.id).exists()


@pytest.mark.parametrize("recorded", [False, True])
def test_a_watch_goes_on_where_the_drive_moved_to(tmp_path, both, monkeypatch, recorded):
    id = drives.clean_full(tmp_path).name
    live = None
    if recorded:
        monkeypatch.setattr("src.core.drive.recorder.Thread", lambda **_: SimpleNamespace(
            start=lambda: None))
        live = DriveRecorder(both.folders, both.folders.load(id), None, {}, None)
    hub = FieldHub()
    watch = DriveWatch(hub, lambda: SETTINGS, tmp_path / "alerts", front=both)
    assert watch.start(id)["ok"]
    if live:
        # A watch that is slow to stop outlives the recording it was started for.
        assert watch._evidence is live.evidence
        live.finish(True)
    assert isinstance(move(both, id), DriveSession)
    hub.publish("observation", replace(sighting(1700000200), session_id=id))
    ended(watch)
    status = watch.status()
    assert (status["evidence_saved"], status["evidence_missed"]) == (1, 0)
    assert len(list(both.database.lines(id, EVIDENCE))) == 1
    assert not (tmp_path / "sessions" / id / FILE).exists()


def test_a_row_waits_while_its_drive_is_moved(tmp_path, both, monkeypatch):
    id = drives.clean_full(tmp_path).name
    log = drive_evidence(both, id)
    admit, kept, told = folder_import.admit_from, [], Queue()
    monkeypatch.setattr(both.folders, "_io", Watched(both.folders._io, told))
    writer = telling(told, lambda: kept.append(log.append(alert(id))))

    def admitted(*args):
        # The folder has had its last check.
        writer.start()
        assert told.get(timeout=30) == "waits"
        return admit(*args)

    monkeypatch.setattr(folder_import, "admit_from", admitted)
    assert isinstance(move(both, id), DriveSession)
    writer.join(30)
    assert kept == [True] and log.saved == 1
    assert len(list(both.database.lines(id, EVIDENCE))) == 1


@pytest.mark.parametrize("attached", ["before", "after"])
def test_a_full_disk_does_not_hide_that_the_folder_is_not_private(tmp_path, both, monkeypatch,
                                                                  attached):
    id = drives.clean_full(tmp_path).name
    log = drive_evidence(both, id)
    assert isinstance(move(both, id), DriveSession)
    if attached == "after":
        log = drive_evidence(both, id)
    both.database.opened = replace(both.database.opened, private=False)
    monkeypatch.setattr(evidence_log.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    assert log.append(alert(id)) is False
    assert (log.saved, log.dropped, log.errors) == (0, 0, 1)
    assert "fix its permissions" in log.last_error


def revised(tmp_path):
    """Three revisions of one alert around another, and one no alert's reader accepts."""
    path = drives.clean_full(tmp_path)
    first, other = alert(path.name, 1), alert(path.name, 2)
    rows = [first, other, replace(first, count=2), replace(first, count=3)]
    data = b"".join(json.dumps(one.to_json()).encode() + b"\n" for one in rows)
    (path / "alerts.jsonl").write_bytes(data + row(path.name, 3, confidence="certain"))
    return path, [rows[3], other]


def test_the_latest_alerts_are_equal_in_both_homes(tmp_path, both):
    path, latest = revised(tmp_path)
    assert latest_alerts(both, path.name) == latest
    assert isinstance(move(both, path.name), DriveSession)
    assert latest_alerts(both, path.name) == latest


def test_a_refused_last_revision_holds_no_drive_back(tmp_path, both):
    path, latest = revised(tmp_path)
    with (path / "alerts.jsonl").open("ab") as stream:
        stream.write(row(path.name, 1, confidence="certain"))
    assert latest_alerts(both, path.name) == latest
    assert isinstance(move(both, path.name), DriveSession)
    assert latest_alerts(both, path.name) == latest


CLEAN = (drives.clean_full, drives.damaged_middle, drives.refused_row, drives.torn_partial,
         drives.crash_after_journal, drives.journal_conflict, wigle)


@pytest.mark.parametrize("make", CLEAN)
def test_an_equal_copy_passes(tmp_path, importer, make):
    path = make(tmp_path)
    if make is not wigle:
        (path / FILE).write_bytes(b"".join(spoiled(path.name)))
    pair = paired(importer, path)
    assert evidence_check.check(pair).differences == ()
    assert alert_check.check(pair).differences == ()


def test_an_unprotected_copy_of_a_drive_without_evidence_passes(tmp_path, importer):
    pair = paired(importer, drives.clean_full(tmp_path))
    survey = pair.staged.store
    survey.opened = replace(survey.opened, private=False)
    assert evidence_check.check(pair).differences == ()


def test_a_file_with_a_second_name_keeps_its_drive_in_the_folder(tmp_path, importer):
    path = drives.clean_full(tmp_path)
    (path / FILE).write_bytes(row(path.name))
    os.link(path / FILE, tmp_path / "second.jsonl")
    found, = evidence_check.check(paired(importer, path)).differences
    assert (found.check, found.file, found.line) == ("evidence", FILE, None)


def test_the_alert_check_sees_the_table_alone_change(tmp_path, importer):
    path, _ = revised(tmp_path)
    pair = paired(importer, path)
    assert alert_check.check(pair).differences == ()
    with pair.staged.store._write() as connection:
        changed = connection.execute(
            "DELETE FROM state WHERE stream = (SELECT n FROM stream WHERE name = ?) AND pos = 1",
            (LATEST.name,)).rowcount
    assert changed == 1
    folder, copy = homes(pair)
    assert latest_alerts(folder, path.name) == latest_alerts(copy, path.name)
    found, = alert_check.check(pair).differences
    assert (found.check, found.file, found.expected, found.found) == (
        "alerts", "alerts.jsonl", None, None)


def test_an_alert_named_like_a_line_number_is_not_that_line(tmp_path, importer):
    path = drives.clean_full(tmp_path)
    (path / "alerts.jsonl").write_bytes(row(path.name, id="2") + b"{}\n")
    assert alert_check.check(paired(importer, path)).differences == ()


def test_a_changed_alert_table_keeps_the_drive_in_its_folder(tmp_path, importer, monkeypatch):
    passes(monkeypatch)
    path, _ = revised(tmp_path)
    pair = paired(importer, path)
    with pair.staged.store._write() as connection:
        connection.execute(
            "DELETE FROM state WHERE stream = (SELECT n FROM stream WHERE name = ?) AND pos = 1",
            (LATEST.name,))
    result = importer.compare(pair.staged)
    assert isinstance(result, folder_import.Refused)
    assert [one.check for one in result.differences] == ["alerts"]


def test_the_alert_check_sees_a_revision_more(tmp_path, importer):
    path, latest = revised(tmp_path)
    pair = paired(importer, path)
    pair.staged.store.append(path.name, ALERTS, [replace(latest[0], count=4)])
    assert [found.file for found in alert_check.check(pair).differences] == ["alerts.jsonl"]


@pytest.mark.parametrize("fault, at", [("more", 11), ("other", 1), ("ended", 10)])
def test_the_evidence_check_names_the_line(tmp_path, importer, monkeypatch, fault, at):
    path = drives.clean_full(tmp_path)
    (path / FILE).write_bytes(b"".join(spoiled(path.name)))
    pair = paired(importer, path)
    survey = pair.staged.store
    if fault == "more":
        survey.append(path.name, EVIDENCE, [alert(path.name).to_json()])
    else:
        ask = survey.lines

        def altered(id, source, **kwargs):
            for line in ask(id, source, **kwargs):
                if source is EVIDENCE and line.ord == at:
                    line = (replace(line, ended=True) if fault == "ended" else
                            replace(line, text=line.text.replace("Camera", "camera")))
                yield line

        monkeypatch.setattr(survey, "lines", altered)
    found, = evidence_check.check(pair).differences
    assert (found.check, found.file, found.line, found.expected, found.found) == (
        "evidence", FILE, at, None, None)


@pytest.mark.parametrize("home", Home)
def test_the_watch_writes_beside_a_reader(tmp_path, both, home):
    path = drives.clean_full(tmp_path)
    if home is Home.DATABASE:
        assert isinstance(move(both, path.name), DriveSession)
    hub = FieldHub()
    watch = DriveWatch(hub, lambda: SETTINGS, tmp_path / "alerts", front=both)
    assert watch.start(path.name)["ok"]
    done, begun, some, seen, faults = Event(), Event(), Event(), [], []

    def reader():
        try:
            last = False
            while not last:
                last = done.is_set()
                found = lines_of(both, path.name)
                assert all(line.text is not None for line in found)
                assert [line.ord for line in found] == list(range(1, len(found) + 1))
                seen.append(len(found))
                begun.set()
                if found:
                    some.set()
        except BaseException as error:
            faults.append(error)

    beside = Thread(target=reader)
    beside.start()
    try:
        assert begun.wait(30)
        for number in range(200):
            if number == 100:
                # The reader has met rows, and more are on their way.
                assert some.wait(30)
            hub.publish("observation", sighting(1700000200 + number, number))
    finally:
        ended(watch)
        done.set()
        beside.join(30)
    assert not beside.is_alive() and not faults, faults
    status = watch.status()
    assert (status["evidence_saved"], status["evidence_missed"], status["dropped"]) == (200, 0, 0)
    lines = lines_of(both, path.name)
    assert [json.loads(line.text)["time_utc"] for line in lines] == [
        1700000200 + number for number in range(200)]
    assert seen == sorted(seen) and any(0 < count < 200 for count in seen)
    assert (seen[0], seen[-1]) == (0, 200)


@pytest.mark.parametrize("first", ["read", "write"])
def test_a_file_is_never_read_and_written_at_once(tmp_path, monkeypatch, first):
    log = EvidenceLog(tmp_path / FILE)
    assert log.append(alert("one"))
    inside, leave, found, told = Event(), Event(), [], Queue()
    monkeypatch.setattr(evidence_log, "_turn", Watched(evidence_log._turn, told))

    def pause():
        if not inside.is_set():
            inside.set()
            assert leave.wait(30)

    def read():
        found.append(len(list(log.lines())))

    def write():
        found.append(log.append(alert("one", 1)))

    if first == "read":
        ask = Path.open

        def held(path, *args, **kwargs):
            stream = ask(path, *args, **kwargs)
            pause()
            return stream

        monkeypatch.setattr(Path, "open", held)
    else:
        sync = os.fsync
        monkeypatch.setattr(os, "fsync", lambda number: (pause(), sync(number)))
    holder, other = (read, write) if first == "read" else (write, read)
    holder, other = Thread(target=holder), telling(told, other)
    holder.start()
    try:
        assert inside.wait(30)
        other.start()
        assert told.get(timeout=30) == "waits" and not found
    finally:
        leave.set()
        holder.join(30)
    other.join(30)
    assert found == ([1, True] if first == "read" else [True, 2])
    assert log.errors == 0


def test_a_watch_with_no_drive_store_keeps_a_file_of_its_own(tmp_path):
    heard(None, tmp_path, "alone", 1700000200)
    log = EvidenceLog(tmp_path / "alerts" / "drive_alone.jsonl")
    assert len(list(log.lines())) == 1


def test_a_store_without_a_database_reads_the_folder(tmp_path):
    path = drives.clean_full(tmp_path)
    front = Front(SessionStore(tmp_path), None, "")
    log = drive_evidence(front, path.name)
    assert isinstance(log, EvidenceLog) and log.path == path / FILE
    with pytest.raises(FileNotFoundError, match="^unknown session$"):
        drive_evidence(front, "20200101-000000")
