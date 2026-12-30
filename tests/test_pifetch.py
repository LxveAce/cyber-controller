"""The SD writer gets a checked, private image. Transport and drive access are fakes."""

import gzip
import hashlib
import json
import lzma
import os
import stat
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from src.core import downloads
from src.core.backends import sd_backend as sd
from src.core.firmware import drive_images, fetch
from src.core.firmware.outcome import Refused
from src.core.firmware.plan import Expect, FileRef
from src.core.firmware.schema import Sha256
from src.core.flash_engine import FlashEngine

URL = "https://github.com/org/repo/releases/download/v1/pi.img"
ASSET = dict(name="pi.img", url=URL, release="v1", updated_at="today")
PROFILE = "raspyjack"
TARGET = SimpleNamespace(device="fake")
RAW = b"image" * 100


def sha(body):
    return hashlib.sha256(body).hexdigest()


def zipped(name="dir/FiRsT.ImG", body=RAW):
    stream = BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, body)
        if name.endswith("ImG"):
            archive.writestr("second.img", b"wrong")
    return stream.getvalue()


def answer(body, length=None):
    reply = requests.Response()
    reply.status_code = 200
    if length is not None:
        reply.headers["Content-Length"] = str(length)
    reply.raw = BytesIO(body)
    reply.raw.read = Mock(wraps=reply.raw.read)
    reply.close = Mock(wraps=reply.close)
    return reply


def forbidden(*args, **kwargs):
    pytest.fail("unexpected request or drive access")


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch, data_root):
    root = tmp_path / "cache"
    root.mkdir()
    monkeypatch.setattr(sd, "sd_cache_dir", lambda *_: str(root))
    monkeypatch.setattr(requests, "get", forbidden)
    for name in ("detect_sd_cards", "write_image", "verify_write"):
        monkeypatch.setattr(sd, name, forbidden)
    monkeypatch.setattr(drive_images, "_published", {})
    return root


def serve(monkeypatch, reply):
    get = Mock(return_value=reply)
    monkeypatch.setattr(requests, "get", get)
    return get


def take(job, asset, network=True, profile=PROFILE, line=print, progress=None):
    job.mkdir(exist_ok=True)
    return sd.obtain_image(profile, asset, str(job), line, network=network, on_progress=progress)


def snapshot(root):
    return {p: p.read_bytes() if p.is_file() else None for p in root.rglob("*")}


@pytest.mark.parametrize("loop", [False, True])
def test_pi_download_follows_at_most_ten_redirects(tmp_path, monkeypatch, loop):
    replies = [answer(b"") for _ in range(11 if loop else 10)]
    for reply in replies:
        reply.status_code = 302
        reply.headers["Location"] = URL
    if not loop:
        replies.append(answer(RAW, len(RAW)))
    get = Mock(side_effect=replies)
    monkeypatch.setattr(requests, "get", get)
    result = take(tmp_path / "job", ASSET)
    assert get.call_count == 11
    for reply in replies:
        reply.close.assert_called_once()
    if loop:
        assert isinstance(result, Refused) and result.why == "not allowed"
    else:
        assert Path(result.path).read_bytes() == RAW


def test_zip_image_must_be_a_regular_file(cache, monkeypatch):
    link = zipfile.ZipInfo("first.img")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    stream = BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(link, b"second.img")
        archive.writestr("second.img", RAW)
    body = stream.getvalue()
    serve(monkeypatch, answer(body, len(body)))
    monkeypatch.setattr(zipfile.ZipExtFile, "read", forbidden)
    with pytest.raises(ValueError, match="not a regular file"):
        sd.flash_sd(PROFILE, dict(ASSET, name="pi.zip"), TARGET, print, confirmed=True)
    assert not snapshot(cache)


