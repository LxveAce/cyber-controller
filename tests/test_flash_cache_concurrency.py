"""Concurrency-safety tests for the shared firmware cache in ``src.core.flash_core``.

``cache_dir()`` is ONE process-wide directory and ``download_to`` / ``download_and_extract`` write
DETERMINISTIC filenames, so two concurrent flashes of the SAME firmware resolve the identical dest
path. The old ``open(dest, "wb")`` truncated that file to 0 bytes while the first flash's esptool
child was mid-read of the same path, flashing a corrupt/empty image (a full-flash collision on the
shared bootloader/partitions bricks the board) while esptool still exited 0 and the UI reported
"Flash complete". These tests pin the fix: serialize per destination path and download ONCE per
session (atomic ``os.replace``, then REUSE the completed file instead of re-truncating a path
another in-flight flash may currently be reading).
"""

from __future__ import annotations

import errno
import hashlib
import os
import threading
from pathlib import Path

import pytest

from src.core import downloads
from tests.github_stand_in import serve

flash_core = pytest.importorskip("src.core.flash_core")


@pytest.fixture(autouse=True)
def _clear_cache_session():
    """Isolate the module-global download-once state around each test in this file."""
    for attr in ("_downloaded_paths", "_cache_path_locks"):
        obj = getattr(flash_core, attr, None)
        if obj is not None:
            obj.clear()
    yield
    for attr in ("_downloaded_paths", "_cache_path_locks"):
        obj = getattr(flash_core, attr, None)
        if obj is not None:
            obj.clear()


def test_download_to_downloads_once_under_concurrency(monkeypatch, tmp_path):
    """N threads flashing the SAME firmware (to different ports) must fetch the shared cache file
    ONCE and reuse it — never re-``open(dest, "wb")`` a path another in-flight flash is reading."""
    payload = b"BOOTLOADER-IMAGE" * 4096
    start = threading.Barrier(4)
    calls = serve(monkeypatch, {"https://github.com/x/y/esp32_bootloader.bin": payload}).asked

    results: dict[int, str] = {}
    errors: list[BaseException] = []

    def worker(i: int):
        try:
            start.wait()  # release all threads together to force contention
            results[i] = flash_core.download_to(
                "https://github.com/x/y/esp32_bootloader.bin",
                str(tmp_path), "esp32_bootloader.bin", lambda _s: None)
        except BaseException as exc:  # pragma: no cover - surfaced via the assert below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"concurrent download raised: {errors!r}"
    # Fetched exactly once; the other three flashes reused the completed file (no re-truncation).
    assert len(calls) == 1
    dest = tmp_path / "esp32_bootloader.bin"
    assert set(results.values()) == {str(dest)}
    # The cached image is byte-complete (never a truncated 0-byte / partial window).
    assert dest.read_bytes() == payload


