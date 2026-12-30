"""Kept copies are independent of job files, even after restarting the app."""

import gzip
import os
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core import downloads, kept_files
from src.core.backends import sd_backend as sd
from src.core.firmware import drive_images
from src.core.firmware import kept_images as kept
from src.core.firmware.fetch import Purpose
from src.core.firmware.outcome import Refused
from src.core.firmware.plan import Expect
from tests.test_osfetch import HASH, IMAGE, SAID, forbidden, obtain, response, serve
from tests.test_osfetch import kept as path_of
from tests.test_pifetch import ASSET, RAW, answer, sha, take


@pytest.fixture
def cache(data_root, monkeypatch):
    monkeypatch.setattr(kept_files, "secure_dir", lambda path: None)
    monkeypatch.setattr(kept_files, "secure_file", lambda path: None)
    monkeypatch.setattr(drive_images, "_published", {})
    monkeypatch.setattr("requests.get", forbidden)
    monkeypatch.setattr(sd, "detect_sd_cards", forbidden)
    monkeypatch.setattr(sd, "write_image", forbidden)
    return sd.paths.cache_root()


@pytest.fixture
def pair(cache, tmp_path, monkeypatch):
    serve(monkeypatch, response())
    assert obtain(tmp_path / "job").sha256 == HASH
    return path_of(cache, Purpose.OS)


def record(path):
    return path.with_name(path.name + ".meta")


