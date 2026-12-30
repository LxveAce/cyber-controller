"""An imported WiGLE file is a part of its drive under its own name and digest, and only its placed
rows count in it."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from itertools import count

import pytest

from src.core.aircraft.captures import TRACK_HEADER
from src.core.drive.legacy_folder import read_folder
from src.core.drive.store import SessionStore
from src.core.field.drive import DrivePart
from src.core.field.source import FileKind, SourceFile
from src.core.field.streams import ALERTS, OBSERVATIONS
from src.core.field.survey_keep import KeepError, admit_from
from src.core.field.survey_rows import MAX_BODY, Batch, PartWrite
from src.core.field.surveydb import SurveyReadOnly, open_survey
from src.integrations.quartermaster import files as qm
from src.integrations.quartermaster.importer import Importer
from src.security import win_acl
from tests import drive_folders as drives
from tests.test_folder_import import wigle
from tests.test_qm_import import HEADER, STEM, TIME
from tests.test_survey_keep import agreed, placed, staged_folder, tamper, unmarked
from tests.test_surveydb_write import WithoutWal, alert, ap, ask, dump, make, watched

NOW = 1700001000.0
FIRST, TRACK, SECOND, THIRD = (
    f"{STEM}{ending}" for ending in (".wigle.csv", ".track.csv", "-1.wigle.csv", "-2.wigle.csv"))


@pytest.fixture(autouse=True)
def fixed(monkeypatch):
    # At one time both homes give a drive the same id. Making a folder owner-only starts a program.
    monkeypatch.setattr("time.time", lambda: NOW)
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)


@pytest.fixture(params=["wal", "rollback"])
def journal(request, monkeypatch):
    if request.param == "rollback":
        real = sqlite3.connect
        monkeypatch.setattr(sqlite3, "connect", lambda *args, **options: real(
            *args, **{"factory": WithoutWal, **options}))
    return request.param


def opened(folder):
    folder.mkdir(exist_ok=True)
    return open_survey(folder, app_version="2.1.0")


@pytest.fixture
def survey(tmp_path):
    with closing(opened(tmp_path / "drive")) as store:
        yield store


def csv(*places, broken=0):
    """A WiGLE file with a row for each, placed where it is true, and unfinished rows at the end."""
    rows = [f"00:11:22:33:{n >> 8:02X}:{n & 255:02X},net {n},[ESS],{TIME},1,2412,-55,"
            f"{'1,2,3,4' if place else ',,,'},,,WIFI\n" for n, place in enumerate(places, 1)]
    return (HEADER + "".join(rows) + "broken\n" * broken).encode()


def original(name, data):
    """The file as a preview describes it, and its records."""
    found = []
    file = qm.read(SourceFile(name, FileKind.UNKNOWN, sha256(data).hexdigest(), len(data), "", {},
                              NOW - 60, "upload", "", 0, 0, ()), data, found.append)
    return file, found


def importing(store, *files, **values):
    return store.create(**{**dict(
        name="Trip", origin="import", sources=[qm.source_ref(file) for file in files],
        row_policy="full", files=files), **values}).id


def of(id, rows, start=1):
    """The records as the drive's own, under the numbers its stream gives them."""
    return [replace(row, session_id=id, seq=number) for number, row in enumerate(rows, start)]


def send(store, id, file, rows, start=1, size=1024):
    """Every chunk of one file. Gives what the last one answered."""
    rows = of(id, rows, start)
    for offset in range(0, max(len(rows), 1), size):
        answer = store.import_part(id, file.name, rows[offset:offset + size], offset=offset,
                                   token=f"{file.name} {offset}")
        assert (answer.lost, answer.repeated) == (0, False)
    return answer


def finish(store, id, **values):
    return store.flush(Batch(id, "finish", state="stopped", stopped_at=NOW, **values)).session


def refused(store, kind, ask_it, match=None):
    before = dump(store.folder)
    with pytest.raises(kind, match=match):
        ask_it()
    assert dump(store.folder) == before


OTHER = "only from its files"
SMALL = csv(True, False, True, broken=1)
LARGE = csv(*(n % 3 > 0 for n in range(1500)))
NOWHERE = csv(False, False)


