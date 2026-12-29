"""An old drive folder goes into the survey database whole, byte for byte, or not at all."""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from dataclasses import fields, replace
from hashlib import sha256
from itertools import islice

import pytest

from src.core.drive.legacy_folder import (
    ROW_FILES,
    file_lines,
    old_page,
    part_of,
    read_folder,
    recovered_manifest,
    recovered_rows,
)
from src.core.drive.store import SessionStore
from src.core.field import streams, survey_rows
from src.core.field.lines import Line
from src.core.field.observation import Observation
from src.core.field.source import FileKind
from src.core.field.streams import (
    AIRCRAFT,
    ALERTS,
    MESH_NODES,
    MESH_PACKETS,
    OBSERVATIONS,
    TRACK,
)
from src.core.field.survey_keep import (
    FileStamp,
    KeepError,
    adopt,
    keep_lines,
)
from src.core.field.survey_rows import MAX_BODY
from src.core.field.surveydb import SurveyReadOnly, open_survey
from src.security import win_acl
from tests import drive_folders as drives
from tests.test_legacy_folder import _snapshot
from tests.test_surveydb_write import (
    LATEST,
    WithoutWal,
    ask,
    dump,
    fix,
    make,
    raw,
)

NOW = 1700001000.0
PAGED = ("observations", "track", "mesh_packets", "alerts", "aircraft", "mesh_nodes")


@pytest.fixture(autouse=True)
def quick_protection(monkeypatch):
    # Making a folder owner-only starts a program each time.
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)


@pytest.fixture
def journals(request, monkeypatch):
    """The journal of the survey and of the scratch store."""
    main, scratch = getattr(request, "param", ("wal", "wal"))
    real = sqlite3.connect

    def connect(target, *args, **options):
        if (scratch if "staging" in str(target) else main) == "rollback":
            options = {"factory": WithoutWal, **options}
        return real(target, *args, **options)

    monkeypatch.setattr(sqlite3, "connect", connect)
    return main, scratch


both = pytest.mark.parametrize(
    "journals", [("wal", "wal"), ("rollback", "rollback")], indirect=True)
@pytest.fixture
def opener(journals):
    opened = []

    def open_one(folder):
        folder.mkdir(parents=True, exist_ok=True)
        opened.append(open_survey(folder, app_version="2.1.0"))
        return opened[-1]

    yield open_one
    for store in opened:
        store.close()


@pytest.fixture
def main(tmp_path, opener, journals):
    store = opener(tmp_path / "drive")
    assert store.opened.journal == journals[0]
    return store


@pytest.fixture
def scratch(main, opener, journals):
    made = iter(range(99))

    def open_one():
        store = opener(main.folder / "survey" / "staging" / f"one-{next(made)}")
        assert store.opened.journal == journals[1]
        return store

    return open_one


def stamps(folder):
    return tuple(FileStamp(**{field.name: getattr(file, field.name) for field in fields(FileStamp)})
                 for file in folder.files)


def projected(folder):
    return recovered_manifest(folder, now=NOW)


def selector(folder):
    return part_of(replace(folder, manifest=projected(folder)))


def staged_folder(main, store, folder):
    staged = adopt(main, store, projected(folder), stamps(folder))
    present = {file.name for file in folder.files}
    for name in ROW_FILES:
        rows = recovered_rows(folder, name)
        if f"{name}.jsonl" in present or rows:
            keep_lines(staged, streams.stream(name), file_lines(folder, name), recovered=rows,
                       part_of=selector(folder) if name == "observations" else None)
    return staged


def rewritten(tmp_path, **files):
    """A clean drive whose row files hold these bytes."""
    path = drives.clean_full(tmp_path / "old")
    for name, data in files.items():
        (path / f"{name}.jsonl").write_bytes(data)
    return read_folder(path)