def test_two_fetches_restore_an_older_copy_before_replacement(monkeypatch):
    older_url = "https://github.com/x/old/fw.bin"
    newer_url = "https://github.com/x/new/fw.bin"
    old, new = b"OLD-IMAGE" * 100, b"NEW-IMAGE" * 100
    serve(monkeypatch, {older_url: old})
    path = flash_core.download_to(older_url, flash_core.cache_dir(), "fw.bin", lambda _s: None)
    flash_core._downloaded_paths.clear()
    source = serve(monkeypatch, {newer_url: new})
    replace = os.replace
    record_failed = []
    block_rollback = [True]
    refuse_restore_once = [False]
    restore_refused = []

    def refuses(origin, target):
        if target == path + ".meta" and not record_failed:
            record_failed.append(True)
            raise PermissionError(errno.EACCES, "Access is denied", origin, None, target)
        if target == path and record_failed and block_rollback[0]:
            raise PermissionError(errno.EACCES, "Access is denied", origin, None, target)
        if (target == path and refuse_restore_once[0] and not restore_refused
                and origin == str(Path(path).parent / ".recovery" / Path(path).name)):
            restore_refused.append(True)
            raise PermissionError(errno.EACCES, "Access is denied", origin, None, target)
        replace(origin, target)

    monkeypatch.setattr(downloads.os, "replace", refuses)
    with pytest.raises(downloads.Refused):
        flash_core.download_to(newer_url, flash_core.cache_dir(), "fw.bin", lambda _s: None)
    recovery = Path(path).parent / ".recovery" / Path(path).name
    assert recovery.read_bytes() == old
    block_rollback[0] = False
    refuse_restore_once[0] = True
    source.asked.clear()
    open_answer = source.open

    def after_recovery(request, timeout=None):
        assert Path(path).read_bytes() == old
        assert not recovery.exists()
        return open_answer(request, timeout=timeout)

    monkeypatch.setattr(source, "open", after_recovery)
    start = threading.Barrier(2)
    results, errors = [], []

    def fetch():
        try:
            start.wait()
            results.append(flash_core.download_to(newer_url, flash_core.cache_dir(), "fw.bin",
                                                  lambda _s: None))
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=fetch) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert restore_refused == [True]
    assert results == [path, path]
    assert source.asked == [newer_url]
    assert Path(path).read_bytes() == new
    assert downloads.record_of(path).sha256 == hashlib.sha256(new).hexdigest()
    assert not recovery.exists()


@pytest.mark.parametrize("stage", ["move-old", "install-file", "install-record"])
def test_one_refused_replace_is_retried_without_sleep(monkeypatch, stage):
    old_url, new_url = "https://github.com/x/old/fw.bin", "https://github.com/x/new/fw.bin"
    old, new = b"old firmware", b"new firmware"
    cache = flash_core.cache_dir()
    name = f"once-refused-{stage}.bin"
    serve(monkeypatch, {old_url: old})
    path = flash_core.download_to(old_url, cache, name, lambda _s: None)
    flash_core._downloaded_paths.clear()
    source = serve(monkeypatch, {new_url: new})
    replace = os.replace
    refused = []

    def once(origin, target):
        at_stage = {
            "move-old": origin == path,
            "install-file": target == path and origin.endswith(".part"),
            "install-record": target == path + ".meta" and origin.endswith(".part.meta"),
        }[stage]
        if at_stage and not refused:
            refused.append(True)
            code = 32 if stage == "install-file" else None
            raise PermissionError(errno.EACCES, "Access is denied", origin, code, target)
        replace(origin, target)

    monkeypatch.setattr(downloads.os, "replace", once)
    now, waits = [0.0], []
    open_answer = source.open

    def slow_answer(request, timeout=None):
        now[0] += 1.0
        return open_answer(request, timeout=timeout)

    monkeypatch.setattr(source, "open", slow_answer)

    def wait(seconds):
        waits.append(seconds)
        now[0] += seconds

    assert flash_core.download_to(new_url, cache, name, lambda _s: None,
                                  _replace_wait=wait, _replace_clock=lambda: now[0]) == path
    assert refused == [True]
    assert len(waits) == 1
    assert source.asked == [new_url, new_url]
    assert Path(path).read_bytes() == new
    assert downloads.record_of(path).sha256 == hashlib.sha256(new).hexdigest()
    assert not (Path(cache) / ".recovery" / name).exists()


