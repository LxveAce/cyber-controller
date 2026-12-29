import errno
import io
import os
import re
import sqlite3
import stat
from contextlib import closing, contextmanager
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock

import pytest

from src.core.drive import session_files as sf
from src.core.field import files
from src.core.field.source import FileKind, SourceFile
from src.core.field.surveydb import open_survey
from src.security import win_acl

BODY = b"one\r\ntwo\n\x00\x1a"
OTHER = b"One\r\ntwo\n\x00\x1a"
NAME = "notes.csv"
BLOCK = 1024 * 1024
PART = re.compile(r"\.cc-session-[0-9a-f]{64}\.part")
NEAR = ".cc-session-A" + "a" * 63 + ".part"
LOOSE = tuple(sorted(("loose", "save.part", "save.tmp", NEAR, "kept.csv")))


def part(digit):
    return ".cc-session-" + digit * 64 + ".part"


def record(name=NAME, data=BODY):
    return SourceFile(name, FileKind.UNKNOWN, sha256(data).hexdigest(), len(data), "csv",
                      {"label": "test"}, 1700000000.0, "upload", "", 2, 0, ("kept",))


def forbidden(*args, **kwargs):
    pytest.fail("unexpected disk or content access")


def link_if_possible(link, target):
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError):
        return False
    return True


@pytest.fixture
def drive(tmp_path, monkeypatch):
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)
    with closing(open_survey(tmp_path, app_version="2.1.0")) as survey:
        row = survey.create(name="Walk", origin="import", sources=[], row_policy="representative",
                            state="stopped")
        assert not row.files and survey.revision(row.id) == 0
        session = tmp_path / "sessions" / row.id
        originals, exports = session / "originals", session / "exports"
        untouched, links = {}, {}
        for folder in (originals, exports):
            nested = folder / "sub"
            nested.mkdir(parents=True)
            (folder / part("d")).mkdir()
            untouched[nested / part("e")] = b"nested"
            for name in LOOSE:
                untouched[folder / name] = BODY if name == "kept.csv" else name.encode()
            for path in (folder / part("f"), folder / "linked"):
                if link_if_possible(path, folder / "kept.csv"):
                    links[path] = path.readlink()
        for path, data in untouched.items():
            path.write_bytes(data)
        yield survey, row, originals, exports
        for path, expected in untouched.items():
            assert stat.S_ISREG(os.lstat(path).st_mode)
            assert path.read_bytes() == expected
        for path, target in links.items():
            assert path.readlink() == target
        for folder in (originals, exports):
            assert (folder / part("d")).is_dir()


def pending(folder):
    return [p for p in folder.iterdir()
            if PART.fullmatch(p.name) and stat.S_ISREG(os.lstat(p).st_mode)]


class Refusing:
    def __init__(self, connection, step):
        self.connection, self.step = connection, step

    def execute(self, sql, *args):
        if sql.startswith(self.step):
            raise sqlite3.OperationalError("disk I/O error")
        return self.connection.execute(sql, *args)

    def close(self):
        self.connection.close()