def test_an_import_is_the_same_drive_in_both_homes(tmp_path, journal, survey):
    assert survey.opened.journal == journal
    given = {FIRST: SMALL, TRACK: TRACK_HEADER.encode(), SECOND: LARGE, THIRD: NOWHERE}
    folder = SessionStore(tmp_path / "old", app_version="2.1.0")
    importer = Importer(folder, tmp_path / "imports")
    staged = [importer.stage(name, data)["id"] for name, data in given.items()]
    old = importer.commit(staged, {"name": "Trip"})
    read = {name: replace(original(name, data)[0], imported_at=NOW) for name, data in given.items()}
    assert tuple(read.values()) == old.files

    id, sent = importing(survey, *read.values()), 0
    assert id == old.id
    for name, data in given.items():
        if read[name].kind == FileKind.WIGLE:
            rows = original(name, data)[1]
            answer = send(survey, id, read[name], rows, sent + 1)
            sent += len(rows)
            assert answer.heads == {"observations": sent}
            assert survey.sessions() == []
    kept = finish(survey, id, counts=old.counts)

    assert unmarked(kept) == unmarked(old) and kept.next_index() == old.next_index() == 4
    assert [(part.index, part.filename, part.rows, part.bytes, part.sha256, part.state)
            for part in kept.parts] == [
        (n, name, rows, len(given[name]), sha256(given[name]).hexdigest(), "complete")
        for n, name, rows in ((1, FIRST, 2), (2, SECOND, 1000), (3, THIRD, 0))]
    lines = [line.text for line in survey.lines(id, OBSERVATIONS)]
    assert "\n".join([*lines, ""]).encode() == (
        folder.session_dir(id) / "observations.jsonl").read_bytes()
    assert [json.loads(line)["seq"] for line in lines] == list(range(1, 1506))

    with closing(opened(tmp_path / "copy")) as main, closing(opened(tmp_path / "scratch")) as stage:
        admit_from(main, agreed(staged_folder(main, stage, read_folder(folder.session_dir(id)))))
        for part in (None, 1, 2, 3):
            assert list(survey.rows(id, OBSERVATIONS, part=part)) == list(
                main.rows(id, OBSERVATIONS, part=part))
            assert list(survey.lines(id, OBSERVATIONS, part=part)) == list(
                main.lines(id, OBSERVATIONS, part=part))
        assert placed(survey.folder, "observations") == placed(main.folder, "observations")
        assert main.check(id) == ()
    survey.close()
    with closing(opened(survey.folder)) as again:
        assert again.sessions() == [kept] and again.opened.interrupted == ()
        assert again.check(id) == ()


def test_only_a_placed_row_belongs_to_its_part(tmp_path, survey):
    path = wigle(tmp_path / "old")
    with closing(opened(tmp_path / "copy")) as main, closing(opened(tmp_path / "scratch")) as stage:
        id = admit_from(main, agreed(staged_folder(main, stage, read_folder(path)))).id
        # The folder's rows carry no numbers, and nothing else in it differs.
        assert main.check(id) == tuple(f"observations row {n}: number" for n in range(1, 5))
        assert placed(main.folder, "observations") == [(1, None), (2, 1), (3, None), (4, 2)]

        rows = [OBSERVATIONS.record.from_json(row) for row in main.rows(id, OBSERVATIONS)]
        kept = main.session(id)
        files = [replace(original(part.filename, SMALL)[0], kind=FileKind.WIGLE, rows_ok=2)
                 for part in kept.parts]
        assert importing(survey, *files) == id
        for file, start in zip(files, (0, 2), strict=True):
            send(survey, id, file, rows[start:start + 2], start + 1, size=1)
        finish(survey, id)

        assert placed(survey.folder, "observations") == placed(main.folder, "observations")
        for part in (None, 1, 2):
            new, old = ([{**row, "session_id": None, "seq": None}
                         for row in store.rows(id, OBSERVATIONS, part=part)]
                        for store in (survey, main))
            assert new == old and len(new) == (4 if part is None else 1)
        assert survey.check(id) == ()


def test_a_folder_that_counts_its_parts_from_none_is_still_refused(tmp_path, survey):
    path = drives.imported_wigle(tmp_path / "old")
    with closing(opened(tmp_path / "scratch")) as stage, pytest.raises(KeepError) as caught:
        staged_folder(survey, stage, read_folder(path))
    assert caught.value.difference.file == "part-0"