@pytest.mark.parametrize("case, suffix, body, size, length", [
    ("short-listing", ".img", b"abc", 6, None),
    ("short-header", ".img", b"abc", None, 6),
    ("conflict", ".img", b"abc", 5, 3),
    ("large-listing", ".img", b"abc", len(RAW), None),
    ("large-archive", ".img.gz", b"abc", len(RAW), None),
    ("unknown", ".img", RAW, None, None),
    ("zero", ".img", b"abc", 0, None),
    ("excess", ".img", b"abc", 1, None),
    ("archive-excess", ".img.gz", b"abc", 1, None),
    ("unpacked", ".img.gz", gzip.compress(RAW), None, "actual"),
    ("zip-size", ".zip", zipped(), None, "actual"),
    ("empty", ".img.gz", gzip.compress(b""), None, "actual"),
    ("no-image", ".zip", zipped("notes"), None, "actual"),
    ("folder", ".zip", zipped("a.img/"), None, "actual"),
    ("bad-gzip", ".img.gz", b"abc", None, 3),
    ("bad-xz", ".img.xz", b"abc", None, 3),
    ("cut", ".img.gz", gzip.compress(RAW[:10])[:-4], None, "actual"),
    ("digest", ".img.gz", gzip.compress(b"abc"), None, "actual"),
    ("disk", ".img.gz", gzip.compress(b"abc"), None, "actual"),
    ("redirect", ".img", b"abc", None, 3),
], ids=lambda value: "body" if isinstance(value, bytes) else None)
def test_refused_before_writer(case, suffix, body, size, length, tmp_path, cache, monkeypatch):
    monkeypatch.setattr(sd, "_MAX_SD_BYTES", len(RAW))
    asset = dict(ASSET, name="pi" + suffix)
    if size is not None:
        asset["size"] = size
    if case == "digest":
        asset["digest"] = "sha256:" + sha(b"abc")
    if length == "actual":
        length = len(body)
    written = []

    def writer(path, *args, **kwargs):
        written.append(Path(path).read_bytes())
        return 0

    monkeypatch.setattr(sd, "write_image", writer)
    for previous in (False, True):
        if previous:
            old = {".img": b"old", ".zip": zipped(body=b"old"), ".img.xz": lzma.compress(b"old"),
                   ".img.gz": gzip.compress(b"old")}[suffix]
            serve(monkeypatch, answer(old, len(old)))
            first = take(tmp_path / "first", dict(ASSET, name=asset["name"]))
            assert Path(first.path).read_bytes() == b"old"
            drive_images._published.clear()
        before = snapshot(cache)
        reply = answer(body, length)
        if case == "redirect":
            reply.status_code = 302
            reply.headers["Location"] = "https://example.invalid/pi.img"
        get = serve(monkeypatch, reply)
        with monkeypatch.context() as patch:
            if case == "disk":
                patch.setattr(drive_images.tempfile, "mkstemp", Mock(side_effect=OSError()))
            if case == "zip-size":
                patch.setattr(zipfile.ZipExtFile, "read", forbidden)
            if case == "digest":
                patch.setattr(sd, "unpacked", forbidden)
            try:
                sd.flash_sd(PROFILE, asset, TARGET, print, confirmed=True, verify=False)
            except ValueError as exc:
                if case == "unknown":
                    assert "length" in str(exc)
            else:
                pytest.fail(f"writer received {written!r}")
        assert written == []
        assert snapshot(cache) == before
        if case in ("large-listing", "large-archive", "zero", "disk"):
            get.assert_not_called()
        else:
            get.assert_called_once()
            reply.close.assert_called_once()
        if case in ("unknown", "conflict", "redirect"):
            reply.raw.read.assert_not_called()
        if case in ("excess", "archive-excess"):
            reply.raw.read.assert_called_once_with(2)


@pytest.mark.parametrize("name, image, body", [
    ("Pi.IMG", "Pi.IMG", RAW), ("Pi.ImG.XZ", "Pi.ImG", lzma.compress(RAW)),
    ("Pi.iMg.Gz", "Pi.iMg", gzip.compress(RAW)), ("Pi.ZIP", "Pi.img", zipped()),
], ids=["raw", "xz", "gz", "zip"])
def test_records_and_offline_copy(tmp_path, monkeypatch, cache, name, image, body):
    monkeypatch.setattr(sd, "_MAX_SD_BYTES", len(RAW) + 1)
    asset = dict(ASSET, name=name, size=len(body), digest="sha256:" + sha(body))
    reply = answer(body)
    get = serve(monkeypatch, reply)
    progress, lines = [], []
    with TemporaryDirectory(dir=tmp_path) as job:
        got = take(Path(job), asset, line=lines.append, progress=progress.append)
        assert isinstance(got, fetch.KeptFile)
        assert Path(got.path) == Path(job) / image
        assert Path(got.path).read_bytes() == RAW
    get.assert_called_once_with(URL, headers={**sd._UA, "Accept-Encoding": "identity"},
                                timeout=60, stream=True, allow_redirects=False)
    reply.close.assert_called_once()
    assert progress[0] == 1 and max(progress) == 1
    if body != RAW:
        assert len(progress) == 2
        assert progress[-1] == (1 if name.endswith("ZIP") else min(1, len(RAW) / (3 * len(body))))
    assert not any("unverified" in line.lower() for line in lines)
    path, = cache.glob("*/" + image)
    record = downloads.record_of(str(path))
    expected = sha(body) if body != RAW else ""
    assert (got.name, got.size, got.sha256, got.archive) == (image, len(RAW), sha(RAW), expected)
    assert record == downloads.Record(URL, sha(RAW), len(RAW), got.kept_on,
                                     "" if expected else asset["digest"], "today",
                                     archive=expected, firmware=PROFILE, release="v1", build=name)
    assert set(snapshot(cache)) == {path.parent, path, Path(str(path) + ".meta")}
    drive_images._published.clear()
    for owner, method in (
        (requests, "get"), (sd, "discover_images"), (sd, "_github_release_assets"),
        (fetch, "open_url"), (sd, "unpacked"),
    ):
        monkeypatch.setattr(owner, method, forbidden)
    again = take(tmp_path / "offline", asset, False)
    assert again.from_kept and Path(again.path).read_bytes() == RAW
    assert (again.kept_on, again.sha256, again.archive, again.release) == (
        got.kept_on, got.sha256, got.archive, got.release)
    assert isinstance(take(tmp_path / "online", asset), fetch.KeptFile)


