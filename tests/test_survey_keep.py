"""An old drive folder goes into the survey database whole, byte for byte, or not at all."""
from __future__ import annotations

import json
import os
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict, fields, replace
from hashlib import sha256
from itertools import count, islice
from threading import Lock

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
from src.core.field import streams, survey_keep, survey_rows, surveydb
from src.core.field.drive import DriveWarning
from src.core.field.lines import Line
from src.core.field.observation import Observation
from src.core.field.source import FileKind
from src.core.field.streams import (
    AIRCRAFT,
    ALERTS,
    EVIDENCE,
    MESH_NODES,
    MESH_PACKETS,
    OBSERVATIONS,
    TRACK,
)
from src.core.field.survey_keep import (
    CHECKS,
    CheckResult,
    Difference,
    FileStamp,
    KeepError,
    Mark,
    PartNote,
    Receipt,
    Staged,
    Verified,
    admit_from,
    adopt,
    keep_lines,
    mark,
    receipt,
    receipt_ids,
    refuse,
)
from src.core.field.survey_rows import MAX_BODY, Batch, PartWrite
from src.core.field.surveydb import SurveyReadOnly, open_survey
from src.security import win_acl
from tests import drive_folders as drives
from tests.test_legacy_folder import _snapshot
from tests.test_surveydb_write import (
    LATEST,
    WithoutWal,
    Writer,
    alert,
    ask,
    dump,
    fix,
    make,
    peer,
    plane,
    raw,
)

NOW = 1700001000.0
PAGED = ("observations", "track", "mesh_packets", "alerts", "aircraft", "mesh_nodes")
DAMAGE = Difference("bytes", "track.jsonl", 2, "ab" * 32, None)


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
mixed = pytest.mark.parametrize("journals", [
    ("wal", "wal"), ("rollback", "rollback"), ("wal", "rollback"), ("rollback", "wal")],
    indirect=True)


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


def unmarked(drive):
    """The drive without its next part number, which the store keeps in a column of its own."""
    return replace(drive, next_part=None)


def last_part_removed(tmp_path):
    path = drives.part_removed(tmp_path)
    store = SessionStore(tmp_path)
    last = store.load(path.name).parts[-1]
    store.delete_file(path.name, "parts", last.filename, confirm=True)
    return path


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


def agreed(staged, notes=()):
    """What the comparison gives where every check agrees."""
    return Verified._after_compare(staged, mark(staged), {
        name: CheckResult((), notes if name == "parts" else ()) for name in CHECKS})


def handle(**values):
    """A staged drive that adopt did not make."""
    made = object.__new__(Staged)
    vars(made).update(values)
    return made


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


def reads(store, id):
    """All that the store answers about a drive."""
    kept = {entry.name: (list(store.lines(id, entry)), list(store.rows(id, entry)),
                         store.page(id, entry, 0, 3), store.page(id, entry, 2, 50_000))
            for entry in streams.declared()}
    return store.session(id), store.revision(id), kept, store.check(id)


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


def busy_main(main):
    """A survey whose own numbers are far from those of a fresh store."""
    ids = []
    for _ in range(3):
        ids.append(make(main, state="stopped").id)
        main.flush(Batch(ids[-1], None, rows={ALERTS: [alert("a1"), alert("a2")],
                                              TRACK: [fix(1.0), fix(2.0)]},
                         tables={MESH_NODES: [peer()], AIRCRAFT: [plane()]}))
    return ids


@both
@pytest.mark.parametrize("make_folder", [
    drives.clean_representative, drives.clean_full, drives.part_removed, last_part_removed,
    drives.crash_after_journal, drives.crash_after_part_file, drives.journal_conflict])
def test_adopt_preserves_the_projected_drive(tmp_path, main, scratch, opener, make_folder):
    folder = read_folder(make_folder(tmp_path / "old"))
    drive, files, store = projected(folder), stamps(folder), scratch()

    staged = adopt(main, store, drive, files)

    assert (staged.main, staged.store, staged.session, staged.files) == (
        main, store, drive.id, files)
    assert unmarked(store.session(drive.id)) == unmarked(drive)
    if folder.interrupted:
        assert (drive.origin, drive.state) == ("recovered", "incomplete")
        assert len(drive.warnings) == len(folder.manifest.warnings) + 1
    if make_folder is drives.part_removed:
        assert [part.index for part in drive.parts] == [1, 3]
    if make_folder is last_part_removed:
        assert ([part.index for part in drive.parts], drive.next_index()) == ([1], 4)
    before = dump(store.folder)
    # A number that was given to a removed part is not given again.
    assert ask(store.folder, "SELECT next_part, revision, last_batch, saved_at FROM session") == [
        (drive.next_index(), 0, None, None)]
    assert ask(store.folder, "SELECT DISTINCT held, held_counts FROM part") == [(0, None)]
    assert not any(before[table] for table in (
        "head", "event", "state", "candidate", "damaged_line", "removal", "import_receipt"))
    with pytest.raises(ValueError, match="not empty"):
        adopt(main, store, drive, files)
    assert dump(store.folder) == before
    store.close()
    again = opener(store.folder)
    assert unmarked(again.session(drive.id)) == unmarked(drive) and dump(again.folder) == before