def test_a_row_without_a_signal_is_in_no_part(survey):
    file, rows = original(FIRST, csv(True, True))
    id = importing(survey, file)
    part, = send(survey, id, file, [replace(rows[0], rssi=None), rows[1]]).session.parts
    assert part.rows == 1 and placed(survey.folder, "observations") == [(1, None), (2, 1)]


def test_a_chunk_is_kept_whole_or_not_at_all(journal, survey):
    assert survey.opened.journal == journal
    (first, some), (second, more) = original(FIRST, SMALL), original(SECOND, csv(1, 0, 1, 1))
    id = importing(survey, first, second)
    send(survey, id, first, some)
    rows = of(id, more, len(some) + 1)

    def chunk(offset):
        return survey.import_part(id, second.name, rows[offset:offset + 2], offset=offset,
                                  token=f"second {offset}")

    for offset in (0, 2):
        before, revision = dump(survey.folder), survey.revision(id)
        for step in count(1):
            writer = watched(survey, step)
            try:
                answer = chunk(offset)
                break
            except OSError as exc:
                assert "disk I/O error" in str(exc)
                assert dump(survey.folder) == before, step
        assert step > 10 and writer.count == step - 1
        survey._writer = writer._connection
        assert survey.revision(id) == revision + 1
        assert answer.heads == {"observations": 5 + offset}
    assert [(part.rows, part.state) for part in answer.session.parts] == [
        (2, "complete"), (3, "complete")]
    assert finish(survey, id).parts == answer.session.parts
    assert [drive.id for drive in survey.sessions()] == [id] and survey.check(id) == ()


def test_a_row_that_cannot_be_kept_costs_its_whole_chunk(survey):
    file, rows = original(FIRST, csv(*[True] * 12))
    id = importing(survey, file)
    rows = of(id, rows)
    survey.import_part(id, file.name, rows[:2], offset=0, token="a")
    for name in ("\ud800", "x" * MAX_BODY):
        bad = [*rows[2:5], replace(rows[5], name=name), *rows[6:]]
        refused(survey, ValueError, lambda: survey.import_part(
            id, file.name, bad, offset=2, token="b"), "cannot be kept")
    # As long as a line may be under a number of one digit, and it is the tenth.
    line = len(json.dumps(replace(rows[9], name="", seq=1).to_json(), ensure_ascii=False,
                          separators=(",", ":")).encode())
    longest = replace(rows[9], name="x" * (MAX_BODY - line))
    bad = [*rows[2:9], longest, *rows[10:]]
    refused(survey, ValueError, lambda: survey.import_part(
        id, file.name, bad, offset=2, token="b"), "cannot be kept")
    survey.import_part(id, file.name, rows[2:], offset=2, token="b")
    assert finish(survey, id).parts[0].rows == 12 and survey.check(id) == ()


def test_the_last_chunk_sent_again_changes_nothing(survey):
    (first, some), (empty, _) = original(FIRST, SMALL), original(SECOND, csv())
    id = importing(survey, first, empty)
    rows = of(id, some)
    for args in ((first.name, rows[:1], 0, "a"), (first.name, rows[1:], 1, "b"),
                 (empty.name, [], 0, "c")):
        name, chunk, offset, token = args
        answer = survey.import_part(id, name, chunk, offset=offset, token=token)
        assert not answer.repeated
        before, writes = dump(survey.folder), survey._writer.total_changes
        again = survey.import_part(id, name, chunk, offset=offset, token=token)
        assert again == replace(answer, repeated=True) and dump(survey.folder) == before
        assert survey._writer.total_changes == writes
        refused(survey, ValueError, lambda: survey.import_part(
            id, name, chunk, offset=offset, token="another"))
    assert [(part.index, part.rows, part.state) for part in answer.session.parts] == [
        (1, 2, "complete"), (2, 0, "complete")]
    survey.close()
    with closing(opened(survey.folder)) as store:
        assert store.import_part(id, empty.name, [], offset=0, token="c").repeated