def test_refused_replace_outlasts_bound_and_keeps_old_copy(monkeypatch):
    old_url, new_url = "https://github.com/x/old/fw.bin", "https://github.com/x/new/fw.bin"
    old, new = b"old firmware", b"new firmware"
    cache = flash_core.cache_dir()
    name = "bound-refused.bin"
    serve(monkeypatch, {old_url: old})
    path = flash_core.download_to(old_url, cache, name, lambda _s: None)
    old_record = downloads.record_of(path)
    flash_core._downloaded_paths.clear()
    serve(monkeypatch, {new_url: new})
    replace = os.replace
    attempts = []

    def always(origin, target):
        if target == path and origin.endswith(".part"):
            attempts.append(origin)
            raise PermissionError(errno.EACCES, "Access is denied", origin, None, target)
        replace(origin, target)

    monkeypatch.setattr(downloads.os, "replace", always)
    now, waits = [0.0], []

    def wait(seconds):
        waits.append(seconds)
        now[0] += seconds

    with pytest.raises(downloads.Refused, match="Access is denied") as refused:
        flash_core.download_to(new_url, cache, name, lambda _s: None,
                               _replace_wait=wait, _replace_clock=lambda: now[0])
    assert len(attempts) == len(waits) + 1 > 1
    assert now[0] == downloads.REPLACE_RETRY_SECONDS
    assert 0 < downloads.REPLACE_RETRY_SECONDS <= 0.2
    assert str(refused.value) == downloads._not_kept(name, "Access is denied")
    assert Path(path).read_bytes() == old
    assert downloads.record_of(path) == old_record
    assert not (Path(cache) / ".recovery" / name).exists()
    assert list(Path(cache).glob("*.part*")) == []


def test_retry_wait_releases_fetch_lock_for_the_other_fetch(monkeypatch):
    url = "https://github.com/x/new/fw.bin"
    payload = b"new firmware"
    source = serve(monkeypatch, {url: payload})
    cache = flash_core.cache_dir()
    name = "lock-refused.bin"
    path = str(Path(cache) / name)
    replace = os.replace
    waiting, other_done, resume = threading.Event(), threading.Event(), threading.Event()
    refused = []
    results, errors = [], []

    def once(origin, target):
        if target == path and not refused:
            refused.append(True)
            raise PermissionError(errno.EACCES, "Access is denied", origin, None, target)
        replace(origin, target)

    monkeypatch.setattr(downloads.os, "replace", once)

    def wait(_seconds):
        waiting.set()
        assert other_done.wait(5), "the other fetch was blocked by a retrying fetch"
        assert resume.wait(5)

    def first():
        try:
            results.append(flash_core.download_to(url, cache, name, lambda _s: None,
                                                  _replace_wait=wait))
        except BaseException as exc:
            errors.append(exc)

    def second():
        try:
            assert waiting.wait(5)
            results.append(flash_core.download_to(url, cache, name, lambda _s: None))
        except BaseException as exc:
            errors.append(exc)
        finally:
            other_done.set()
            resume.set()

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(6)
    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert results == [path, path]
    assert source.asked == [url, url]
    assert Path(path).read_bytes() == payload
    assert downloads.record_of(path).sha256 == hashlib.sha256(payload).hexdigest()


def test_record_restore_wait_releases_fetch_lock(monkeypatch):
    old_url, new_url = "https://github.com/x/old/fw.bin", "https://github.com/x/new/fw.bin"
    old, new = b"old firmware", b"new firmware"
    cache = flash_core.cache_dir()
    name = "record-lock-refused.bin"
    serve(monkeypatch, {old_url: old})
    path = flash_core.download_to(old_url, cache, name, lambda _s: None)
    flash_core._downloaded_paths.clear()
    recovery = Path(cache) / ".recovery" / name
    recovery.parent.mkdir(exist_ok=True)
    os.replace(path, recovery)
    Path(path).write_bytes(new)
    source = serve(monkeypatch, {new_url: new})
    replace = os.replace
    waiting, other_done = threading.Event(), threading.Event()
    refused, results, errors = [], [], []

    def once(origin, target):
        if origin == str(recovery) and target == path and not refused:
            refused.append(True)
            raise PermissionError(errno.EACCES, "Access is denied", origin, None, target)
        replace(origin, target)

    monkeypatch.setattr(downloads.os, "replace", once)

    def wait(_seconds):
        waiting.set()
        assert other_done.wait(5), "record lookup held the fetch lock during a retry wait"

    def first():
        try:
            results.append(flash_core.download_to(new_url, cache, name, lambda _s: None,
                                                  _replace_wait=wait))
        except BaseException as exc:
            errors.append(exc)

    def second():
        try:
            assert waiting.wait(5)
            results.append(flash_core.download_to(new_url, cache, name, lambda _s: None))
        except BaseException as exc:
            errors.append(exc)
        finally:
            other_done.set()

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(6)
    assert not any(thread.is_alive() for thread in threads)
    assert refused == [True]
    assert errors == []
    assert results == [path, path]
    assert source.asked == [new_url]
    assert Path(path).read_bytes() == new
    assert downloads.record_of(path).sha256 == hashlib.sha256(new).hexdigest()
    assert not recovery.exists()