def test_adopt_refuses_what_the_store_cannot_hold(
        tmp_path, main, scratch, opener, monkeypatch):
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
    with monkeypatch.context() as patch:
        other = replace(drive, warnings=(DriveWarning("time", "Late.", NOW, False, False),))
        kept = survey_keep._manifest(other)
        patch.setattr(survey_keep, "_manifest", lambda drive: kept)
        refused("manifest", "session.json")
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
    assert unmarked(store.session(drive.id)) == unmarked(imported)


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
    with pytest.raises(ValueError):
        refuse(main, drive.id, files, (DAMAGE,))
    assert receipt_ids(main) == () and not any(dump(store.folder).values())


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

    class Asked(list):
        """Empty, and so false, until it is first asked."""

        def __call__(self, line):
            self.append(line.ord)
            return 1

    staged, select = adopt(main, scratch(), drive, stamps(folder)), Asked()
    keep_lines(staged, OBSERVATIONS, file_lines(folder, "observations"), part_of=select)
    assert select == [1, 2, 3, 4, 5, 6]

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
def test_failed_input_leaves_no_prefix(tmp_path, main, scratch, monkeypatch):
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
                  dict(raw=b"{}"), dict(text="no", raw=b"other"),
                  dict(text=7, raw=b"other"),
                  dict(text=None, raw="{}"), dict(text=None, raw=b"\n"), dict(ended=1),
                  dict(text=None, raw=b"{}"), dict(text=None, raw=b"no", ended=False),
                  dict(text='{"a":"' + "x" * (MAX_BODY - 7) + '"}'),
                  dict(text=None, raw=b"x" * (MAX_BODY + 1))):
        fails(KeepError, with_line(1, **wrong), "bytes", 1)
    fails(KeepError, with_line(601, text=None, raw=b"", ended=False), "bytes", 601)
    fails(TypeError, ["{}", *lines[1:]])
    with monkeypatch.context() as patch:
        patch.setattr(survey_rows.ReadyRow, "fits", lambda row, number: number != 300)
        fails(KeepError, lines, "pages", None)
    for part in (5, 0, True, "1", 1.0):
        fails(KeepError, lines, "parts", 600, select=lambda line: part if line.ord == 600 else None)
    for wrong in ("[]", "{", "", '{"a":\n1}', '{"a":"\ud800"}', b"{}", None, {},
                  '{"a":"' + "x" * MAX_BODY + '"}'):
        fails(KeepError, lines, "recovery", 603, recovered=['{"a":1}', wrong])
    fails(ValueError, lines, source=LATEST, select=None)
    fails(ValueError, lines, source=replace(OBSERVATIONS))
    fails(ValueError, file_lines(folder, "track"), source=replace(TRACK), select=None)
    fails(ValueError, lines, source="observations")
    fails(ValueError, lines, select=None)
    fails(ValueError, [], source=TRACK)
    fails(KeepError, [], "recovery", 1, source=AIRCRAFT, select=None, recovered=["{}"])

    for wrong in (dict(damaged=1), dict(torn=False), dict(sha256="ab" * 32),
                  dict(size=7, identity=(7, 1, 1))):
        other = adopt(main, scratch(), drive, tuple(
            replace(file, **wrong) if file.name == "observations.jsonl" else file
            for file in staged.files))
        with pytest.raises(KeepError) as caught:
            keep_lines(other, OBSERVATIONS, lines, part_of=lambda line: None)
        assert refused_at(caught) == ("bytes", "observations.jsonl", None)
        assert caught.value.difference.found == sha256(data).hexdigest()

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


def test_a_file_that_was_absent_is_kept_only_for_its_recovered_rows(
        tmp_path, main, scratch, opener):
    folder = read_folder(drives.missing_track(tmp_path / "old"))
    staged = adopt(main, scratch(), projected(folder), stamps(folder))
    before = dump(staged.store.folder)
    with pytest.raises(ValueError, match="neither"):
        keep_lines(staged, TRACK, [])
    with pytest.raises(KeepError) as caught:
        keep_lines(staged, TRACK, [Line(1, "{}")], recovered=["{}"])
    assert refused_at(caught) == ("bytes", "track.jsonl", 1)
    assert dump(staged.store.folder) == before
    main.close()
    for ask_it in (lambda: mark(staged), lambda: keep_lines(staged, TRACK, [], recovered=["{}"])):
        with pytest.raises(OSError, match="did not answer|unavailable"):
            ask_it()
    staged = adopt(opener(main.folder), scratch(), projected(folder), stamps(folder))
    keep_lines(staged, TRACK, [], recovered=['{"time_utc":1}'])
    assert list(staged.store.lines(staged.session, TRACK)) == [Line(1, '{"time_utc":1}')]