def test_what_does_not_follow_is_refused(survey):
    (first, some), (second, more), (track, _) = (
        original(FIRST, SMALL), original(SECOND, csv(True)),
        original(TRACK, TRACK_HEADER.encode()))
    id = importing(survey, first, track, second)
    rows = of(id, some)

    def no(name, chunk, offset, *, drive=id, kind=ValueError, token="t", match=None):
        refused(survey, kind, lambda: survey.import_part(
            drive, name, chunk, offset=offset, token=token), match)

    no("other.csv", rows, 0)
    no(track.name, [], 0)
    no(second.name, of(id, more), 0)
    no(first.name, rows, 1)
    no(first.name, rows, -1)
    no(first.name, rows, True)
    no(first.name, [], 0)
    no(first.name, [*rows, *rows], 0)
    no(first.name, rows * 2000, 0, match="at most 4096 rows")
    no(first.name, some, 0)
    no(first.name, of("20200101-000000", some), 0)
    no(first.name, [row.to_json() for row in rows], 0, kind=TypeError)
    no(first.name, rows, 0, token=None)
    no(first.name, rows, 0, token="\ud800")
    no(first.name, of("20200101-000000", some), 0, drive="20200101-000000",
       kind=FileNotFoundError)
    for values in (dict(row_policy="representative"), dict(state="running"),
                   dict(state="stopped"), dict(origin="live")):
        other = importing(survey, first, **values)
        no(first.name, of(other, some), 0, drive=other)

    survey.import_part(id, first.name, rows[:1], offset=0, token="a")
    for offset, chunk in ((0, rows[:1]), (2, rows[2:]), (1, []), (1, [*rows[1:], rows[2]])):
        no(first.name, chunk, offset)
    no(second.name, of(id, more), 0)
    changed = original(FIRST, SMALL + b"broken\n")[0]
    survey.attach(id, changed)
    no(first.name, rows[1:], 1)
    survey.attach(id, replace(changed, rows_ok=1))
    no(second.name, of(id, more), 0)
    survey.attach(id, first)
    survey.import_part(id, first.name, rows[1:], offset=1, token="b")
    survey.import_part(id, second.name, of(id, more, 4), offset=0, token="c")


def test_no_other_row_takes_the_number_of_a_row_that_was_not_sent(survey):
    (first, some), (second, more) = original(FIRST, SMALL), original(SECOND, csv(True))
    id = importing(survey, first, second)
    rows = of(id, some)

    def nothing_else_goes_in():
        refused(survey, ValueError, lambda: survey.append(id, OBSERVATIONS, [ap()]), OTHER)
        for values in (dict(rows={OBSERVATIONS: [ap()]}), dict(parts=[
                PartWrite(survey.session(id).next_index(), created_at=1.0, rows=[ap()])])):
            for state in (None, "running", "stopped"):
                refused(survey, ValueError, lambda: survey.flush(Batch(
                    id, None, state=state, stopped_at=NOW, **values)), OTHER)

    nothing_else_goes_in()
    survey.import_part(id, first.name, rows[:1], offset=0, token="a")
    nothing_else_goes_in()
    refused(survey, ValueError, lambda: survey.import_part(
        id, first.name, rows[2:], offset=2, token="b"), "missing before")
    # An import that is said to run is no less an import.
    survey.flush(Batch(id, None, state="running"))
    nothing_else_goes_in()
    survey.flush(Batch(id, None, state="waiting"))

    survey.append(id, ALERTS, [alert()])
    survey.flush(Batch(id, None, rows={ALERTS: [alert("a2")], OBSERVATIONS: []}))
    survey.import_part(id, first.name, rows[1:], offset=1, token="b")
    nothing_else_goes_in()
    send(survey, id, second, more, 4)
    nothing_else_goes_in()
    finish(survey, id)
    nothing_else_goes_in()
    assert [row["name"] for row in survey.rows(id, OBSERVATIONS)] == [
        row.name for row in (*some, *more)]
    assert len(list(survey.rows(id, ALERTS))) == 2 and survey.check(id) == ()


