import json
from dataclasses import replace
from hashlib import sha256
from threading import Thread
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core import install
from src.core.drive.store import SessionStore, build
from src.core.field import files
from src.core.field.codec import Page
from src.core.field.drive import DrivePart
from src.core.field.source import FileKind


@pytest.mark.parametrize(("data", "changes"), [
    pytest.param(b"{}\n", {"bytes": 2}, id="size"),
    pytest.param(b"{}\n", {"sha256": "0" * 64}, id="digest"),
    pytest.param(b"{}\n", {"rows": 2}, id="count"),
    pytest.param(b"{}", {}, id="torn"),
    pytest.param(b"[]\n", {}, id="invalid"),
    pytest.param(b"{}\n", {"kind": FileKind.WIGLE}, id="kind"),
    pytest.param(b"{}\n", {"state": "incomplete"}, id="state"),
    pytest.param(b"{}\n", {"filename": "part-00002.jsonl"}, id="filename"),
])
def test_part_rows_requires_a_whole_recorder_part(tmp_path, data, changes):
    store = SessionStore(tmp_path)
    session = store.create("live", "Walk")
    entry = DrivePart(1, "part-00001.jsonl", FileKind.CC_JSON, 1, len(data),
                      sha256(data).hexdigest(), "complete", 10)
    part = replace(entry, **changes)
    (store.session_dir(session.id) / part.filename).write_bytes(data)
    store.save(replace(session, state="stopped", parts=(part,)))
    with pytest.raises(ValueError, match=r"^Incomplete drive part\.$"):
        store.part_rows(session.id, part)


def test_cursor_counts_a_torn_line_once_and_resumes(tmp_path):
    store = SessionStore(tmp_path)
    session = store.create("live", "Walk")
    rows = [{"seq": 10}, {"seq": 20}]
    assert store.append(session.id, "observations", rows) == 2
    path = tmp_path / "sessions" / session.id / "observations.jsonl"
    files.append_bytes(path, b'{"name":"\xe2\x82')

    first = store.read(session.id, "observations", 0, 1)
    assert first == Page([rows[0]], 1, 0)
    tail = store.read(session.id, "observations", first.next_cursor, 10)
    assert tail == Page([rows[1]], 3, 1)

    store.append(session.id, "observations", [{"seq": 30}])
    assert store.read(session.id, "observations", tail.next_cursor, 10) == Page([{"seq": 30}], 4, 0)


def test_snapshot_replaces_every_row(tmp_path):
    store = SessionStore(tmp_path)
    session = store.create("live", "Track")
    rows = [{"icao": "aaaaaa"}, {"icao": "bbbbbb"}]
    assert store.write_snapshot(session.id, "aircraft", rows) == 2
    latest = [{"icao": "bbbbbb", "count": 2}]
    assert store.write_snapshot(session.id, "aircraft", latest) == 1
    assert store.read(session.id, "aircraft", 0, 10) == Page(latest, 1, 0)
    assert store.write_snapshot(session.id, "aircraft", []) == 0
    assert store.read(session.id, "aircraft", 0, 10) == Page([], 0, 0)


def test_import_is_listed_only_after_completion(tmp_path):
    store = SessionStore(tmp_path)
    session = store.create("import", "Library")
    assert store.list() == []
    data = b"\x00\xff\r\n"
    source = store.add_original(session.id, "walk.wav", data)
    assert source.sha256 == sha256(data).hexdigest()
    assert source.bytes == len(data)
    with pytest.raises(FileExistsError):
        store.add_original(session.id, "walk.wav", b"other")
    store.write_export(session.id, "walk.wav", b"export")
    folder = tmp_path / "sessions" / session.id
    assert (folder / "originals" / source.name).read_bytes() == data
    assert (folder / "exports" / source.name).read_bytes() == b"export"

    saved = replace(session, files=(source,), state="stopped", stopped_at=session.started_at)
    store.save(saved)
    reopened = SessionStore(tmp_path)
    assert reopened.load(session.id) == saved
    assert reopened.list() == [saved]
    assert reopened.open_incomplete() == []


def test_rejects_paths_and_stream_mixups(tmp_path):
    store = SessionStore(tmp_path)
    session = store.create("live", "Walk")
    with pytest.raises(ValueError):
        store.load("../sessions")
    with pytest.raises(ValueError):
        store.add_original(session.id, r"..\session.json", b"")
    with pytest.raises(ValueError):
        store.write_export(session.id, "../session.json", b"")
    with pytest.raises(ValueError):
        store.append(session.id, "aircraft", [{}])
    with pytest.raises(ValueError):
        store.write_snapshot(session.id, "track", [{}])
    assert store.load(session.id) == session


def test_interrupted_session_and_confirmed_removal(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "drive_dir", lambda: tmp_path)
    remove = Mock()
    monkeypatch.setattr(files, "remove_tree", remove)
    store = build(SimpleNamespace(app_version="1.2"))
    session = store.create("live", "Walk")
    assert session.app_version == "1.2"
    store.save(replace(session, state="running"))
    assert SessionStore(tmp_path).open_incomplete() == [session.id]
    with pytest.raises(ValueError):
        store.delete(session.id)
    remove.assert_not_called()
    store.delete(session.id, confirm=True)
    folder = tmp_path / "sessions" / session.id
    assert [call.args[0] for call in remove.call_args_list] == [folder / "exports", folder / "originals", folder]