@mixed
@pytest.mark.parametrize("make_folder", [
    drives.torn_whole, drives.part_removed, last_part_removed, drives.board_totals])
def test_an_admitted_drive_answers_as_its_copy_did(
        tmp_path, main, scratch, opener, journals, make_folder):
    others = busy_main(main)
    folder = read_folder(make_folder(tmp_path / "old"))
    staged = staged_folder(main, scratch(), folder)
    if journals[1] == "wal":
        # What was kept last is not in the database file itself yet.
        assert (staged.store.folder / "survey" / "survey.db-wal").stat().st_size
    before, untouched = reads(staged.store, staged.session), [reads(main, id) for id in others]
    notes = (PartNote("missing_match", 1), PartNote("unassigned", None, 5))
    verified = agreed(staged, notes)

    drive = admit_from(main, verified)

    assert unmarked(drive) == unmarked(projected(folder))
    assert ask(main.folder, "SELECT next_part FROM session WHERE id = ?", drive.id) == [
        (projected(folder).next_index(),)]
    for _ in range(2):
        assert reads(main, drive.id) == before
        assert [reads(main, id) for id in others] == untouched
        kept = receipt(main, drive.id)
        assert (kept.state, kept.revision, kept.notes, kept.differences, kept.checked_at) == (
            "admitted", main.revision(drive.id), notes, (), None)
        assert kept.files == stamps(folder) and kept.folder == kept.session == drive.id
        with main._moment() as db:
            assert survey_keep._fingerprint(db, staged) == verified.mark
        main.close()
        main = opener(main.folder)