def lines_of(data, first=1):
    """The lines of a file's bytes, as the folder reader gives them."""
    for number, line in enumerate(data.splitlines(keepends=True) if data else (), first):
        ended = line.endswith(b"\n")
        text = line.removesuffix(b"\n")
        whole = ended and survey_rows.object_of(text) is not None
        yield Line(number, text.decode()) if whole else Line(number, None, text, ended)


def bytes_of(lines):
    return b"".join((line.raw if line.text is None else line.text.encode())
                    + (b"\n" if line.ended else b"") for line in lines)


def placed(folder, stream):
    return ask(folder, "SELECT e.ord, e.part FROM event e JOIN stream s ON s.n = e.stream"
                       " WHERE s.name = ? ORDER BY e.session, e.ord", stream)


def tamper(folder, sql, *values):
    """Change what the store's own rules keep from changing."""
    with closing(raw(folder)) as db:
        for name, in db.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall():
            db.execute(f"DROP TRIGGER {name}")
        db.execute("PRAGMA foreign_keys = OFF")
        assert db.execute(sql, values).rowcount


def refused_at(caught):
    found = caught.value.difference
    return found.check, found.file, found.line


@both
@pytest.mark.parametrize("make_folder", [
    drives.clean_representative, drives.clean_full, drives.part_removed, drives.crash_after_journal,
    drives.crash_after_part_file, drives.journal_conflict])
def test_adopt_preserves_the_projected_drive(tmp_path, main, scratch, opener, make_folder):
    folder = read_folder(make_folder(tmp_path / "old"))
    drive, files, store = projected(folder), stamps(folder), scratch()

    staged = adopt(main, store, drive, files)

    assert (staged.main, staged.store, staged.session, staged.files) == (
        main, store, drive.id, files)
    assert store.session(drive.id) == drive
    if folder.interrupted:
        assert (drive.origin, drive.state) == ("recovered", "incomplete")
        assert len(drive.warnings) == len(folder.manifest.warnings) + 1
    if make_folder is drives.part_removed:
        assert [part.index for part in drive.parts] == [1, 3]
    before = dump(store.folder)
    # A number that was given to a removed part is not given again.
    last = max(part.index for part in drive.parts) + 1
    assert ask(store.folder, "SELECT next_part, revision, last_batch, saved_at FROM session") == [
        (last, 0, None, None)]
    assert ask(store.folder, "SELECT DISTINCT held, held_counts FROM part") == [(0, None)]
    assert not any(before[table] for table in (
        "head", "event", "state", "candidate", "damaged_line", "removal", "import_receipt"))
    with pytest.raises(ValueError, match="not empty"):
        adopt(main, store, drive, files)
    assert dump(store.folder) == before
    store.close()
    again = opener(store.folder)
    assert again.session(drive.id) == drive and dump(again.folder) == before


def test_adopt_refuses_what_the_store_cannot_hold(tmp_path, main, scratch, opener):
    folder = read_folder(drives.part_removed(tmp_path / "old"))
    drive, files, store = projected(folder), stamps(folder), scratch()
    first, third = drive.parts

    def refused(check, file, **changes):
        with pytest.raises(KeepError) as caught:
            adopt(main, store, replace(drive, **changes), files)
        assert refused_at(caught) == (check, file, None)

    refused("parts", "part-0", parts=(replace(first, index=0), third))
    refused("parts", "part-1", parts=(third, first))
    refused("parts", "part-1", parts=(first, first))
    refused("parts", "part-3", parts=(first, replace(third, state="active")))
    refused("parts", f"part-{2**63 - 1}", parts=(first, replace(third, index=2**63 - 1)))
    refused("manifest", "session.json", state="running")
    refused("manifest", "session.json", state="incomplete", origin="import")
    refused("manifest", "session.json", started_at=-1.0)
    refused("manifest", "session.json", name="\ud800")
    refused("manifest", "session.json", counts={"unheard of": 1})
    for same in (main, opener(main.folder)):
        with pytest.raises(ValueError, match="outside the survey"):
            adopt(main, same, drive, files)
    alias = tmp_path / "alias"
    (alias / "survey").mkdir(parents=True)
    main.close()
    os.link(main.folder / "survey" / "survey.db", alias / "survey" / "survey.db")
    main = opener(main.folder)
    with pytest.raises(ValueError, match="outside the survey"):
        adopt(main, opener(alias), drive, files)
    with pytest.raises(SurveyReadOnly):
        adopt(main, opener(store.folder), drive, files)
    for wrong in ((store.folder, store, drive, files), (main, store.folder, drive, files),
                  (main, store, drive.id, files), (main, store, drive, list(files))):
        with pytest.raises(TypeError):
            adopt(*wrong)
    assert not any(dump(store.folder).values())
    imported = replace(drive, parts=(first, replace(third, index=2**63 - 2)), origin="import")
    assert adopt(main, store, imported, files).session == drive.id
    assert store.session(drive.id) == imported