def test_an_import_is_hidden_until_it_is_finished(tmp_path, journal, survey):
    assert survey.opened.journal == journal
    (first, some), (second, more) = original(FIRST, SMALL), original(SECOND, csv(True, True))
    id = importing(survey, first, second)
    send(survey, id, first, some)
    rows = of(id, more, 4)
    survey.import_part(id, second.name, rows[:1], offset=0, token="a")

    for state in ("stopped", "incomplete", "discarded"):
        refused(survey, ValueError, lambda: survey.flush(Batch(
            id, None, state=state, stopped_at=NOW, rows={ALERTS: [alert()]})), "not whole")
    for parts in ([PartWrite(2, rows=[ap()])], [PartWrite(2, closes="complete")],
                  [PartWrite(1, rows=[ap()])], [PartWrite(3, created_at=1.0)]):
        refused(survey, ValueError, lambda: survey.flush(Batch(id, None, parts=parts)))
    assert survey.sessions() == []
    survey.close()

    with closing(opened(survey.folder)) as store:
        assert store.sessions() == [] and store.opened.interrupted == ()
        assert (store.session(id).state, store.session(id).parts[1].state) == ("waiting", "active")
        assert store.check(id) == ()
        with closing(opened(survey.folder)) as other, pytest.raises(SurveyReadOnly):
            other.import_part(id, second.name, rows[1:], offset=1, token="b")
        store.import_part(id, second.name, rows[1:], offset=1, token="b")
        assert store.sessions() == []
        kept = finish(store, id, counts={"rows": 5})
        assert store.sessions() == [kept]
        assert store.check(id) == ()


def test_a_recorded_part_is_still_named_and_measured_by_its_lines(survey):
    id = make(survey).id
    part, = survey.flush(Batch(id, None, parts=[
        PartWrite(1, created_at=5.0, rows=[ap()], closes="complete")])).session.parts
    data = "".join(line.text + "\n" for line in survey.lines(id, OBSERVATIONS)).encode()
    assert part == DrivePart(1, "part-00001.jsonl", FileKind.CC_JSON, 1, len(data),
                             sha256(data).hexdigest(), "complete", 5.0)
    tamper(survey.folder, "UPDATE part SET bytes = 1, sha256 = NULL, rows = 7")
    assert survey.check(id) == ("part 1: rows", "part 1: bytes", "part 1: sha256")


@pytest.mark.parametrize(("change", "told"), [
    ("rows = rows + 1", "rows"), ("rows = 0", "rows"), ("bytes = bytes + 1", "original"),
    ("filename = 'other.csv'", "original"), (f"sha256 = '{'ab' * 32}'", "original"),
    ("sha256 = NULL, bytes = 9", None), ("sha256 = 'short'", "original"),
    ("bytes = -1", "original"), ("filename = ''", "original"), ("rows = -1", "rows")])
def test_check_names_an_imported_part_that_differs(survey, change, told):
    (first, some), (second, more) = original(FIRST, SMALL), original(SECOND, csv(True))
    id = importing(survey, first, second)
    send(survey, id, first, some)
    send(survey, id, second, more, 4)
    finish(survey, id)
    other = importing(survey, first, second)
    send(survey, other, first, some)
    send(survey, other, second, more, 4)
    assert survey.check(id) == ()
    tamper(survey.folder, f"UPDATE part SET {change} WHERE idx = 2")
    assert survey.check(id) == ((f"part 2: {told}",) if told else ())


def test_check_names_a_part_whose_original_is_not_listed(survey):
    file, rows = original(FIRST, SMALL)
    id = importing(survey, file)
    send(survey, id, file, rows)
    finish(survey, id)
    survey.attach(id, replace(file, kind=FileKind.UNKNOWN))
    assert survey.check(id) == ("part 1: original",)
    survey.attach(id, replace(file, notes=("Kept.",)))
    assert survey.check(id) == ()
    survey.detach(id, file.name)
    assert survey.check(id) == ("part 1: original",)
    assert ask(survey.folder, "SELECT count(*) FROM event WHERE part = 1") == [(2,)]


def test_check_names_a_part_of_a_drive_that_has_no_rows(tmp_path, survey):
    folder = SessionStore(tmp_path / "old", app_version="2.1.0")
    importer = Importer(folder, tmp_path / "imports")
    old = importer.commit([importer.stage(FIRST, csv())["id"]], {"name": "Trip"})
    with closing(opened(tmp_path / "scratch")) as stage:
        id = admit_from(survey, agreed(staged_folder(
            survey, stage, read_folder(folder.session_dir(old.id))))).id
    assert survey.check(id) == ()
    assert ask(survey.folder, "SELECT n FROM stream WHERE name = 'observations'") == []
    survey.detach(id, FIRST)
    assert survey.check(id) == ("part 1: original",)