def test_only_the_compared_copy_can_enter(tmp_path, main, scratch, opener, monkeypatch):
    busy_main(main)
    folder = rewritten(
        tmp_path, observations=ODD, alerts=b'{"id":"a"}\n{"id":"b"}\n{"id":"a","n":2}\n\n',
        aircraft=b'{"icao":"A1"}\n{"icao":"B2"}\n', track=b"")
    before = dump(main.folder)
    staged = staged_folder(main, scratch(), folder)
    good = mark(staged)
    assert mark(staged) == good and good.revision == 6

    fine = {name: CheckResult(()) for name in CHECKS}
    at = Difference("map", "folder", None, None, None)
    for results in ({name: fine[name] for name in CHECKS[1:]}, {},
                    {**fine, "other": CheckResult(())}, {**fine, "map": CheckResult((at,))},
                    {**fine, "map": True}, {**fine, "map": None},
                    {**fine, "map": CheckResult((), (PartNote("short", 1),))},
                    {**fine, "parts": CheckResult((), (PartNote("short", None),))},
                    {**fine, "parts": CheckResult((), (PartNote("long", 1),))},
                    {**fine, "parts": CheckResult((), (PartNote("unassigned", None),))},
                    {**fine, "parts": CheckResult((), (PartNote("unassigned", 1, 1),))},
                    {**fine, "parts": CheckResult((), (PartNote("short", 1, 0),))}):
        with pytest.raises(ValueError):
            Verified._after_compare(staged, good, results)
    for wrong in ((staged.session, good), (staged, good.sha256), (None, None)):
        with pytest.raises(TypeError):
            Verified._after_compare(*wrong, fine)
    for made in (lambda: Staged(), lambda: Verified(), lambda: Staged(
            main, staged.store, staged.session, staged.files), lambda: replace(staged)):
        with pytest.raises(TypeError):
            made()
    for wrong in (staged, staged.session, None, good):
        with pytest.raises(TypeError):
            admit_from(main, wrong)
    # Nothing but a comparison gives a verified drive.
    makers = {name for name in dir(Verified) if name not in dir(object)
              and isinstance(getattr(Verified, name), type(Verified._after_compare))}
    assert makers == {"_after_compare"}
    with pytest.raises(TypeError):
        mark(agreed(staged))
    with pytest.raises(ValueError, match="another survey"):
        admit_from(opener(tmp_path / "second"), agreed(staged))
    assert dump(main.folder) == before

    def stale(verified):
        with pytest.raises(KeepError) as caught:
            admit_from(main, verified)
        assert refused_at(caught) == ("untouched", "folder", None)
        assert dump(main.folder) == before

    stale(Verified._after_compare(staged, Mark(good.revision, "ab" * 32), fine))
    stale(Verified._after_compare(staged, replace(good, revision=5), fine))
    stream = "(SELECT n FROM stream WHERE name = '{}')".format
    changes = (
        "UPDATE session SET revision = revision + 1",
        "UPDATE session SET name = 'other'",
        "UPDATE session SET next_part = 9",
        "UPDATE session SET last_batch = '0 t'",
        "UPDATE part SET sha256 = NULL WHERE idx = 1",
        "UPDATE part SET held = 1 WHERE idx = 1",
        "UPDATE event SET body = body || ' ' WHERE ord = 3",
        "UPDATE event SET body = 'x' WHERE ord = 3",
        "UPDATE event SET heard = '{}' WHERE ord = 3",
        "UPDATE event SET part = NULL WHERE ord = 1",
        "UPDATE event SET at = 6 WHERE ord = 1",
        "UPDATE event SET ord = 50 WHERE ord = 7",
        f"DELETE FROM event WHERE ord = 7 AND stream = {stream('observations')}",
        f"UPDATE state SET ref = (SELECT id FROM event WHERE stream = {stream('alerts')}"
        " AND ord = 1) WHERE key = '\"a\"'",
        "UPDATE state SET pos = 9 WHERE key = '\"B2\"'",
        "UPDATE state SET body = '{\"icao\":\"A1\"}' WHERE key = '\"B2\"'",
        "UPDATE damaged_line SET raw = CAST(raw AS TEXT) WHERE ord = 2",
        "UPDATE damaged_line SET ended = 0 WHERE ord = 2",
        f"UPDATE head SET last_ord = 1 WHERE stream = {stream('track')}",
        f"DELETE FROM head WHERE stream = {stream('track')}",
        "UPDATE stream SET shape = 'state' WHERE name = 'track'",
        "INSERT INTO removal (session, kind, at, open) VALUES ('x', 'removed', 1, 0)",
        "INSERT INTO import_receipt VALUES ('x', 'x', 'refused', 1, NULL, '', NULL, NULL)",
        "INSERT INTO session (id, name, origin, state, started_at, row_policy, app_version,"
        " manifest) VALUES ('x', '', 'live', 'stopped', 1, 'full', '', '{}')",
        "INSERT INTO candidate (session, stream, part, key, slot, rank, at, body)"
        " VALUES (1, 1, 1, 'k', 0, 1, 1, '{}')")
    for change in changes:
        staged = staged_folder(main, scratch(), folder)
        assert mark(staged) == good
        verified = agreed(staged)
        tamper(staged.store.folder, change)
        stale(verified)
    # A copy that was wrong before it was compared holds columns that its lines do not give.
    tamper(staged.store.folder, "DELETE FROM candidate")
    assert mark(staged) == good
    tamper(staged.store.folder, "UPDATE event SET at = 6 WHERE ord = 1")
    assert mark(staged) != good
    stale(agreed(staged))
    # Nor does a comparison that was wrong let in two lines of one number, or a missing one.
    for change in (
            "INSERT INTO damaged_line SELECT session, stream, ord, X'3F', 1 FROM event"
            f" WHERE ord = 1 AND stream = {stream('observations')}",
            f"DELETE FROM damaged_line WHERE ord = 2 AND stream = {stream('observations')}",
            f"DELETE FROM event WHERE ord = 1 AND stream = {stream('observations')}"):
        staged = staged_folder(main, scratch(), folder)
        tamper(staged.store.folder, change)
        stale(agreed(staged))
    # A changed list of files is another copy.
    staged = staged_folder(main, scratch(), folder)
    other = handle(**{**vars(staged), "files": (
        *staged.files, replace(staged.files[-1], name="z.bin", lines=0, damaged=0, torn=False))})
    stale(Verified._after_compare(other, good, fine))
    with pytest.raises(FileNotFoundError, match="unknown session"):
        admit_from(main, agreed(staged) and Verified._after_compare(
            handle(**{**vars(staged), "session": "20200101-000000"}), good, fine))
    assert dump(main.folder) == before

    class Corrupting(Writer):
        def executemany(self, sql, rows):
            if self.table in sql and self.table == "INTO event":
                rows = [(*row[:11], row[11].replace("unknown", "unknowm"), row[12]) for row in rows]
            elif self.table in sql:
                rows = [(*row[:3], row[3][::-1], row[4]) for row in rows]
            return super().executemany(sql, rows)

    verified = agreed(staged)
    for Corrupting.table in ("INTO event", "INTO damaged_line"):
        main.rename(next(iter(before["session"]))[1], "Harbour")
        before = dump(main.folder)
        main._writer = Corrupting(main._writer)
        stale(verified)
    staged.store.close()
    with pytest.raises(OSError):
        admit_from(main, verified)
    for ask_it in (lambda: mark(staged),
                   lambda: keep_lines(staged, TRACK, [], recovered=["{}"])):
        with pytest.raises(OSError):
            ask_it()
    assert dump(main.folder) == before
    assert admit_from(main, agreed(staged_folder(main, scratch(), folder))).id == folder.manifest.id