def files(root):
    return {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


@pytest.mark.skipif(os.name != "nt", reason="Windows directory junction")
@pytest.mark.parametrize("operation", ["fetch", "work"])
def test_images_behind_a_junction(cache, tmp_path, monkeypatch, operation):
    import _winapi

    moved = tmp_path / "moved"
    moved.mkdir()
    _winapi.CreateJunction(str(moved), str(cache))
    if operation == "fetch":
        serve(monkeypatch, response())
        result = obtain(tmp_path / "job")
        assert not isinstance(result, Refused), result
        assert Path(result.path).read_bytes() == path_of(moved, Purpose.OS).read_bytes() == b"abc"
    else:
        with drive_images.work_folder() as work:
            assert Path(work).is_dir() and Path(work).parent.samefile(moved / "os_work")
    found = kept.inventory()
    assert not found.images and found.skipped


def test_releases_companions_and_pi_survive_separate_jobs(cache, pair, tmp_path, monkeypatch):
    packed = gzip.compress(RAW)
    serve(monkeypatch, *[response() for _ in range(5)], answer(RAW, len(RAW)),
          answer(packed, len(packed)))
    other = SAID._replace(release="8")
    assert obtain(tmp_path / "later", said=other).sha256 == HASH
    assert obtain(tmp_path / "direct", Purpose.TAILS).sha256 == HASH
    for role in ("signature", "checksums", "checksums signature"):
        check = replace(IMAGE, role=role, expect=Expect(role))
        assert obtain(tmp_path / role, ref=check).sha256 == HASH
    assert take(tmp_path / "raw", ASSET).sha256 == sha(RAW)
    assert take(tmp_path / "archive", dict(ASSET, name="pi.img.gz")).archive == sha(packed)
    loose = cache / "sd_images" / "old.zip"
    loose.write_bytes(b"older")
    for name in ("os-images", "os_work", "downloads", "os_unknown", "sd_images/cc-sd-test"):
        (cache / name).mkdir(exist_ok=True)
        (cache / name / "personal.img").write_bytes(b"private")

    before = files(cache)
    published = drive_images._published.copy()
    drive_images._published.clear()
    original = downloads.record_of
    monkeypatch.setattr(downloads, "record_of", forbidden)
    monkeypatch.setattr(sd, "unpacked", forbidden)
    result = kept.inventory()
    assert (result.skipped, result.busy) == (0, 0)
    assert result.total_bytes == 3 * 3 + 2 * len(RAW) + 5
    assert len(result.images) == len({row.ref for row in result.images}) == 6
    assert sorted((row.source, row.release) for row in result.images if row.name == "disk.img") \
        == [("OS", "7"), ("OS", "8"), ("TAILS", "7")]
    pi = [row for row in result.images if row.name == "pi.img"]
    assert len(pi) == 2 and all(row.sha256 == sha(RAW) and row.size == len(RAW) for row in pi)
    chosen = next(row for row in result.images if (row.source, row.release) == ("OS", "7"))
    assert kept.selected(chosen.ref) == chosen
    assert files(cache) == before
    drive_images._published.update(published)
    assert kept.remove(chosen) == kept.Removed(False, False)
    assert not pair.parent.exists()
    assert files(cache) == {p: b for p, b in before.items() if p not in (pair, record(pair))}
    assert drive_images._published == {p: r for p, r in published.items() if p != str(pair)}
    assert (tmp_path / "job" / "disk.img").read_bytes() == b"abc"
    monkeypatch.setattr(downloads, "record_of", original)
    assert obtain(tmp_path / "miss", network=False).why == "not kept"
    assert obtain(tmp_path / "hit", network=False, said=other).sha256 == HASH
    older = next(row for row in result.images if row.use == "older")
    assert (older.name, older.firmware, older.release, older.sha256) == ("old.zip", "", "", "")
    assert kept.remove(older) == kept.Removed(False, False)
    assert not loose.exists() and loose.parent.is_dir()


def test_absent_roots_are_empty_and_no_image_body_is_opened(cache, monkeypatch):
    assert kept.inventory() == kept.Inventory((), 0, 0, 0)
    assert not cache.exists()
    folder = cache / "os_tails"
    folder.mkdir(parents=True)
    (folder / "old.iso").write_bytes(b"earlier")
    for name in (".recovery", "cc-sd-job", "os_work"):
        (folder / name).mkdir()
        (folder / name / "hidden.img").write_bytes(b"private")
    (folder / "open.part").write_bytes(b"partial")
    before = files(cache)
    read = open

    def checked(path, *args, **kwargs):
        assert not Path(path).is_relative_to(cache)
        return read(path, *args, **kwargs)

    with monkeypatch.context() as guard:
        guard.setattr("builtins.open", checked)
        guard.setattr(os, "mkdir", forbidden)
        guard.setattr(os, "chmod", forbidden)
        guard.setattr(kept_files, "secure_dir", forbidden)
        result = kept.inventory()
        older, = result.images
        assert older.firmware == "tails" and older.use == "older"
        assert result.skipped == 1 and result.total_bytes == 7
        assert kept.selected(older.ref) == older
    assert files(cache) == before


@pytest.mark.parametrize("damage", ["extra", "missing", "huge", "size", "sha256", "date",
                                    "wrong key", "hard image", "hard record", "recovery", "read"])
def test_bad_pairs_are_counted_without_recovery(pair, damage, tmp_path, monkeypatch):
    meta = record(pair)
    if damage == "extra":
        (pair.parent / "extra").touch()
    elif damage == "missing":
        meta.rename(tmp_path / "moved")
    elif damage == "huge":
        meta.write_bytes(b"a" * (65536 + 1))
        monkeypatch.setattr(downloads, "_read_record", forbidden)
    elif damage in ("hard image", "hard record"):
        (tmp_path / "link").hardlink_to(pair if damage == "hard image" else meta)
    elif damage == "recovery":
        (pair.parent / ".recovery").mkdir()
        (pair.parent / ".recovery" / pair.name).write_bytes(b"abc")
    elif damage == "read":
        monkeypatch.setattr(downloads, "_read_record", Mock(side_effect=PermissionError))
    else:
        change = {"size": {"size": 7}, "sha256": {"sha256": "z" * 64},
                  "date": {"fetched": "invalid"}, "wrong key": {"release": "wrong"}}
        facts = downloads._read_record(str(pair))._replace(**change[damage])
        downloads._write_record(str(pair), facts)
    before = files(pair.parent)
    assert kept.inventory() == kept.Inventory((), 0, 1, 0)
    assert files(pair.parent) == before


@pytest.mark.parametrize("which", ["image", "meta", "key", "root", "above"])
@pytest.mark.parametrize("kind", ["link", "junction"])
def test_links_are_not_followed(pair, monkeypatch, which, kind):
    target = {"image": pair, "meta": record(pair), "key": pair.parent,
              "root": pair.parents[1], "above": pair.parents[2]}[which]
    original = Path.lstat

    def info(path):
        if path == target:
            return SimpleNamespace(st_mode=stat.S_IFLNK if kind == "link" else stat.S_IFDIR,
                                   st_ino=1, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        assert not path.is_relative_to(target)
        return original(path)

    monkeypatch.setattr(sd, "platform", SimpleNamespace(system=lambda: "Windows"))
    monkeypatch.setattr(sd, "_image_root", lambda: pair.parents[2])
    monkeypatch.setattr(sd.paths, "kept", lambda name: pair.parents[2] / name)
    monkeypatch.setattr(Path, "lstat", info)
    monkeypatch.setattr(downloads, "_read_record", forbidden)
    result = kept.inventory()
    assert not result.images and result.skipped


def test_device_and_alias_names_never_reach_a_lookup(pair, monkeypatch):
    names = ["NUL.img", "COM1.img", "CON", "AUX", "LPT1", "name.", "name ", "file:stream"]
    listing = os.listdir
    original = Path.lstat

    def checked(path):
        assert path.name not in names
        return original(path)

    def entries(path):
        if path == pair.parents[1]:
            return names + [pair.parent.name]
        if path == pair.parent:
            return ["NUL.img", "NUL.img.meta"]
        return listing(path)

    monkeypatch.setattr(Path, "lstat", checked)
    monkeypatch.setattr(os, "listdir", entries)
    assert kept.inventory() == kept.Inventory((), 0, len(names) + 1, 0)


def test_record_change_during_read_and_replaced_record_during_cleanup(pair, monkeypatch):
    meta = record(pair)
    read = downloads._read_record

    def changed(path):
        facts = read(path)
        meta.write_bytes(meta.read_bytes() + b"label=updated\n")
        return facts

    monkeypatch.setattr(downloads, "_read_record", changed)
    assert kept.inventory() == kept.Inventory((), 0, 1, 0)
    monkeypatch.setattr(downloads, "_read_record", read)
    image, = kept.inventory().images
    discard = kept._discard

    def replace_record(path, *args, **kwargs):
        discard(path, *args, **kwargs)
        if path == pair:
            meta.write_bytes(b"replacement")

    monkeypatch.setattr(kept, "_discard", replace_record)
    assert kept.remove(image) == kept.Removed(True, True)
    assert meta.read_bytes() == b"replacement" and not pair.exists()


def test_stale_older_file_and_independent_sort_order(cache):
    root = cache / "tails_images"
    root.mkdir(parents=True)
    for name, when in (("a", 1000000000), ("b", 1000000000), ("c", 1100000000)):
        path = root / name
        path.write_bytes(b"old")
        os.utime(path, (when, when))
    latest, first, last = kept.inventory().images
    assert latest.name == "c" and first.ref < last.ref
    assert not latest.firmware
    (root / "c").write_bytes(b"replacement")
    assert kept.remove(latest).why == "stale"
    assert (root / "c").read_bytes() == b"replacement"


@pytest.mark.parametrize("which", ["image", "meta", "key", "root", "changed"])
def test_replacement_after_selection_is_stale(pair, which, tmp_path):
    image, = kept.inventory().images
    assert kept.selected(image.ref) == image
    if which == "changed":
        record(pair).write_bytes(record(pair).read_bytes() + b"label=new\n")
    else:
        target = {"image": pair, "meta": record(pair), "key": pair.parent,
                  "root": pair.parents[1]}[which]
        previous = files(pair.parents[1])
        target.rename(tmp_path / "previous")
        for path, data in previous.items():
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
    before = files(pair.parents[1])
    assert kept.remove(image).why == "stale"
    assert files(pair.parents[1]) == before


@pytest.mark.parametrize("change", ["record", "extra", "root"])
def test_change_before_the_lock(pair, tmp_path, monkeypatch, change):
    image, = kept.inventory().images
    find = kept._find
    before = {}

    def changed(ref):
        found = find(ref)
        assert found.image == image
        if change == "record":
            meta = record(pair)
            meta.write_bytes(meta.read_bytes() + b"label=changed\n")
        elif change == "extra":
            (pair.parent / "extra").write_bytes(b"keep")
        else:
            monkeypatch.setenv(sd.paths.ROOT_VARIABLE, str(tmp_path / "new-data"))
            monkeypatch.setattr(sd, "_own_home", lambda uid: str(tmp_path))
        before.update(files(pair.parent))
        return found

    monkeypatch.setattr(kept, "_find", changed)
    result = kept.remove(image)
    assert isinstance(result, Refused) and result.why == "stale"
    assert files(pair.parent) == before
    assert str(pair) in drive_images._published


@pytest.mark.parametrize("stop, expected", [(1, "failed"), (2, (True, True)), (3, (False, True))])
def test_deletion_stops_at_first_failure(pair, monkeypatch, stop, expected):
    image, = kept.inventory().images
    discard = kept._discard
    calls = []

    def attempt(path, *args, **kwargs):
        calls.append(path)
        if len(calls) == stop:
            raise PermissionError(str(path))
        return discard(path, *args, **kwargs)

    monkeypatch.setattr(kept, "_discard", attempt)
    result = kept.remove(image)
    assert calls == [pair, record(pair), pair.parent][:stop]
    assert pair.exists() == (stop == 1) == (str(pair) in drive_images._published)
    assert record(pair).exists() == (stop <= 2) and pair.parent.exists()
    if stop == 1:
        assert result.why == expected and str(pair) not in result.reason
    else:
        assert result == kept.Removed(*expected)


@pytest.mark.skipif(os.name != "nt", reason="Windows denies deleting a file in use")
def test_open_image_leaves_both_files(pair):
    image, = kept.inventory().images
    with pair.open("rb"):
        assert kept.remove(image).why == "busy"
    assert pair.exists() and record(pair).exists()


@pytest.mark.parametrize("operation", ["fetch", "copy", "delete"])
def test_busy_key_leaves_other_releases_available(pair, operation, tmp_path, monkeypatch):
    image, = kept.inventory().images
    serve(monkeypatch, response(), response())
    assert obtain(tmp_path / "second", said=SAID._replace(release="8")).sha256 == HASH
    enter, leave = threading.Barrier(2), threading.Barrier(2)
    module, function = {"fetch": (downloads, "keep"), "copy": (drive_images, "_copy"),
                        "delete": (kept, "_discard")}[operation]
    original = getattr(module, function)

    def held(*args, **kwargs):
        monkeypatch.setattr(module, function, original)
        enter.wait(timeout=30)
        leave.wait(timeout=30)
        return original(*args, **kwargs)

    monkeypatch.setattr(module, function, held)
    drive_images._published.clear()
    with ThreadPoolExecutor(1) as pool:
        if operation == "delete":
            work = pool.submit(kept.remove, image)
        else:
            work = pool.submit(obtain, tmp_path / "other", network=operation == "fetch")
        enter.wait(timeout=30)
        try:
            found = kept.inventory()
            assert found.busy == 1 and found.skipped == 0
            assert [row.release for row in found.images] == ["8"]
            assert kept.selected(image.ref).why == kept.remove(image).why == "busy"
            assert kept.remove(found.images[0]) == kept.Removed(False, False)
        finally:
            leave.wait(timeout=30)
        assert not isinstance(work.result(), Refused)
    assert pair.exists() == (operation != "delete")