@pytest.mark.parametrize("change", [
    "image", "record", "address", "release", "profile", "stamp", "digest", "archive", "occupied",
])
def test_offline_refusal(tmp_path, cache, monkeypatch, change):
    body = gzip.compress(RAW)
    asset = dict(ASSET, name="pi.img.gz", digest="sha256:" + sha(body))
    serve(monkeypatch, answer(body, len(body)))
    take(tmp_path / "first", asset)
    drive_images._published.clear()
    monkeypatch.setattr(requests, "get", forbidden)
    path, = cache.glob("*/pi.img")
    job = tmp_path / "again"
    job.mkdir()
    profile = PROFILE
    if change == "image":
        path.write_bytes(b"other")
    elif change == "record":
        Path(str(path) + ".meta").write_bytes(b"broken")
    elif change == "address":
        asset["url"] += "?new"
    elif change == "release":
        asset["release"] = "other"
    elif change == "profile":
        profile = "pwnagotchi"
    elif change == "stamp":
        asset["updated_at"] = "later"
    elif change == "digest":
        asset["digest"] = "sha256:" + sha(RAW)
    elif change == "archive":
        record = downloads.record_of(str(path))
        downloads._write_record(str(path), record._replace(archive="bad"))
        del asset["digest"]
    elif change == "occupied":
        (job / "pi.img").write_bytes(b"mine")
    before = snapshot(job)
    result = take(job, asset, False, profile)
    assert isinstance(result, Refused) and not result.opened
    assert snapshot(job) == before


def test_pin_checks_image_only(tmp_path, monkeypatch, cache):
    body = lzma.compress(RAW)
    get = serve(monkeypatch, answer(body, len(body)))

    def pinned(job, pin, digest=""):
        job.mkdir()
        ref = FileRef("drive image", Expect("drive image", sha256=Sha256(pin)), "a.img.xz", URL,
                      digest=digest)
        return fetch.obtain(ref, purpose=fetch.Purpose.PI, into=str(job), network=True,
                            said=downloads.Said(build=ref.name), on_line=print)

    assert pinned(tmp_path / "wrong", sha(body), "sha256:" + sha(body)).why == "not fetched"
    assert not snapshot(cache)
    get.return_value = answer(body, len(body))
    assert pinned(tmp_path / "right", sha(RAW)).sha256 == sha(RAW)
    drive_images._published.clear()
    assert pinned(tmp_path / "again", sha(RAW)).sha256 == sha(RAW)
    assert get.call_count == 2


def test_work_copy_lives_through_verification(tmp_path, cache, monkeypatch):
    asset = dict(ASSET, name="pi.img.gz")
    body = gzip.compress(RAW)
    get = serve(monkeypatch, answer(body, len(body)))
    lines, copies = [], []

    def write(path, target, on_line, on_progress, **options):
        assert target is TARGET and options == dict(confirmed=True, before_open=forbidden)
        assert Path(path).read_bytes() == RAW
        copies.append(Path(path))
        return 0

    def verify(path, *args):
        assert Path(path) == copies[-1] and Path(path).read_bytes() == RAW
        return True

    monkeypatch.setattr(sd, "write_image", write)
    monkeypatch.setattr(sd, "verify_write", verify)
    for i in range(2):
        assert sd.flash_sd(PROFILE, asset, TARGET, lines.append, confirmed=True,
                           before_open=forbidden) == 0
        assert not copies[-1].parent.exists()
        assert any("unverified" in line.lower() for line in lines)
        lines.clear()
    assert copies[0] != copies[1]
    get.assert_called_once()
    drive_images._published.clear()
    get.return_value = answer(body, len(body))
    assert take(tmp_path / "fresh", asset).sha256 == sha(RAW)
    assert get.call_count == 2