def test_a_mark_covers_every_kept_column(tmp_path, main, scratch):
    place = b'{"kind":"wifi","address":"AA:BB:CC:00:00:01","lat":1,"lon":2,"heard_at":5}\n'
    folder = rewritten(
        tmp_path, observations=place, track=b"bad\n", alerts=b'{"id":"a"}\n{"id":"b"}\n',
        aircraft=b'{"icao":"A1","position_valid":true,"lat":1,"lon":2,"pos_time":3}\n')
    staged = staged_folder(main, scratch(), folder)
    good, seen = mark(staged), 0
    tamper(staged.store.folder, "UPDATE session SET revision = revision")
    track = "stream = (SELECT n FROM stream WHERE name = 'track')"
    with closing(raw(staged.store.folder)) as db:
        db.execute("PRAGMA foreign_keys = OFF")
        db.execute("PRAGMA ignore_check_constraints = ON")
        for table, row in (("session", "1"), ("stream", "name = 'track'"), ("part", "idx = 1"),
                           ("head", track), ("event", "cell IS NOT NULL"), ("damaged_line", track),
                           ("state", "cell IS NOT NULL"), ("state", "key = '\"a\"'")):
            rows = db.execute(f"SELECT * FROM {table}").fetchall()
            for _, name, kind, *_ in db.execute(f"PRAGMA table_info({table})").fetchall():
                # What the mark is asked by, and the numbers a database gives its own rows.
                if name in ("n", "id", "session", "stream"):
                    continue
                (old,), = db.execute(f"SELECT {name} FROM {table} WHERE {row}").fetchall()
                if isinstance(old, (str, bytes)):
                    # Of the same type and length, so that the value itself has to count.
                    other = "~" if isinstance(old, str) else b"~"
                    new = old[::-1] if old[::-1] != old else old[:-1] + other
                else:
                    new = "x" if kind == "TEXT" else (old or 0) + 7
                db.execute(f"UPDATE {table} SET {name} = ? WHERE {row}", (new,))
                assert mark(staged) != good, (table, name)
                db.execute(f"DELETE FROM {table}")
                db.executemany(
                    f"INSERT INTO {table} VALUES ({', '.join('?' * len(rows[0]))})", rows)
                assert mark(staged) == good, (table, name)
                seen += 1
    assert seen > 45


class Rows:
    def __init__(self, cursor, step):
        self._cursor, self._step = cursor, step

    def __iter__(self):
        return self

    def __next__(self):
        self._step()
        return next(self._cursor)

    def fetchone(self):
        return next(self, None)

    def fetchall(self):
        return list(self)


class Reader(Writer):
    """A reading connection that can fail at each statement and at each row."""

    def execute(self, sql, *args):
        if sql == "ROLLBACK":
            return self._connection.execute(sql)
        return Rows(super().execute(sql, *args), self._next)


def watched_reader(store, refuse=0):
    store.sessions()
    reader = store._mine.reader
    connection = getattr(reader.connection, "_connection", reader.connection)
    reader.connection = Reader(connection, refuse)
    return reader.connection


@mixed
def test_admission_and_receipt_are_one_commit(tmp_path, main, scratch):
    busy_main(main)
    folder = rewritten(tmp_path, observations=b'{"seq":1}\n\n{"seq":3}\n',
                       alerts=b'{"id":"a"}\n{"id":"a","n":2}\n', aircraft=b'{"icao":"A1"}\n',
                       mesh_packets=b"", track=b"", mesh_nodes=b"")
    verified = agreed(staged_folder(main, scratch(), folder))
    store, id = verified.staged.store, folder.manifest.id
    refuse(main, id, stamps(folder), (DAMAGE,))
    before, copied = dump(main.folder), dump(store.folder)
    earlier = receipt(main, id)

    def fails(at):
        with pytest.raises(OSError, match="disk I/O error"):
            admit_from(main, verified)
        assert (dump(main.folder), dump(store.folder)) == (before, copied), at

    def writing(refuse=0):
        if main._writer is None:
            main._writer, _ = main._open_writer("rw")
        main._writer = Writer(main._writer, refuse)
        return main._writer

    # How much is read of the copy is known from a try that fails in the survey's last step.
    reader = watched_reader(store)
    writer = writing()
    execute = writer.execute

    def refusing(sql, *args):
        if sql == "COMMIT":
            raise sqlite3.OperationalError("disk I/O error")
        return execute(sql, *args)

    writer.execute = refusing
    fails("commit")
    assert reader.count > 60
    for step in range(1, reader.count + 1):
        watched_reader(store, step)
        fails(f"read {step}")
    for step in count(1):
        writing(step)
        try:
            drive = admit_from(main, verified)
            break
        except OSError as exc:
            assert "disk I/O error" in str(exc)
            assert (dump(main.folder), dump(store.folder)) == (before, copied), step
            assert receipt(main, id) == earlier
    assert step > 40 and main._writer.count == step - 1
    main._writer = main._writer._connection

    after = dump(main.folder)
    assert reads(main, id) == reads(store, id)
    kept = receipt(main, id)
    assert (kept.state, kept.revision) == ("admitted", main.revision(id)) and drive.id == id
    with pytest.raises(FileExistsError):
        admit_from(main, verified)
    assert dump(main.folder) == after