def watch_write(patch, final, fault, events):
    sync, promote, lstat, unlink = os.fsync, files.promote, os.lstat, Path.unlink

    @contextmanager
    def opened(path, mode, **kwargs):
        if mode == "xb" and fault == "create":
            raise PermissionError("create")
        if mode == "rb" and fault == "reopen":
            raise PermissionError("reopen")
        with open(path, mode, **kwargs) as stream:
            proxy = Mock(wraps=stream)
            if mode == "xb":
                assert PART.fullmatch(path.name)
                if fault == "partial":
                    proxy.write.side_effect = lambda data: stream.write(data[:2])
                if fault == "flush":
                    proxy.flush.side_effect = OSError("flush")
            else:
                assert mode == "rb"
                events.append("existing" if path == final else "read-back")
                if fault == "short":
                    proxy.read.side_effect = lambda n: stream.read(n)[:-1]
                if fault == "corrupt":
                    proxy.read.side_effect = [OTHER, b""]
            yield proxy

    def file_sync(fd):
        events.append("file sync")
        if fault in ("file sync", "cleanup"):
            raise OSError("file sync")
        sync(fd)

    def promote_once(temp, path):
        events.append("promote")
        assert path == final and temp.parent == path.parent
        if fault == "unsupported":
            raise OSError(errno.ENOTSUP, "unsupported")
        if fault == "linked":
            os.link(temp, path)
            raise PermissionError("unlink")
        promote(temp, path)

    def remove(path, *args, **kw):
        if fault in ("cleanup", "linked") and PART.fullmatch(path.name):
            raise PermissionError("unlink")
        return unlink(path, *args, **kw)

    def folder_sync(folder):
        assert folder == final.parent
        events.append("folder sync")
        if fault == "folder sync":
            raise OSError("folder sync")
        return False

    def inspect(path, *args, **kwargs):
        if path == final:
            events.append("lstat")
            if fault == "final stat":
                raise PermissionError("final stat")
            if fault == "missing final":
                raise FileNotFoundError
            if fault == "short final":
                info = lstat(path)
                return os.stat_result((*info[:6], info.st_size - 1, *info[7:]))
        return lstat(path, *args, **kwargs)

    patch.setattr(sf, "open", opened, raising=False)
    patch.setattr(os, "fsync", file_sync)
    patch.setattr(files, "promote", promote_once)
    patch.setattr(Path, "unlink", remove)
    patch.setattr(files, "sync_folder", folder_sync)
    patch.setattr(os, "lstat", inspect)


@pytest.mark.parametrize("fault", [
    "success", "create", "partial", "flush", "file sync", "cleanup", "reopen", "short",
    "corrupt", "different", "same", "unsupported", "linked", "folder sync", "final stat",
    "missing final", "short final", "UPDATE", "COMMIT", "lost answer", "lost rename",
])
def test_publish_before_attach(drive, tmp_path, monkeypatch, fault):
    survey, row, folder, _ = drive
    final = folder / NAME
    events = []
    if fault in ("different", "same"):
        final.write_bytes(OTHER if fault == "different" else BODY)
        witness = tmp_path / "other name"
        os.link(final, witness)
    attached = fault in ("success", "lost answer", "lost rename")
    if fault == "lost rename":
        survey.attach(row.id, record())
        (folder / part("b")).write_bytes(BODY)
    else:
        with monkeypatch.context() as patch:
            watch_write(patch, final, fault, events)
            if fault in ("success", "same", "UPDATE", "COMMIT", "lost answer"):
                result = sf.publish(folder, NAME, BODY)
            else:
                error = FileExistsError if fault == "different" else OSError
                with pytest.raises(error) as raised:
                    sf.publish(folder, NAME, BODY)
                if fault in ("missing final", "short final"):
                    assert events[-3:] == ["promote", "folder sync", "lstat"]
                    assert "original unavailable after saving" in str(raised.value)
                elif fault not in ("partial", "short", "corrupt", "different"):
                    expected = {"cleanup": "file sync", "linked": "unlink"}.get(fault, fault)
                    assert expected in str(raised.value)
        if fault in ("success", "same", "UPDATE", "COMMIT", "lost answer"):
            disk = final.read_bytes()
            assert disk == BODY
            assert result == sf.Published(len(disk), sha256(disk).hexdigest())
            assert survey.session(row.id) == row
            assert survey.revision(row.id) == 0
            entry = replace(record(), bytes=result.size, sha256=result.sha256)
            if fault in ("UPDATE", "COMMIT"):
                survey._writer = Refusing(survey._writer, fault)
                with pytest.raises(OSError, match="disk I/O error"):
                    survey.attach(row.id, entry)
            elif attached:
                survey.attach(row.id, entry)
        if fault == "success":
            assert events == ["file sync", "read-back", "promote", "folder sync", "lstat"]
        if fault in ("same", "different"):
            assert final.samefile(witness)
            assert events[:3] == ["file sync", "read-back", "promote"]
            if fault == "same":
                assert events[-2:] == ["folder sync", "lstat"]
    survey.close()
    leftover = pending(folder)
    assert len(leftover) == int(fault in ("cleanup", "linked", "lost rename"))
    if fault == "linked":
        assert final.samefile(leftover[0])
    if fault == "lost rename":
        assert not final.exists()
    unlisted = fault in ("same", "different", "UPDATE", "COMMIT", "linked", "folder sync",
                         "final stat", "missing final", "short final")
    expected_names = tuple(sorted((*LOOSE, NAME))) if unlisted else LOOSE
    for attempt in range(2):
        with closing(open_survey(tmp_path, app_version="2.1.0")) as reopened:
            current = reopened.session(row.id)
            assert current == (replace(row, files=(record(),)) if attached else row)
            assert reopened.revision(row.id) == int(attached)
            assert sf.tidy(folder, current.files) == int(
                attempt == 0 and fault in ("cleanup", "linked"))
            assert not pending(folder)
            assert sf.look(folder, current.files) == sf.FolderLook((), (), expected_names)
            if attached:
                assert sf.open_original(folder, current.files[0]) == BODY
            elif unlisted:
                assert final.read_bytes() == (OTHER if fault == "different" else BODY)
            else:
                assert not final.exists()
            if fault == "folder sync":
                assert sf.publish(folder, NAME, BODY) == sf.Published(len(BODY), record().sha256)