STAMP = FileStamp("session.json", 5, "ab" * 32, (5, -1, 2**64), 0, 0, False)


@pytest.mark.parametrize("files", [
    (), (replace(STAMP, name="other.json"),), (STAMP, STAMP),
    (STAMP, replace(STAMP, name="a.txt")),
    *((STAMP, replace(STAMP, name=name)) for name in (
        "track/../../x", "x//y", "z/", "z\\..\\y", "z\0", "z/.")),
    *((replace(STAMP, name=name), STAMP) for name in ("/etc/x", "C:x", "../x", "")),
    (replace(STAMP, size=-1),), (replace(STAMP, size=True),), (replace(STAMP, size=6),),
    (replace(STAMP, sha256="ab"),), (replace(STAMP, sha256=None),), (replace(STAMP, lines=1),),
    (STAMP, replace(STAMP, name="track.jsonl", lines=1, damaged=2)),
    (STAMP, replace(STAMP, name="track.jsonl", lines=1, torn=True)),
    (STAMP, replace(STAMP, name="track.jsonl", torn=1)),
    (STAMP, replace(STAMP, name="uploads/track.jsonl", lines=1)),
    (replace(STAMP, name="latest_alerts.jsonl", lines=1), STAMP),
    (replace(STAMP, identity=[5, 1, 1]),), (replace(STAMP, identity=(5, 1)),),
    (replace(STAMP, identity=(5, 1, True)),)])
def test_an_inventory_names_what_is_in_the_folder_and_nothing_else(tmp_path, main, scratch, files):
    drive = projected(read_folder(drives.clean_full(tmp_path / "old")))
    store = scratch()
    with pytest.raises(ValueError):
        adopt(main, store, drive, files)
    assert not any(dump(store.folder).values())


ODD = (b'{"kind":"wifi", "address" : "AA:BB:CC:00:00:01","heard_at":5,"seq":9}\r\n'
       b'\n'
       b'  {"name":"caf\xc3\xa9 \\u00e9","unknown":[1.50, 1e2]}  \n'
       b'[1]\n'
       b'\xff\xfe{"a":1}\n'
       b'{"seq":3,"kind":"ble","label":"\\ud800"}\n'
       b'{"seq":4,"lat":NaN}\n')