NOTES = (PartNote("missing_match", 1), PartNote("missing_mismatch", 2),
         PartNote("missing_unknown", 3), PartNote("short", 4, 12), PartNote("unassigned", None, 7))


@both
def test_receipt_lifecycle(tmp_path, main, scratch, opener, monkeypatch):
    now = [NOW]
    monkeypatch.setattr(survey_keep.time, "time", lambda: now[0])
    path = drives.crash_after_journal(tmp_path / "old")
    (path / "uploads" / "Ä b").mkdir(parents=True)
    (path / "uploads" / "Ä b" / "Walk.CSV").write_bytes(b"x")
    folder = read_folder(path)
    id, files = folder.manifest.id, stamps(folder)
    assert "uploads/Ä b/Walk.CSV" in [file.name for file in files]
    assert receipt(main, id) is None and receipt_ids(main) == ()

    pending = Difference("map", "pending", None, None, None)
    first = refuse(main, id, files, (pending,))
    assert first == Receipt(id, id, "refused", NOW, None, files, (pending,), (), None)
    assert receipt(main, id) == first
    now[0] += 5
    many = (pending, DAMAGE, Difference("parts", "part-0", 1, None, "CD" * 32),
            Difference("exports", "geojson", None, None, None),
            Difference("untouched", f"file-{len(files)}", None, None, None),
            Difference("manifest", "session.json", None, None, None),
            Difference("recovery", "journal.json", 3, None, None))
    second = refuse(main, id, files, many, notes=NOTES)
    before = dump(main.folder)
    assert receipt(main, id) == second and second.imported_at == NOW + 5
    assert (second.differences, second.notes) == (many, NOTES)
    row, = before["import_receipt"]
    assert row[:5] == (id, id, "refused", NOW + 5, None)
    assert list(json.loads(row[5])) == ["inventory", "notes"]
    assert json.loads(row[6])[1] == dict(check="bytes", file="track.jsonl", line=2,
                                         expected="ab" * 32, found=None)
    assert not before["session"]

    at = Difference("bytes", "track.jsonl", 2, None, None)
    for wrong in (replace(at, check="other"), replace(at, file="uploads/x"), replace(at, file=""),
                  replace(at, file="part-01"), replace(at, file="part--1"),
                  replace(at, file="file-0"), replace(at, file=f"file-{len(files) + 1}"),
                  replace(at, file="latest_alerts.jsonl"), replace(at, file=str(path)),
                  replace(at, line=0), replace(at, line=True),
                  replace(at, line="2"), replace(at, expected="a name"), replace(at, found="ab"),
                  replace(pending, line=1), replace(pending, found="ab" * 32)):
        with pytest.raises(ValueError):
            refuse(main, id, files, (wrong,))
    for wrong in ((), (replace(at, file="part-1"), None), [at]):
        with pytest.raises((TypeError, ValueError)):
            refuse(main, id, files, wrong)
    for wrong in ("other", "20200101", "20201301-000000", "../20200101-000000"):
        with pytest.raises(ValueError):
            refuse(main, wrong, files, (at,))
    with pytest.raises(TypeError):
        receipt(main, 7)
    main._writer = Writer(main._writer or main._open_writer("rw")[0], 4)
    with pytest.raises(OSError):
        refuse(main, id, files, (at,))
    assert dump(main.folder) == before

    now[0] += 5
    verified = agreed(staged_folder(main, scratch(), folder), NOTES)
    drive = admit_from(main, verified)
    admitted = receipt(main, id)
    assert admitted == Receipt(id, id, "admitted", NOW + 10, None, files, (), NOTES,
                               verified.mark.revision)
    assert admitted.revision == main.revision(id)
    main.rename(id, "Pier")
    assert receipt(main, id) == admitted and main.revision(id) == admitted.revision + 1
    after = dump(main.folder)
    for again in (lambda: refuse(main, id, files, (at,)), lambda: admit_from(main, verified)):
        with pytest.raises(FileExistsError):
            again()
    assert dump(main.folder) == after and main.session(id) == replace(drive, name="Pier")

    # The states that a later removal writes, and a check that is made after the drive came in.
    text = json.dumps(dict(inventory=[], notes=[]))
    kept = json.loads(ask(main.folder, "SELECT files FROM import_receipt")[0][0])
    seeded = {"20200101-000000": "returned", "20190101-000000": "retired"}
    for old, state in seeded.items():
        tamper(main.folder, "INSERT INTO import_receipt VALUES (?, ?, ?, 1, 2, ?, NULL, 3)",
               old, old, state, json.dumps(kept))
    tamper(main.folder, "INSERT INTO removal (session, kind, at, open) VALUES (?, 'removed', 1, 0)",
           "20180101-000000")
    live = make(main).id
    assert receipt_ids(main) == tuple(sorted([*seeded, id]))
    before = dump(main.folder)
    for old in (*seeded, "20180101-000000", live):
        with pytest.raises(FileExistsError):
            refuse(main, old, files, (at,))
    for old, state in seeded.items():
        assert (receipt(main, old).state, receipt(main, old).checked_at) == (state, 2.0)
        path = drives.clean_full(tmp_path / state)
        manifest = replace(projected(read_folder(path)), id=old)
        staged = adopt(main, scratch(), manifest, files)
        with pytest.raises(FileExistsError):
            admit_from(main, agreed(staged))
    assert dump(main.folder) == before
    tamper(main.folder, "UPDATE import_receipt SET checked_at = 9, difference = ?"
                        " WHERE session = ?", json.dumps([asdict(at)]), id)
    assert receipt(main, id) == replace(admitted, checked_at=9.0, differences=(at,))

    good = json.dumps(kept)
    for column, value in (
            ("difference", ""), ("difference", json.dumps([asdict(pending)])),
            ("files", "{"), ("files", "[]"), ("files", text), ("files", "[" * 100_000),
            ("files", good.replace('"torn"', '"worn"', 1)), ("files", good.replace("Walk", "../W")),
            ("difference", "{}"), ("difference", "null"), ("difference", '[{"check":"bytes"}]'),
            ("files", good.replace(json.dumps(kept["notes"]), "{}")),
            ("folder", "../x"), ("revision", None), ("revision", "x"), ("imported_at", -1),
            ("checked_at", None)):
        kept_value = ask(main.folder, f"SELECT {column} FROM import_receipt WHERE session = ?", id)
        tamper(main.folder, f"UPDATE import_receipt SET {column} = ? WHERE session = ?", value, id)
        with pytest.raises(OSError, match="cannot be read") as caught:
            receipt(main, id)
        assert "Walk" not in str(caught.value) and caught.value.__suppress_context__
        tamper(main.folder, f"UPDATE import_receipt SET {column} = ? WHERE session = ?",
               *kept_value[0], id)
    main.close()
    assert receipt(opener(main.folder), id).differences == (at,)