@pytest.mark.parametrize("stop", [False, True], ids=["after-verify", "on-stop"])
def test_busy_image_preserves_flash_result(cache, monkeypatch, caplog, stop):
    engine = FlashEngine()
    serve(monkeypatch, answer(RAW, len(RAW)))
    lines = []

    def write(path, target, on_line, on_progress, *, confirmed, before_open):
        if stop:
            held.enter_context(open(path, "rb"))
            assert engine.cancel(target.device) == "asked"
        before_open()
        assert not stop
        return 0

    def verify(path, *args):
        return held.enter_context(open(path, "rb")).read() == RAW

    if os.name != "nt":
        # POSIX permits unlinking an open file. Simulate the Windows sharing error.
        def busy(folder):
            raise PermissionError(folder.name)

        monkeypatch.setattr(TemporaryDirectory, "cleanup", busy)
    monkeypatch.setattr(sd, "write_image", write)
    monkeypatch.setattr(sd, "verify_write", verify)
    with ExitStack() as held:
        ok = engine.flash_sd_image(PROFILE, ASSET, TARGET.device,
                                   lambda pct, line: lines.append(line), confirmed=True,
                                   expected_target={"device": TARGET.device})
    if stop:
        assert ok is False
        assert lines[-1] == "Cancelled. Nothing was written."
    else:
        assert ok is True
        assert "[sd] verification passed" in lines
        assert lines[-1].endswith("SD card is ready")
    assert "temporary SD image folder could not be removed" in caplog.text
    assert str(cache) not in caplog.text
    assert all(str(cache) not in line and "flash failed" not in line for line in lines)


@pytest.mark.parametrize("same", [False, True])
def test_two_jobs(tmp_path, monkeypatch, same):
    start = threading.Barrier(2)
    bodies = [gzip.compress(b"one"), gzip.compress(b"two")]
    get = Mock(side_effect=lambda url, **kwargs: answer(bodies[int(url[-1])], len(bodies[0])))
    monkeypatch.setattr(requests, "get", get)

    def job(index):
        release = 0 if same else index
        asset = dict(ASSET, name="pi.img.gz", url=URL + str(release), release=str(release))
        start.wait()
        return take(tmp_path / str(index), asset)

    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(job, [0, 1])
    assert first.path != second.path
    assert Path(first.path).read_bytes() == b"one"
    assert Path(second.path).read_bytes() == (b"one" if same else b"two")
    assert get.call_count == (1 if same else 2)


@pytest.mark.parametrize("tag", ["v1", ""])
def test_discovery_retains_only_known_facts(monkeypatch, tag):
    listed = dict(name="pi.img", browser_download_url=URL, digest="sha256:" + sha(RAW),
                  updated_at="today", size=len(RAW))
    release = {"assets": [listed, {"name": "other.zip", "browser_download_url": URL}]}
    if tag:
        release["tag_name"] = tag
    serve(monkeypatch, answer(json.dumps(release).encode()))
    one, two = sd.discover_images(PROFILE, print)
    assert one == dict(ASSET, release=tag, size=len(RAW), digest=listed["digest"])
    assert two == dict(name="other.zip", url=URL, release=tag)


def test_reject_names_before_disk_or_request(tmp_path, monkeypatch):
    monkeypatch.setattr(sd, "sd_cache_dir", forbidden)
    for name in ("other.bin", "NUL.img.gz", "../pi.img"):
        asset = dict(ASSET, name=name)
        result = sd.obtain_image(PROFILE, asset, str(tmp_path), print, network=True)
        assert isinstance(result, Refused)
        if name == "other.bin":
            assert result.why == "not allowed"
            assert result.reason == "unsupported archive format: other.bin"


def test_empty_listing_cannot_reuse_a_kept_archive(tmp_path, monkeypatch):
    body = gzip.compress(RAW)
    asset = dict(ASSET, name="pi.img.gz")
    get = serve(monkeypatch, answer(body, len(body)))
    assert take(tmp_path / "first", asset).sha256 == sha(RAW)
    result = take(tmp_path / "again", dict(asset, size=0))
    assert isinstance(result, Refused) and result.why == "not fetched"
    get.assert_called_once()