@both
def test_prefix_and_recovery_have_different_ends(tmp_path, main, scratch):
    long = b"".join(b'{"seq":%d}\n' % n if n % 7 else b"broken %d\n" % n for n in range(1, 4200))
    folders = [read_folder(make_one(tmp_path / make_one.__name__)) for make_one in (
        drives.torn_whole, drives.torn_partial, drives.journal_conflict, drives.damaged_middle,
        drives.missing_track, drives.crash_after_appends)]
    lost = drives.crash_after_journal(tmp_path / "lost")
    (lost / "track.jsonl").unlink()
    folders += [read_folder(lost), rewritten(
        tmp_path, observations=ODD, track=b"", alerts=ODD + b'{"id":"a"', mesh_packets=long,
        evidence=ODD + b'{"id":"whole"}', aircraft=b"\n\n", mesh_nodes=b"torn")]
    assert folders[-2].interrupted and recovered_rows(folders[-2], "track")

    for folder in folders:
        before = _snapshot(folder.path)
        staged = staged_folder(main, scratch(), folder)
        store, id = staged.store, staged.session
        present = {file.name: file for file in folder.files}
        for name in ROW_FILES:
            source, file = streams.stream(name), present.get(f"{name}.jsonl")
            found, extra = list(store.lines(id, source)), recovered_rows(folder, name)
            count = file.lines if file else 0
            if file:
                data = bytes_of(found[:count])
                assert data == (folder.path / file.name).read_bytes()
                assert (len(data), sha256(data).hexdigest()) == (file.size, file.sha256)
            assert found[count:] == [
                Line(number, text) for number, text in enumerate(extra, count + 1)]
            head = ask(store.folder, "SELECT h.last_ord FROM head h JOIN stream s"
                                     " ON s.n = h.stream WHERE s.name = ?", name)
            assert head == ([(count + len(extra),)] if file or extra else [])
            if name not in PAGED:
                continue
            for limit in (1, 2, 2000, 4096):
                cursor = 0
                while True:
                    page = store.page(id, source, cursor, limit)
                    assert repr(page) == repr(old_page(folder, name, cursor, limit))
                    if page.next_cursor == cursor:
                        break
                    cursor = page.next_cursor
        assert _snapshot(folder.path) == before
        assert ask(store.folder, "SELECT DISTINCT heard FROM event") == [(None,)]

        if folder is folders[0]:
            page = store.page(id, OBSERVATIONS, 0, 10)
            assert [row["seq"] for row in page.rows] == [1, 2, 3]
            assert (page.next_cursor, page.dropped) == (4, 1)
            assert [row["seq"] for row in store.rows(id, OBSERVATIONS)] == [1, 2, 3]
            assert "observations row 4: number" in store.check(id)