def test_read_only_and_private_stores(tmp_path, main, scratch, opener, caplog):
    secret = b'{"id":"SECRET KEY","body":"SECRET ROW"}\n'
    whole = rewritten(tmp_path / "SECRET PATH", evidence=secret)
    spoiled = rewritten(tmp_path / "raw", evidence=b"SECRET ROW")
    empty = rewritten(tmp_path / "empty", evidence=b"")
    files = stamps(whole)
    refuse(main, whole.manifest.id, files, (DAMAGE,))
    second = opener(main.folder)
    assert second.opened.read_only
    assert receipt_ids(second) == (whole.manifest.id,)
    assert receipt(second, whole.manifest.id) == receipt(main, whole.manifest.id)
    before, said = dump(main.folder), []

    def refused(kind, ask_it):
        with pytest.raises(kind) as caught:
            ask_it()
        error = caught.value
        while error is not None:
            said.append(repr(error) + repr(getattr(error, "difference", "")))
            error = error.__cause__
        assert dump(main.folder) == before

    refused(SurveyReadOnly, lambda: refuse(second, whole.manifest.id, files, (DAMAGE,)))
    refused(SurveyReadOnly, lambda: admit_from(second, agreed(
        staged_folder(second, scratch(), whole))))
    alone = opener(tmp_path / "bare")
    alone.close()
    assert receipt_ids(opener(tmp_path / "bare")) == ()

    def exposed(store):
        store.opened = replace(store.opened, private=False)

    for folder in (whole, spoiled):
        for side in ("main", "store"):
            store = scratch()
            staged = adopt(main, store, projected(folder), stamps(folder))
            kept = main.opened, dump(store.folder)
            exposed(main if side == "main" else store)
            refused(PermissionError, lambda: keep_lines(
                staged, EVIDENCE, file_lines(folder, "evidence")))
            assert dump(store.folder) == kept[1]
            main.opened = kept[0]
        verified = agreed(staged_folder(main, scratch(), folder))
        exposed(main)
        refused(PermissionError, lambda: admit_from(main, verified))
        main.opened = kept[0]
    odd = rewritten(tmp_path / "odd", aircraft=b'{"icao":"SECRET KEY"}\n{"icao":"SECRET KEY"}\n')
    refused(KeepError, lambda: staged_folder(main, scratch(), odd))
    staged = adopt(main, scratch(), projected(whole), files)
    refused(KeepError, lambda: keep_lines(staged, EVIDENCE, [Line(1, None, b"SECRET ROW")]))
    refused(KeepError, lambda: keep_lines(staged, TRACK, file_lines(whole, "track"),
                                          recovered=["SECRET ROW"]))
    verified = agreed(staged_folder(main, scratch(), whole))
    tamper(verified.staged.store.folder, "UPDATE event SET body = '{\"id\":\"SECRET KEY\"}'"
                                         " WHERE body LIKE '%SECRET%'")
    refused(KeepError, lambda: admit_from(main, verified))
    assert said and "SECRET" not in "".join(said) + caplog.text
    # An empty file tells nothing of anyone.
    exposed(main)
    assert admit_from(main, agreed(staged_folder(main, scratch(), empty))).id == empty.manifest.id