def test_a_held_folder_is_no_drive_until_it_is_published(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr("src.core.drive.store.time.time", lambda: 1700000000)
    store = SessionStore(tmp_path)
    other = SessionStore(tmp_path)
    session = store.hold("live", "Walk")
    key = session.id
    spare = other.hold("live", "Walk")
    assert spare.id != key
    store.release(spare.id)
    assert not other.folder(spare.id).exists()
    for reader in (store, other):
        assert reader.list() == reader.open_incomplete() == []
        for operation, args, kwargs in (
            (reader.load, (key,), {}),
            (reader.save, (session,), {}),
            (reader.append, (key, "track", [{}]), {}),
            (reader.read, (key, "track", 0, 1), {}),
            (reader.write_snapshot, (key, "aircraft", [{}]), {}),
            (reader.add_original, (key, "sample.txt", b"data"), {}),
            (reader.write_export, (key, "sample.txt", b"data"), {}),
            (reader.delete, (key,), {"confirm": True}),
        ):
            with pytest.raises(FileNotFoundError):
                operation(*args, **kwargs)
    store.publish(session)
    manifest = store.folder(key) / "session.json"
    data = manifest.read_bytes()
    other.publish(session)
    assert manifest.read_bytes() == data
    assert store.load(key) == other.load(key) == session
    for name in ("note.txt", "exports/note.txt"):
        held = store.hold("live", "Walk")
        note = store.folder(held.id) / name
        note.write_bytes(b"keep")
        caplog.clear()
        store.release(held.id)
        assert note.read_bytes() == b"keep"
        assert any(r.levelname == "WARNING" and r.exc_info for r in caplog.records)


NEEDLE = "A4:C1:38:0B:22:7F"


def scan(store, id, stream="observations", needles=(NEEDLE.encode(),)):
    """The lines found and the number of lines passed."""
    lines, found = store.lines_with(id, stream, needles), []
    while True:
        try:
            found.append(next(lines))
        except StopIteration as end:
            return found, end.value


def test_lines_with_gives_each_line_its_place_and_counts_every_line(tmp_path):
    store = SessionStore(tmp_path)
    drive = store.create("live", "Walk")
    path = store.session_dir(drive.id) / "observations.jsonl"
    path.unlink(missing_ok=True)
    assert scan(store, drive.id) == ([], 0)
    upper, lower = {"address": NEEDLE, "seq": 1}, {"address": NEEDLE.lower(), "seq": 5}
    path.write_bytes(b"\n".join([
        json.dumps(upper).encode(), b'{"address":"other"}', b"{damaged",
        b'{"address":"' + NEEDLE.encode() + b'", torn', json.dumps(lower).encode(),
        b'{"address":"' + NEEDLE[:9].encode() + NEEDLE[9:].lower().encode() + b'"}',
        b'["' + NEEDLE.encode() + b'"]', b'{"address":"' + NEEDLE.encode() + b'"}']))
    mixed = {"address": NEEDLE[:9] + NEEDLE[9:].lower()}
    assert scan(store, drive.id) == (
        [(0, upper), (3, None), (4, lower), (5, mixed), (6, None), (7, None)], 8)


def test_lines_with_reads_only_a_shared_stream_for_a_given_text(tmp_path):
    store = SessionStore(tmp_path)
    drive = store.create("live", "Walk")
    for stream in ("evidence", "aircraft", "../session"):
        with pytest.raises(ValueError):
            store.lines_with(drive.id, stream, (b"x",))
    for needles in ((), (b"",), (b"x", b"")):
        with pytest.raises(ValueError):
            store.lines_with(drive.id, "observations", needles)


def test_a_scan_that_stands_open_holds_up_nobody(tmp_path):
    store = SessionStore(tmp_path)
    drive, other = store.create("live", "Walk"), store.create("live", "Second walk")
    store.append(drive.id, "observations", [{"address": NEEDLE}] * 3)
    lines = store.lines_with(drive.id, "observations", (NEEDLE.encode(),))
    assert next(lines)[0] == 0
    written = Thread(target=store.append, args=(other.id, "observations", [{"seq": 1}]))
    written.start()
    written.join(10)
    assert not written.is_alive()
    assert store.read(other.id, "observations", 0, 9).rows == [{"seq": 1}]
    lines.close()


def test_a_drive_removed_during_a_scan_goes_at_the_second_try_at_the_latest(tmp_path):
    store = SessionStore(tmp_path)
    drive = store.create("live", "Walk")
    store.append(drive.id, "observations", [{"address": NEEDLE}] * 3)
    lines = store.lines_with(drive.id, "observations", (NEEDLE.encode(),))
    next(lines)
    try:
        store.delete(drive.id, confirm=True)
    except OSError:
        assert [one.id for one in store.list()] == [drive.id]
        lines.close()
        store.delete(drive.id, confirm=True)
    lines.close()
    assert store.list() == [] and not store.folder(drive.id).exists()