def test_part_selector_and_columns(tmp_path, main, scratch):
    lines = b"".join(b'{"seq":%d}\n' % n if n != 2 else b"\xff\n" for n in range(1, 7))
    folder = rewritten(tmp_path, observations=lines)
    drive = projected(folder)
    first, second = drive.parts
    drive = replace(drive, state="incomplete", origin="recovered",
                    parts=(first, replace(second, index=3)))
    recovered = ('{"seq":7}', '{"seq":8}')
    for order in ([1, 1, 3, 3, None, None, 3, 1], [None, 3, 3, 1, 3, None, None, None]):
        store, asked, answers = scratch(), [], iter(order)

        def select(line):
            asked.append(line)
            return next(answers)

        staged = adopt(main, store, drive, stamps(folder))
        keep_lines(staged, OBSERVATIONS, file_lines(folder, "observations"), recovered=recovered,
                   part_of=select)
        assert asked == [*file_lines(folder, "observations"), Line(7, recovered[0]),
                         Line(8, recovered[1])]
        assert placed(store.folder, "observations") == [
            (number, part) for number, part in enumerate(order, 1) if number != 2]
        assert [line.ord for line in store.lines(drive.id, OBSERVATIONS, part=3)] == [
            number for number, part in enumerate(order, 1) if part == 3 and number != 2]

    path = drives.imported_wigle(tmp_path / "wigle")
    old = SessionStore(tmp_path / "wigle")
    session = old.load(path.name)
    old.save(replace(session, parts=tuple(
        replace(part, index=part.index + 1) for part in session.parts)))
    staged = staged_folder(main, scratch(), read_folder(path))
    assert all(part.kind == FileKind.WIGLE for part in staged.store.session(path.name).parts)
    assert placed(staged.store.folder, "observations") == [(1, None), (2, 1), (3, None), (4, 2)]

    # The same rows as a drive that is recorded now, and a row whose other fields the reader
    # refuses, which still belongs to its device.
    folder = read_folder(drives.clean_full(tmp_path / "clean"))
    staged = staged_folder(main, scratch(), folder)
    new = make(main).id
    records = {OBSERVATIONS: Observation, ALERTS: ALERTS.record, TRACK: TRACK.record,
               MESH_PACKETS: MESH_PACKETS.record}
    for stream, kind in records.items():
        main.append(new, stream, [
            kind.from_json(json.loads(line.text)) for line in file_lines(folder, stream.name)])
    derived = ("SELECT s.name, e.ord, e.key, e.at, e.layer, e.lat, e.lon, e.my, e.cell FROM event e"
               " JOIN stream s ON s.n = e.stream ORDER BY s.name, e.ord")
    assert ask(staged.store.folder, derived) == ask(main.folder, derived)
    row = json.loads(next(file_lines(folder, "observations")).text)
    odd = json.dumps({**row, "rssi": "strong", "seq": 41}).encode() + b"\n"
    with pytest.raises(ValueError):
        Observation.from_json(json.loads(odd))
    staged = staged_folder(main, scratch(), rewritten(tmp_path / "odd", observations=odd))
    assert ask(staged.store.folder, "SELECT e.key, e.at, e.layer FROM event e JOIN stream s"
                                    " ON s.n = e.stream WHERE s.name = 'observations'") == [
        ("wifi:" + row["address"], row["heard_at"], "wifi")]

    staged = staged_folder(main, scratch(), folder)
    assert staged.store.check(staged.session) == ()
    tamper(staged.store.folder, "UPDATE event SET at = at + 1 WHERE ord = 2 AND stream ="
                                " (SELECT n FROM stream WHERE name = 'observations')")
    assert staged.store.check(staged.session) == ("observations row 2: at",)


def node(network, id, **values):
    return json.dumps(dict(network=network, node_id=id, **values)).encode() + b"\n"