@pytest.mark.parametrize("reason", ["directory", "disk-full"])
def test_nonsharing_replace_refusal_is_not_retried(monkeypatch, reason):
    url = "https://github.com/x/new/fw.bin"
    cache = flash_core.cache_dir()
    name = f"not-retried-{reason}.bin"
    path = str(Path(cache) / name)
    serve(monkeypatch, {url: b"new firmware"})
    if reason == "directory":
        Path(path).mkdir()
    replace = os.replace
    attempts = []

    def refuses(origin, target):
        if target == path:
            attempts.append(True)
            if reason == "directory":
                raise PermissionError(errno.EACCES, "Access is denied", origin, None, target)
            raise OSError(errno.ENOSPC, "No space left on device", origin, None, target)
        replace(origin, target)

    monkeypatch.setattr(downloads.os, "replace", refuses)
    with pytest.raises(downloads.Refused):
        flash_core.download_to(url, cache, name, lambda _s: None,
                               _replace_wait=lambda _seconds: pytest.fail("unexpected retry"))
    assert attempts == [True]


def test_archive_member_replace_is_retried(monkeypatch):
    import io
    import zipfile

    url = "https://github.com/x/new/bundle.zip"
    cache = flash_core.cache_dir()
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("fw.bin", b"archive firmware")
    source = serve(monkeypatch, {url: data.getvalue()})
    member_path = str(Path(cache) / "retry-bundle_fw.bin")
    replace = os.replace
    refused = []

    def once(origin, target):
        if target == member_path and not refused:
            refused.append(True)
            raise PermissionError(errno.EACCES, "Access is denied", origin, None, target)
        replace(origin, target)

    monkeypatch.setattr(downloads.os, "replace", once)
    now = [0.0]
    result = flash_core.download_and_extract(
        url, cache, "retry-bundle.zip", "fw.bin", lambda _s: None,
        _replace_wait=lambda seconds: now.__setitem__(0, now[0] + seconds),
        _replace_clock=lambda: now[0])
    assert result == member_path
    assert refused == [True]
    assert source.asked == [url]
    assert Path(result).read_bytes() == b"archive firmware"
    assert downloads.record_of(result).sha256 == hashlib.sha256(b"archive firmware").hexdigest()


def test_download_to_reuse_does_not_retruncate(monkeypatch, tmp_path):
    """A completed cache file that another flash may currently be READING must not be re-truncated
    by a second flash of the same firmware — the second flash reuses it verbatim."""
    serve(monkeypatch, {"https://github.com/x/y/fw.bin": b"REAL-IMAGE"})

    dest = flash_core.download_to(
        "https://github.com/x/y/fw.bin", str(tmp_path), "fw.bin", lambda _s: None)

    # Stand in for "the exact bytes on disk that the first board's esptool is mid-read of": if the
    # second flash re-opens dest "wb" it truncates+overwrites these, corrupting the in-flight read.
    with open(dest, "wb") as f:
        f.write(b"READER-HOLDS-THIS")

    dest2 = flash_core.download_to(
        "https://github.com/x/y/fw.bin", str(tmp_path), "fw.bin", lambda _s: None)

    assert dest2 == dest
    assert (tmp_path / "fw.bin").read_bytes() == b"READER-HOLDS-THIS"