@both
def test_a_drive_is_read_back_with_the_number_of_its_next_part(tmp_path, main, scratch):
    folder = read_folder(last_part_removed(tmp_path / "old"))
    drive = admit_from(main, agreed(staged_folder(main, scratch(), folder)))
    id = drive.id

    assert [part.index for part in drive.parts] == [1] and drive.next_index() == 4
    assert main.session(id) == drive and main.sessions() == [drive]
    renamed = main.rename(id, "Pier")
    assert renamed == replace(drive, name="Pier") == main.session(id)
    # It is the number the store takes for a part, and no other.
    with pytest.raises(ValueError, match="or the next"):
        main.flush(Batch(id, None, parts=[PartWrite(2, created_at=1.0)]))
    kept = main.flush(Batch(id, None, parts=[PartWrite(drive.next_index(), created_at=1.0)]))
    assert [part.index for part in kept.session.parts] == [1, 4]
    assert kept.session.next_index() == 5 and main.session(id) == kept.session

    new = make(main)
    assert new.next_index() == 1 and main.session(new.id) == new


class ShortLock:
    """A lock that says so where its own thread would wait for it for ever."""

    def __init__(self):
        self._lock = Lock()

    def __enter__(self):
        assert self._lock.acquire(timeout=1), "the thread waits for itself"

    def __exit__(self, *_):
        self._lock.release()


@both
def test_a_question_inside_another_is_an_error_and_not_a_wait(
        tmp_path, opener, monkeypatch):
    monkeypatch.setattr(surveydb, "Lock", ShortLock)
    store, other = opener(tmp_path / "drive"), opener(tmp_path / "other")
    id = make(store).id
    before = dump(store.folder)
    def again(door):
        with door():
            pass

    reads = (lambda: store.session(id), store.sessions, lambda: store.revision(id),
             lambda: list(store.lines(id, TRACK)), lambda: receipt_ids(store), store.close)
    writes = (lambda: store.rename(id, "Pier"), lambda: store.append(id, TRACK, [fix(1.0)]),
              lambda: again(store._write), lambda: again(store._transaction), store.close)
    with ThreadPoolExecutor(1) as another:
        for outer, inner in ((store._read, reads), (store._moment, reads), (store._write, writes),
                             (store._transaction, writes)):
            for ask_it in inner:
                with pytest.raises(RuntimeError, match="this thread is already"):
                    with outer() as db:
                        if inner is writes:
                            db.execute("UPDATE session SET revision = 9")
                        ask_it()
                assert dump(store.folder) == before
            # Another thread and another store may be asked meanwhile, and this one after.
            with outer():
                assert another.submit(store.session, id).result(5).id == id
                assert other.sessions() == []
            assert store.session(id).id == id
    assert store.rename(id, "Pier").name == "Pier"

    folder = rewritten(tmp_path, observations=b'{"seq":1}\n')
    staged = adopt(store, other, projected(folder), stamps(folder))
    before = dump(other.folder)
    with pytest.raises(RuntimeError, match="this thread is already"):
        keep_lines(staged, OBSERVATIONS, file_lines(folder, "observations"),
                   part_of=lambda line: other.close())
    assert dump(other.folder) == before
    keep_lines(staged, OBSERVATIONS, file_lines(folder, "observations"), part_of=lambda line: None)
    store.close()
    with pytest.raises(OSError):
        store.session(id)


def test_no_statement_here_can_replace_a_kept_row():
    with open(survey_keep.__file__, encoding="utf-8") as file:
        source = " ".join(file.read().upper().replace('"', " ").split())
    for words in ("OR REPLACE", "REPLACE INTO", "OR IGNORE", "INTO EVENT", "INTO STATE"):
        assert words not in source
    assert set(re.findall(r"INSERT INTO (\S+)", source)) == {"{TABLE}"}
    assert len(set(CHECKS)) == len(CHECKS) == 13