def test_snapshot_positions_and_latest_alerts(tmp_path, main, scratch):
    craft = [b'\xff\n', b'{"icao": "A1", "position_valid": true, "lat": 1, "lon": 2}\n', b"\n",
             b'{"icao":7}\n', b'{"icao":"B2"}\n', b'{"icao":"C3"}']
    nodes = [node("meshtastic", "AB12"), b"[]\n", node("meshcore", "ab12", name="caf\xe9")]
    revisions = [{"id": "a", "n": 1}, {"label": "alone"}, {"id": "b"}, {"id": "a", "n": 2},
                 {"id": ""}]
    alerts = b"\n" + b"".join(json.dumps(row).encode() + b"\n" for row in revisions)
    folder = rewritten(tmp_path, aircraft=b"".join(craft), mesh_nodes=b"".join(nodes),
                       alerts=alerts)
    staged = staged_folder(main, scratch(), folder)
    store, id = staged.store, staged.session

    assert list(store.lines(id, AIRCRAFT)) == list(lines_of(b"".join(craft)))
    assert list(store.lines(id, MESH_NODES)) == list(lines_of(b"".join(nodes)))
    assert list(store.rows(id, AIRCRAFT)) == [json.loads(craft[at]) for at in (1, 3, 4)]
    first = store.page(id, AIRCRAFT, 0, 2)
    assert (len(first.rows), first.next_cursor, first.dropped) == (2, 4, 2)
    rest = store.page(id, AIRCRAFT, 4, 2)
    assert (rest.rows, rest.next_cursor, rest.dropped) == ([{"icao": "B2"}], 6, 1)
    rows = ask(store.folder, "SELECT s.name, k.key, k.pos, k.body, k.ref IS NULL, k.layer"
                             " FROM state k JOIN stream s ON s.n = k.stream"
                             " WHERE s.name <> 'latest_alerts' ORDER BY s.name, k.pos")
    assert rows == [
        ("aircraft", '"A1"', 2, craft[1].decode().strip(), 1, "aircraft"),
        ("aircraft", "null", 4, '{"icao":7}', 1, None),
        ("aircraft", '"B2"', 5, '{"icao":"B2"}', 1, None),
        ("mesh_nodes", '["meshtastic","ab12"]', 1, nodes[0].decode().strip(), 1, None),
        ("mesh_nodes", '["meshcore","ab12"]', 3, nodes[2].decode().strip(), 1, None)]
    assert placed(store.folder, "aircraft") == placed(store.folder, "mesh_nodes") == []
    # Each alert points at its last line, in the place where the alert first came.
    assert ask(store.folder, "SELECT k.key, k.pos, k.body, e.ord FROM state k"
                             " JOIN stream s ON s.n = k.stream JOIN event e ON e.id = k.ref"
                             " AND e.session = k.session ORDER BY k.pos") == [
        ('"a"', 1, None, 5), ("3", 2, None, 3), ('"b"', 3, None, 4), ("6", 4, None, 6)]
    assert [row.get("n") for row in store.rows(id, LATEST)] == [2, None, None, None]
    assert [found for found in store.check(id) if not found.startswith("part")] == []

    for table, data, line in (
            (AIRCRAFT, b"".join(craft[:5]) + b'{"icao":"A1"}\n', 6),
            (AIRCRAFT, b'{"icao":null}\n\n{}\n', 3),
            (MESH_NODES, nodes[0] + nodes[1] + node("meshtastic", "aB12", name="other"), 3)):
        folder = rewritten(tmp_path / f"{table.name} {line}", **{table.name: data})
        staged = adopt(main, scratch(), projected(folder), stamps(folder))
        before = dump(staged.store.folder)
        with pytest.raises(KeepError) as caught:
            keep_lines(staged, table, file_lines(folder, table.name))
        assert refused_at(caught) == ("pages", f"{table.name}.jsonl", line)
        assert dump(staged.store.folder) == before


def stopping(lines, after):
    yield from islice(lines, after)
    raise RuntimeError("the disk went away")