def test_download_and_extract_reuse_does_not_retruncate_member(monkeypatch, tmp_path):
    """The extracted member is the file esptool flashes; a second concurrent flash of the same
    firmware must reuse it, not re-extract+truncate a path another flash may be reading."""
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("merged.bin", b"MERGED-FW")
    serve(monkeypatch, {"https://github.com/x/y/bundle.zip": buf.getvalue()})

    out = flash_core.download_and_extract(
        "https://github.com/x/y/bundle.zip", str(tmp_path), "bundle.zip", "merged.bin",
        lambda _s: None)

    # Stand in for the member bytes a concurrent flash's esptool is mid-read of.
    with open(out, "wb") as f:
        f.write(b"READER-HOLDS-THIS")

    out2 = flash_core.download_and_extract(
        "https://github.com/x/y/bundle.zip", str(tmp_path), "bundle.zip", "merged.bin",
        lambda _s: None)

    assert out2 == out
    with open(out, "rb") as f:
        assert f.read() == b"READER-HOLDS-THIS"  # reused, not re-extracted/re-truncated


def test_download_to_redownloads_when_url_changes_same_name(monkeypatch, tmp_path):
    """A cached asset must NOT be reused for a DIFFERENT url that maps to the same basename. The flat
    cache keys on the sanitized asset basename, so a new firmware version (or a different firmware)
    sharing an asset name would otherwise serve the first download's stale bytes — the wrong image,
    with no sha256 gate on github_release profiles to catch it. Reuse is keyed on the url."""
    served = {
        "https://github.com/x/a/firmware.bin": b"AAAA" * 8,
        "https://github.com/x/b/firmware.bin": b"BBBB" * 8,
    }
    serve(monkeypatch, served)

    flash_core.download_to("https://github.com/x/a/firmware.bin", str(tmp_path), "firmware.bin", lambda _s: None)
    assert (tmp_path / "firmware.bin").read_bytes() == served["https://github.com/x/a/firmware.bin"]

    # Same basename, DIFFERENT url -> must re-download the new bytes, not reuse the cached ones.
    flash_core.download_to("https://github.com/x/b/firmware.bin", str(tmp_path), "firmware.bin", lambda _s: None)
    assert (tmp_path / "firmware.bin").read_bytes() == served["https://github.com/x/b/firmware.bin"], \
        "a same-name asset from a different url must re-download, not serve stale/wrong firmware"

    # Re-requesting the first url re-downloads too (dest now records b's url).
    flash_core.download_to("https://github.com/x/a/firmware.bin", str(tmp_path), "firmware.bin", lambda _s: None)
    assert (tmp_path / "firmware.bin").read_bytes() == served["https://github.com/x/a/firmware.bin"]


def test_download_and_extract_redownloads_when_zip_url_changes(monkeypatch, tmp_path):
    """A cached zip must not be re-extracted for a DIFFERENT release url that shares its asset name —
    that would flash the old release's member. Reuse is keyed on the url."""
    import io
    import zipfile

    def zip_bytes(member_data):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("merged.bin", member_data)
        return buf.getvalue()

    served = {
        "https://github.com/x/a/bundle.zip": zip_bytes(b"OLD-MERGED"),
        "https://github.com/x/b/bundle.zip": zip_bytes(b"NEW-MERGED"),
    }
    serve(monkeypatch, served)

    out_a = flash_core.download_and_extract(
        "https://github.com/x/a/bundle.zip", str(tmp_path), "bundle.zip", "merged.bin", lambda _s: None)
    assert open(out_a, "rb").read() == b"OLD-MERGED"

    out_b = flash_core.download_and_extract(
        "https://github.com/x/b/bundle.zip", str(tmp_path), "bundle.zip", "merged.bin", lambda _s: None)
    assert out_b == out_a  # same flat-cache out path
    assert open(out_b, "rb").read() == b"NEW-MERGED", \
        "a same-name zip from a different url must re-extract the new release's member"