@pytest.mark.parametrize("fail", [None, "open", "sync", "EINVAL", "ENOTSUP", "EOPNOTSUPP"])
def test_sync_folder_contract(tmp_path, monkeypatch, fail):
    opened, synced, closed = Mock(return_value=12), Mock(), Mock()
    if fail == "open":
        opened.side_effect = PermissionError(errno.EINVAL, "open")
    elif fail:
        synced.side_effect = OSError(errno.EIO if fail == "sync" else getattr(errno, fail), "sync")
    with monkeypatch.context() as patch:
        patch.setattr(os, "open", opened)
        patch.setattr(os, "fsync", synced)
        patch.setattr(os, "close", closed)
        patch.setattr(files, "_WINDOWS", True)
        assert files.sync_folder(tmp_path) is False
        assert not (opened.called or synced.called or closed.called)
        patch.setattr(files, "_WINDOWS", False)
        if fail in ("open", "sync"):
            with pytest.raises(OSError, match=fail):
                files.sync_folder(tmp_path)
        else:
            assert files.sync_folder(tmp_path) is (fail is None)
    opened.assert_called_once_with(tmp_path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    if fail == "open":
        assert not (synced.called or closed.called)
    else:
        synced.assert_called_once_with(12)
        closed.assert_called_once_with(12)


def test_original_checked_on_every_open(drive, monkeypatch):
    survey, row, folder, _ = drive
    entry = replace(record(), sha256=record().sha256.upper())
    before = survey.attach(row.id, entry)
    final = folder / NAME
    final.write_bytes(BODY)
    assert sf.open_original(folder, entry) == BODY
    final.unlink()
    missing = f"{NAME} is missing from this drive's folder. Its rows are not affected."
    changed = f"{NAME} has changed since it was imported and was not opened."
    for data in (None, BODY[:-1], BODY + b"!", OTHER):
        if data is not None:
            final.write_bytes(data)
        error = sf.SessionFileMissing if data is None else sf.SessionFileChanged
        with monkeypatch.context() as patch:
            if data != OTHER:
                patch.setattr(sf, "open", forbidden, raising=False)
                patch.setattr(io, "open", forbidden)
            with pytest.raises(error) as exc:
                sf.open_original(folder, entry)
        assert str(exc.value) == (missing if data is None else changed)
        assert survey.session(row.id) == before and survey.revision(row.id) == 1
    final.write_bytes(BODY)
    with monkeypatch.context() as patch:
        opened = Mock(side_effect=[io.BytesIO(BODY), io.BytesIO(OTHER)])
        patch.setattr(sf, "open", opened, raising=False)
        assert sf.open_original(folder, entry) == BODY
        opened.assert_called_once()
        opened.side_effect = FileNotFoundError()
        with pytest.raises(sf.SessionFileMissing) as exc:
            sf.open_original(folder, entry)
        assert str(exc.value) == missing
        opened.side_effect = PermissionError("unreadable")
        with pytest.raises(PermissionError, match="unreadable"):
            sf.open_original(folder, entry)
        opened.side_effect = [io.BytesIO(BODY + b"!")]
        with pytest.raises(sf.SessionFileChanged) as exc:
            sf.open_original(folder, entry)
        assert str(exc.value) == changed
    with pytest.raises(sf.SessionFileMissing) as exc:
        sf.open_original(folder / "absent" / "originals", entry)
    assert str(exc.value) == missing
    assert final.read_bytes() == BODY


def test_restore_requires_the_same_bytes(drive, monkeypatch):
    survey, row, folder, _ = drive
    entry = replace(record(), sha256=record().sha256.upper())
    before = survey.attach(row.id, entry)
    final = folder / NAME
    with monkeypatch.context() as patch:
        patch.setattr(sf, "publish", forbidden)
        patch.setattr(sf, "open", forbidden, raising=False)
        for wrong, data in ((entry, OTHER), (replace(entry, bytes=0), BODY)):
            with pytest.raises(ValueError):
                sf.restore(folder, wrong, data)
            assert not final.exists()
    assert sf.restore(folder, entry, BODY) is None
    assert sf.open_original(folder, entry) == BODY
    final.write_bytes(OTHER)
    with pytest.raises(FileExistsError):
        sf.restore(folder, entry, BODY)
    assert final.read_bytes() == OTHER
    assert survey.session(row.id) == before and survey.revision(row.id) == 1


def test_listing_reads_no_bodies(drive, monkeypatch):
    _, _, folder, _ = drive
    (folder / part("b")).write_bytes(BODY)
    (folder / "cut").write_bytes(BODY[:-1])
    (folder / "edited").write_bytes(OTHER)
    (folder / "Z").write_bytes(BODY)
    (folder / "dir").mkdir()
    bad = "../refused"
    listed = tuple(map(record, ("missing", "cut", "edited", "kept.csv", bad, "cut", "dir",
                                "Missing", "missing")))
    absent = folder / "absent" / "originals"
    expected = tuple(sorted((set(LOOSE) - {"kept.csv"}) | {"Z"}))
    assert sf.UNLISTED == "A file here is not in this drive's records."
    with monkeypatch.context() as patch:
        patch.setattr(sf, "open", forbidden, raising=False)
        patch.setattr(io, "open", forbidden)
        patch.setattr(sf.hashlib, "sha256", forbidden)
        assert sf.look(folder, listed) == sf.FolderLook(
            ("missing", "Missing", "missing"), ("cut", bad, "cut", "dir"), expected)
        assert sf.look(absent, listed) == sf.FolderLook(tuple(f.name for f in listed), (), ())
        assert sf.look(folder, [record("KEPT.csv")]) == sf.FolderLook(
            ("KEPT.csv",), (), tuple(sorted((*LOOSE, "cut", "edited", "Z"))))
    assert not absent.exists()
    assert (folder / "edited").read_bytes() == OTHER
    assert (folder / "cut").read_bytes() == BODY[:-1]
    assert (folder / "Z").read_bytes() == BODY
    assert (folder / part("b")).read_bytes() == BODY


def test_listing_ignores_an_unlisted_device_name(tmp_path, monkeypatch):
    folder = tmp_path / "originals"
    device = Path("NUL.csv")
    monkeypatch.setattr(Path, "iterdir", lambda self: iter([device]))
    monkeypatch.setattr(sf, "_info", forbidden)
    monkeypatch.setattr(sf, "open", forbidden, raising=False)
    assert sf.look(folder, []) == sf.FolderLook((), (), ())


def test_full_import_reads_within_bounds(drive, monkeypatch):
    _, _, folder, exports = drive
    data = b"x" * (64 * BLOCK)
    entry = record(data=data)
    counts = []

    @contextmanager
    def bounded(path, mode, **kwargs):
        with open(path, mode, **kwargs) as stream:
            if mode == "xb":
                yield stream
                return
            reads = []
            counts.append(reads)

            def read(size):
                assert 0 < size <= (entry.bytes + 1 if path == folder / NAME else BLOCK)
                chunk = stream.read(size)
                reads.append(len(chunk))
                return chunk

            proxy = Mock(wraps=stream)
            proxy.read.side_effect = read
            yield proxy

    monkeypatch.setattr(sf, "open", bounded, raising=False)
    assert sf.publish(folder, NAME, data) == sf.Published(entry.bytes, entry.sha256)
    assert sf.open_original(folder, entry) == data
    assert sf.derived(exports, NAME, lambda: data, sha256=entry.sha256) == exports / NAME
    assert sf.derived(exports, NAME, forbidden, sha256=entry.sha256) == exports / NAME
    assert [sum(reads) for reads in counts] == [len(data)] * 4
    assert counts[1] == [entry.bytes]
    assert all(len(counts[i]) >= 64 for i in (0, 2, 3))


def test_derived_keeps_the_queued_digest(drive, monkeypatch):
    _, _, _, folder = drive
    final = folder / NAME
    digest = record().sha256.upper()
    make = Mock(return_value=BODY)
    synced = Mock(return_value=False)
    monkeypatch.setattr(files, "sync_folder", synced)
    assert sf.derived(folder, NAME, make) == final
    assert make.call_count == 1 and final.read_bytes() == BODY
    assert sf.derived(folder, NAME, make) == final
    assert sf.derived(folder, NAME, make, sha256=digest) == final
    assert make.call_count == 1
    synced.assert_called_once_with(folder)
    for bad in ("", "x" * 64, digest[:-1], digest + "\n"):
        with pytest.raises(ValueError):
            sf.derived(folder, NAME, make, sha256=bad)
    (folder / "directory").mkdir()
    with pytest.raises(ValueError):
        sf.derived(folder, "directory", make)
    assert make.call_count == 1
    final.write_bytes(OTHER)
    make.side_effect = RuntimeError("build")
    with pytest.raises(RuntimeError, match="build"):
        sf.derived(folder, NAME, make, sha256=digest)
    assert make.call_count == 2 and final.read_bytes() == OTHER
    make.side_effect = None
    make.return_value = OTHER
    with pytest.raises(sf.DerivedDiffers):
        sf.derived(folder, NAME, make, sha256=digest)
    assert make.call_count == 3 and final.read_bytes() == OTHER
    assert not pending(folder)
    make.return_value = BODY
    assert sf.derived(folder, NAME, make, sha256=digest) == final
    assert make.call_count == 4 and final.read_bytes() == BODY
    assert synced.call_count == 2
    assert not pending(folder)


@pytest.mark.parametrize("fault", ["file sync", "corrupt", "replace", "folder sync"])
def test_derived_failure_preserves_a_whole_export(drive, monkeypatch, fault):
    _, _, _, folder = drive
    final = folder / NAME
    final.write_bytes(OTHER)
    events = []
    with monkeypatch.context() as patch:
        watch_write(patch, final, fault, events)
        if fault == "replace":
            patch.setattr(os, "replace", Mock(side_effect=PermissionError("busy")))
        with pytest.raises(OSError):
            sf.derived(folder, NAME, lambda: BODY, sha256=record().sha256)
    assert final.read_bytes() == (BODY if fault == "folder sync" else OTHER)
    assert not pending(folder)


def test_export_rechecks_the_destination_before_replacing_it(drive, monkeypatch):
    _, _, _, folder = drive
    final = folder / NAME

    def build():
        final.mkdir()
        return BODY

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", forbidden)
        with pytest.raises(ValueError, match="expected an export file"):
            sf.derived(folder, NAME, build)
    assert final.is_dir() and not pending(folder)


@pytest.mark.parametrize("name", ["save.part", "x" + part("a")])
def test_tidy_spares_lookalikes_even_if_the_missing_original_matches(tmp_path, monkeypatch, name):
    folder, exports = tmp_path / "originals", tmp_path / "exports"
    for directory in (folder, exports):
        directory.mkdir()
        (directory / name).write_bytes(BODY)
    promote = Mock()
    monkeypatch.setattr(files, "promote", promote)
    assert sf.tidy(folder, [record()]) == 0
    promote.assert_not_called()
    assert not (folder / NAME).exists()
    assert (folder / name).read_bytes() == BODY
    assert sf.tidy(exports) == 0
    assert (exports / name).read_bytes() == BODY


def test_tidy_finishes_or_removes_only_its_own(drive, monkeypatch):
    _, _, folder, exports = drive
    for digit, data in (("0", OTHER), ("1", BODY), ("2", b"too short"), ("3", b"raced")):
        (folder / part(digit)).write_bytes(data)
    (exports / part("4")).write_bytes(BODY)
    listed = (record("kept.csv"), record("../refused"), record("race", b"raced"),
              replace(record(), sha256=record().sha256.upper()))
    sync = Mock(return_value=False)
    promote = files.promote

    def taken(temp, path):
        if path.name == "race":
            path.write_bytes(b"someone else")
        promote(temp, path)

    def limited(path, *args, **kwargs):
        assert path.name != part("2")
        return open(path, *args, **kwargs)

    monkeypatch.setattr(files, "sync_folder", sync)
    monkeypatch.setattr(files, "promote", taken)
    monkeypatch.setattr(sf, "open", limited, raising=False)
    with pytest.raises(ValueError):
        sf.tidy(exports, listed)
    assert (exports / part("4")).read_bytes() == BODY
    assert sf.tidy(folder, listed) == 3
    sync.assert_called_once_with(folder)
    assert sf.tidy(exports) == 1
    assert sf.tidy(folder, listed) == sf.tidy(exports) == 0
    assert sf.tidy(folder / "absent" / "originals", listed) == 0
    assert not pending(folder) and not pending(exports)
    assert sf.open_original(folder, listed[-1]) == BODY
    assert (folder / "race").read_bytes() == b"someone else"


def test_tidy_refuses_to_guess_or_hide_a_failure(drive, monkeypatch):
    _, _, folder, _ = drive
    temp = folder / part("9")
    temp.write_bytes(OTHER)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", Mock(side_effect=PermissionError("denied")))
        with pytest.raises(PermissionError, match="denied"):
            sf.tidy(folder, [record()])
    assert not (folder / NAME).exists() and temp.read_bytes() == OTHER
    assert sf.tidy(folder, [record()]) == 1
    assert not (folder / NAME).exists()
    temp.write_bytes(BODY)
    with monkeypatch.context() as patch:
        patch.setattr(files, "promote", Mock(side_effect=OSError("disk")))
        with pytest.raises(OSError, match="disk"):
            sf.tidy(folder, [record()])
    assert temp.read_bytes() == BODY and not (folder / NAME).exists()


def test_session_file_boundary(drive, monkeypatch):
    _, _, folder, exports = drive
    quarantine = folder.parent / "quarantine"
    original = record()
    for wrong in (exports, quarantine):
        with pytest.raises(ValueError):
            sf.publish(wrong, NAME, BODY)
        with pytest.raises(ValueError):
            sf.restore(wrong, original, BODY)
        with pytest.raises(ValueError):
            sf.open_original(wrong, original)
        with pytest.raises(ValueError):
            sf.look(wrong, [original])
    with pytest.raises(ValueError):
        sf.tidy(quarantine)
    for wrong in (folder, quarantine):
        with pytest.raises(ValueError):
            sf.derived(wrong, NAME, forbidden)
    assert not quarantine.exists()
    bad = ["", ".", "..", "../bad", r"..\bad", "a:b", "end ", "end.", "\0", "a\n",
           "a" * 65, *[f"x{c}" for c in '<>"|?*']]
    devices = ["NUL", "con", "AuX", "PRN", "COM1", "lpt1"]
    bad.extend(name + suffix for name in devices for suffix in ("", ".csv"))
    with monkeypatch.context() as patch:
        patch.setattr(sf, "open", forbidden, raising=False)
        patch.setattr(io, "open", forbidden)
        patch.setattr(os, "open", forbidden)
        patch.setattr(os, "lstat", forbidden)
        patch.setattr(os, "stat", forbidden)
        patch.setattr(files, "promote", forbidden)
        patch.setattr(os, "replace", forbidden)
        for name in bad:
            with pytest.raises(ValueError):
                sf.publish(folder, name, BODY)
            with pytest.raises(ValueError):
                sf.restore(folder, record(name), BODY)
            with pytest.raises(ValueError):
                sf.open_original(folder, record(name))
            with pytest.raises(ValueError):
                sf.derived(exports, name, forbidden)
    (folder / part("5")).write_bytes(BODY)
    with monkeypatch.context() as patch:
        def checked(call):
            def guard(path, *args, **kwargs):
                assert Path(path).name not in bad
                return call(path, *args, **kwargs)
            return guard

        patch.setattr(os, "stat", checked(os.stat))
        patch.setattr(os, "lstat", checked(os.lstat))
        patch.setattr(os, "open", forbidden)
        patch.setattr(io, "open", forbidden)
        patch.setattr(files, "promote", forbidden)
        patch.setattr(sf, "open", forbidden, raising=False)
        refused = [record(name) for name in bad]
        assert sf.look(folder, refused) == sf.FolderLook((), tuple(bad), LOOSE)
        assert sf.tidy(folder, refused) == 1
    assert sf.publish(folder, NAME, BODY) == sf.Published(len(BODY), original.sha256)
    assert sf.derived(exports, NAME, lambda: OTHER) == exports / NAME
    assert (folder / NAME).read_bytes() == BODY
    assert (exports / NAME).read_bytes() == OTHER


@pytest.mark.parametrize("level", ["session", "group"])
@pytest.mark.parametrize("kind", ["is_symlink", "is_junction"])
def test_session_file_boundary_at_folders(drive, monkeypatch, level, kind):
    _, _, folder, exports = drive
    targets = {folder.parent} if level == "session" else {folder, exports}
    with monkeypatch.context() as patch:
        patch.setattr(Path, kind, lambda path: path in targets)
        patch.setattr(sf, "open", forbidden, raising=False)
        for call, args in (
            (sf.publish, (folder, NAME, BODY)), (sf.restore, (folder, record(), BODY)),
            (sf.open_original, (folder, record())), (sf.look, (folder, [])),
            (sf.derived, (exports, NAME, forbidden)), (sf.tidy, (folder,)), (sf.tidy, (exports,)),
        ):
            with pytest.raises(ValueError, match="^unexpected link in session storage$"):
                call(*args)
    assert not (folder / NAME).exists() and not (exports / NAME).exists()


@pytest.mark.parametrize("kind", ["link", "directory", "device"])
def test_session_file_boundary_at_leaf(drive, monkeypatch, kind):
    _, _, folder, exports = drive
    leaves = (folder / NAME, exports / NAME)
    for path in leaves:
        if kind == "directory":
            path.mkdir()
        elif kind == "device" or not link_if_possible(path, path.parent / "kept.csv"):
            path.write_bytes(BODY)
    real = os.lstat

    def inspect(path, *args, **kwargs):
        info = real(path, *args, **kwargs)
        if path in leaves and stat.S_ISREG(info.st_mode):
            return os.stat_result((stat.S_IFLNK if kind == "link" else stat.S_IFCHR, *info[1:]))
        return info

    def safe_open(path, *args, **kwargs):
        assert path not in leaves
        return open(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "lstat", inspect)
        patch.setattr(sf, "open", safe_open, raising=False)
        with pytest.raises(sf.SessionFileChanged):
            sf.open_original(folder, record())
        with pytest.raises(ValueError):
            sf.derived(exports, NAME, forbidden)
        assert sf.look(folder, [record()]) == sf.FolderLook((), (NAME,), LOOSE)
        with pytest.raises(FileExistsError):
            sf.publish(folder, NAME, BODY)
    for path in leaves:
        if kind == "directory":
            assert path.is_dir()
        else:
            assert path.read_bytes() == BODY
    assert not pending(folder)


def test_invalid_temporary_name_is_refused_before_creation(drive, monkeypatch):
    _, _, folder, _ = drive
    monkeypatch.setattr(sf.secrets, "token_hex", lambda size: "g" * 64)
    monkeypatch.setattr(sf, "open", forbidden, raising=False)
    with pytest.raises(ValueError, match="invalid temporary name"):
        sf.publish(folder, NAME, BODY)


@pytest.mark.parametrize("group", ["originals", "exports"])
def test_exclusive_create_does_not_clean_up_another_write(drive, monkeypatch, group):
    _, _, originals, exports = drive
    folder = originals if group == "originals" else exports
    temp = folder / part("0")
    temp.write_bytes(OTHER)
    token = Mock(return_value="0" * 64)
    monkeypatch.setattr(sf.secrets, "token_hex", token)
    with pytest.raises(FileExistsError):
        if group == "originals":
            sf.publish(folder, NAME, BODY)
        else:
            sf.derived(folder, NAME, lambda: BODY)
    token.assert_called_once_with(32)
    assert temp.read_bytes() == OTHER
    assert not (folder / NAME).exists()