@both
def test_failed_input_leaves_no_prefix(tmp_path, main, scratch):
    data = b"".join(b'{"seq":%d}\n' % n for n in range(1, 600)) + b"\n" + b'{"seq":601}'
    folder = rewritten(tmp_path, observations=data, track=b'{"time_utc":1}\n\xff\n', aircraft=b"")
    drive, store = projected(folder), scratch()
    staged = adopt(main, store, drive, stamps(folder))
    before = dump(store.folder)
    lines = list(file_lines(folder, "observations"))

    def fails(kind, given, *where, source=OBSERVATIONS, select=lambda line: None, **more):
        with pytest.raises(kind) as caught:
            keep_lines(staged, source, given, part_of=select, **more)
        if where:
            assert refused_at(caught) == (where[0], f"{source.name}.jsonl", where[1])
        assert dump(store.folder) == before

    def with_line(number, **values):
        # A line that breaks a rule of its own cannot be made in the ordinary way.
        line = object.__new__(Line)
        for name, value in {"ord": number, "text": "{}", "raw": None, "ended": True,
                            **values}.items():
            object.__setattr__(line, name, value)
        return [*lines[:number - 1], line, *lines[number:]]

    fails(RuntimeError, stopping(lines, 500))
    fails(RuntimeError, lines, recovered=stopping(['{"a":1}'], 1))
    fails(KeepError, lines[:-1], "bytes", 601)
    fails(KeepError, [*lines, Line(602, "{}")], "bytes", 602)
    fails(KeepError, [*lines[:4], *lines[5:]], "bytes", 5)
    fails(KeepError, [*lines[:4], *lines[3:]], "bytes", 5)
    fails(KeepError, [], "bytes", 1)
    fails(KeepError, [replace(lines[0], text='{"seq":2}'), *lines[1:]], "bytes", None)
    fails(KeepError, [*lines[:-1], replace(lines[-1], ended=True)], "bytes", 601)
    for wrong in (dict(ord=True), dict(ord=1.0), dict(text="[]"), dict(text="no"),
                  dict(text='{"a":\n1}'), dict(text='{"a":"\ud800"}'), dict(text=7),
                  dict(text=None, raw="{}"), dict(text=None, raw=b"\n"), dict(ended=1),
                  dict(text=None, raw=b"{}"), dict(text=None, raw=b"no", ended=False),
                  dict(text='{"a":"' + "x" * (MAX_BODY - 7) + '"}'),
                  dict(text=None, raw=b"x" * (MAX_BODY + 1))):
        fails(KeepError, with_line(1, **wrong), "bytes", 1)
    fails(KeepError, with_line(601, text=None, raw=b"", ended=False), "bytes", 601)
    fails(TypeError, ["{}", *lines[1:]])
    for part in (5, 0, True, "1", 1.0):
        fails(KeepError, lines, "parts", 600, select=lambda line: part if line.ord == 600 else None)
    for wrong in ("[]", "{", "", '{"a":\n1}', '{"a":"\ud800"}', b"{}", None, {},
                  '{"a":"' + "x" * MAX_BODY + '"}'):
        fails(KeepError, lines, "recovery", 603, recovered=['{"a":1}', wrong])
    fails(ValueError, lines, source=LATEST, select=None)
    fails(ValueError, lines, source=replace(OBSERVATIONS))
    fails(ValueError, lines, source="observations")
    fails(ValueError, lines, select=None)
    fails(ValueError, [], source=TRACK)
    fails(KeepError, [], "recovery", 1, source=AIRCRAFT, select=None, recovered=["{}"])

    keep_lines(staged, OBSERVATIONS, iter(lines), part_of=lambda line: None)
    keep_lines(staged, AIRCRAFT, iter(()))
    keep_lines(staged, TRACK, file_lines(folder, "track"))
    assert store.revision(drive.id) == 3
    before = dump(store.folder)
    fails(ValueError, lines)
    fails(ValueError, [], source=AIRCRAFT, select=None)
    assert store.append(drive.id, TRACK, [fix(3.0)]) == 1
    assert [line.ord for line in store.lines(drive.id, TRACK)] == [1, 2, 3]

    longest = b'{"a":"' + b"x" * (MAX_BODY - 8) + b'"}'
    assert len(longest) == MAX_BODY
    folder = rewritten(tmp_path / "long", track=longest + b"\n" + b"x" * MAX_BODY + b"\n")
    staged = adopt(main, scratch(), projected(folder), stamps(folder))
    keep_lines(staged, TRACK, file_lines(folder, "track"), recovered=[longest.decode()])
    assert [len(line.text or line.raw) for line in staged.store.lines(staged.session, TRACK)] == [
        MAX_BODY] * 3


def test_a_file_that_was_absent_is_kept_only_for_its_recovered_rows(tmp_path, main, scratch):
    folder = read_folder(drives.missing_track(tmp_path / "old"))
    staged = adopt(main, scratch(), projected(folder), stamps(folder))
    before = dump(staged.store.folder)
    with pytest.raises(ValueError, match="neither"):
        keep_lines(staged, TRACK, [])
    with pytest.raises(KeepError) as caught:
        keep_lines(staged, TRACK, [Line(1, "{}")], recovered=["{}"])
    assert refused_at(caught) == ("bytes", "track.jsonl", 1)
    assert dump(staged.store.folder) == before
    keep_lines(staged, TRACK, [], recovered=['{"time_utc":1}'])
    assert list(staged.store.lines(staged.session, TRACK)) == [Line(1, '{"time_utc":1}')]
