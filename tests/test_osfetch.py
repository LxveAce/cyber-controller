"""Drive image downloads, job copies and verification with in-memory HTTP responses."""
from __future__ import annotations

import hashlib
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

import pytest
import requests

from src.core import downloads, tails
from src.core import os_catalog as catalog
from src.core.backends import sd_backend as sd
from src.core.firmware import drive_images, fetch
from src.core.firmware.fetch import KeptFile, Purpose
from src.core.firmware.outcome import Refused
from src.core.firmware.plan import Expect, FileRef
from src.core.firmware.schema import Sha256

URL = "https://download.tails.net/current/disk.img"
IMAGE = FileRef("drive image", Expect("drive image"), "disk.img", URL)
SAID = downloads.Said(firmware="tails", release="7", build=IMAGE.name, updated_at="stamp")
HASH = hashlib.sha256(b"abc").hexdigest()
PURPOSES = [Purpose.OS, Purpose.TAILS]


def forbidden(*args, **kwargs):
    pytest.fail("unexpected request or drive access")


@pytest.fixture(autouse=True)
def stores(tmp_path, monkeypatch):
    def cache(name, on_line=None):
        folder = tmp_path / name
        folder.mkdir(exist_ok=True)
        return str(folder)

    monkeypatch.setattr(sd, "private_cache_dir", cache)
    monkeypatch.setattr(sd, "detect_sd_cards", forbidden)
    monkeypatch.setattr(sd, "write_image", forbidden)
    monkeypatch.setattr(sd, "verify_write", forbidden)
    monkeypatch.setattr(requests, "get", forbidden)
    monkeypatch.setattr(catalog, "_gpg", forbidden)


def response(body=b"abc", status=200, **headers):
    answer = requests.Response()
    answer.status_code = status
    answer.headers.update(headers)
    answer.raw = BytesIO(body)
    answer.raw.read = Mock(wraps=answer.raw.read)
    answer.close = Mock(wraps=answer.close)
    return answer


def serve(monkeypatch, *answers):
    get = Mock(side_effect=answers)
    monkeypatch.setattr(requests, "get", get)
    return get


def obtain(job, purpose=Purpose.OS, *, ref=IMAGE, said=SAID, network=True, **options):
    job.mkdir(exist_ok=True)
    return fetch.obtain(ref, purpose=purpose, into=str(job), network=network,
                        said=said, on_line=lambda line: None, **options)


def kept(tmp_path, purpose):
    identity = [purpose.name, IMAGE.role, URL, SAID.firmware, SAID.release, SAID.build]
    key = hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()[:32]
    root = "os_tails" if purpose == Purpose.OS else "tails_images"
    return tmp_path / root / key / IMAGE.name


def entry():
    return replace(catalog.get_image("tails"), pinned={"version": "7", "image_url": URL})


def test_preparation_records_the_image_before_handing_it_to_the_job(tmp_path, monkeypatch):
    serve(monkeypatch, response())
    job = tmp_path / "job"
    job.mkdir()
    prepared = catalog.prepare_os_image(entry(), str(job), print, online=False)
    assert Path(prepared.image_path) == job / IMAGE.name
    record = downloads.record_of(str(kept(tmp_path, Purpose.OS)))
    assert record is not None
    assert (record.address, record.size, record.sha256) == (URL, 3, HASH)


@pytest.mark.parametrize("purpose", PURPOSES)
def test_missing_offline(tmp_path, purpose):
    assert obtain(tmp_path / "job", purpose, network=False).why == "not kept"


@pytest.mark.parametrize("purpose", PURPOSES)
@pytest.mark.parametrize("case", [
    "listed", "declared", "streamed", "conflict", "short", "zero", "empty", "encoded",
    "unknown", "digest", "pin", "disk", "close", "busy", "install",
])
def test_failed_download_leaves_nothing_and_preserves_old_pair(
        tmp_path, monkeypatch, purpose, case):
    monkeypatch.setattr(sd, "_MAX_SD_BYTES", 4)
    monkeypatch.setattr(downloads, "MOST_KEPT_BYTES", 1)
    path = kept(tmp_path, purpose)
    root = path.parent.parent
    job = tmp_path / "job"
    ref = replace(IMAGE, size={"listed": 4, "conflict": 2, "zero": 0}.get(case))
    if case == "digest":
        ref = replace(ref, digest="sha256:" + HASH)
    if case == "pin":
        ref = replace(ref, expect=Expect(ref.role, sha256=Sha256(HASH)))
    for previous in (False, True):
        if previous:
            serve(monkeypatch, response(b"old"))
            assert isinstance(obtain(tmp_path / "first", purpose), KeptFile)
            drive_images._published.clear()
        before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
        body = {"streamed": b"12345678", "short": b"12", "empty": b""}.get(case, b"123")
        answer = response(body)
        if case in ("declared", "conflict", "short"):
            answer.headers["Content-Length"] = "4" if case == "declared" else "3"
        if case == "encoded":
            answer.headers["Content-Encoding"] = "gzip"
        get = serve(monkeypatch, answer)
        with monkeypatch.context() as patch:
            if case == "disk":
                patch.setattr(downloads, "_write_record", Mock(side_effect=OSError(28, "full")))
            if case == "close":
                answer.close.side_effect = OSError("private details")
            if case == "busy":
                patch.setattr(downloads, "_replace", Mock(side_effect=PermissionError(13, "busy")))
            if case == "install":
                publish = downloads._replace

                def fail_record(source, target):
                    if target.endswith(".meta"):
                        raise OSError(28, "full")
                    publish(source, target)

                patch.setattr(downloads, "_replace", fail_record)
            result = obtain(job, purpose, ref=ref, require_length=case == "unknown")
        assert result.why == "not fetched" and not result.opened
        assert ref.name in result.reason and path.parent.name not in result.reason
        assert "private details" not in result.reason
        assert not list(job.iterdir())
        assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before
        assert list(root.iterdir()) == ([path.parent] if previous else [])
        assert get.call_count == (0 if case in ("listed", "zero") else 1)
        if get.called:
            answer.close.assert_called_once()
        if case in ("listed", "declared", "conflict", "zero", "unknown", "encoded"):
            answer.raw.read.assert_not_called()
        if case == "streamed":
            answer.raw.read.assert_called_once_with(4)


@pytest.mark.parametrize("purpose", PURPOSES)
def test_restart_checks_identity_and_bytes_without_network(tmp_path, monkeypatch, purpose):
    answer = response()
    get = serve(monkeypatch, answer)
    path = kept(tmp_path, purpose)
    with TemporaryDirectory(dir=tmp_path) as folder:
        result = obtain(Path(folder), purpose, ref=replace(IMAGE, size=3), require_length=True)
        assert Path(result.path).read_bytes() == path.read_bytes() == b"abc"
        assert not path.samefile(result.path)
        record = downloads.record_of(str(path))
        assert record == downloads.Record(URL, HASH, 3, result.kept_on, updated_at="stamp",
                                          firmware="tails", release="7", build=IMAGE.name)
    get.assert_called_once_with(URL, stream=True, timeout=120 if purpose == Purpose.OS else 60,
                                allow_redirects=False, headers={"Accept-Encoding": "identity"})
    answer.close.assert_called_once()
    drive_images._published.clear()
    monkeypatch.setattr(requests, "get", forbidden)
    monkeypatch.setattr(tails, "try_fetch_latest", forbidden)
    job = tmp_path / "job"
    again = obtain(job, purpose, network=False)
    assert again.from_kept and again.sha256 == HASH and again.size == 3
    assert again.release == "7" and again.name == IMAGE.name
    assert Path(again.path).read_bytes() == b"abc"
    assert obtain(job, purpose, network=False).why == "not fetched"
    assert Path(again.path).read_bytes() == b"abc"
    other = tmp_path / "other"
    for facts in (SAID._replace(release="8"), SAID._replace(build="other")):
        assert obtain(other, purpose, network=False, said=facts).why == "not kept"
    for ref in (replace(IMAGE, size=2), replace(IMAGE, digest="sha256:" + "0" * 64),
                replace(IMAGE, expect=Expect(IMAGE.role, sha256=Sha256("0" * 64)))):
        assert obtain(other, purpose, network=False, ref=ref).why == "not the file"
    assert obtain(other, purpose, network=False,
                  said=SAID._replace(updated_at="later")).why == "not the file"
    for field in ("address", "firmware", "build", "release", "archive"):
        downloads._write_record(str(path), record._replace(**{field: "other"}))
        assert obtain(other, purpose, network=False).why == "not the file"
    downloads._write_record(str(path), record)
    path.write_bytes(b"xyz")
    assert obtain(other, purpose, network=False).why == "changed"
    Path(str(path) + ".meta").unlink()
    assert obtain(other, purpose, network=False).why == "not kept"
    assert not list(other.iterdir())


@pytest.mark.parametrize("purpose", PURPOSES)
def test_cache_and_work_folders_stay_separate(tmp_path, monkeypatch, purpose):
    path = kept(tmp_path, purpose)
    root = path.parent.parent
    root.mkdir()
    old = root / IMAGE.name
    old.write_bytes(b"loose")
    job = tmp_path / "job"
    assert obtain(job, purpose, network=False).why == "not kept"
    assert obtain(root, purpose).why == "not fetched"
    path.parent.mkdir()
    assert obtain(path.parent, purpose).why == "not fetched"
    islink = fetch.os.path.islink
    for link in (path.parent, job):
        with monkeypatch.context() as patch:
            patch.setattr(fetch.os.path, "islink", lambda p: Path(p) == link or islink(p))
            assert obtain(job, purpose).why == "not fetched"
    assert not list(job.iterdir())
    assert not list(path.parent.iterdir())
    assert old.read_bytes() == b"loose"


def test_empty_cache_cannot_be_the_work_folder(tmp_path):
    root = kept(tmp_path, Purpose.OS).parent.parent
    assert obtain(root, network=False).why == "not fetched"
    assert not list(root.iterdir())


def test_old_parts_are_cleaned_only_under_the_image_root(tmp_path, monkeypatch):
    root = kept(tmp_path, Purpose.OS).parent.parent
    store = tmp_path / "firmware"
    monkeypatch.setattr(downloads, "folder", lambda: str(store))
    part = Path("old") / "0123456789abcdef.part"
    for folder in (root, store):
        (folder / part).parent.mkdir(parents=True)
        (folder / part).write_bytes(b"partial")
        os.utime(folder / part, (1, 1))
    serve(monkeypatch, response())
    assert obtain(tmp_path / "job").sha256 == HASH
    assert not (root / part).exists()
    assert (store / part).read_bytes() == b"partial"


def test_stop_between_copy_pieces_prevents_the_next_read(tmp_path, monkeypatch):
    serve(monkeypatch, response(b"x" * (1024 * 1024 + 1)))
    job = tmp_path / "job"
    job.mkdir()
    stop = threading.Event()
    reads = []

    def watch_copy(path, mode):
        source = open(path, mode)
        if mode == "rb":
            read = source.read

            def first_piece(count):
                piece = read(count)
                reads.append(len(piece))
                stop.set()
                return piece

            source.read = first_piece
        return source

    monkeypatch.setattr(drive_images, "open", watch_copy, raising=False)
    with pytest.raises(RuntimeError, match="cancelled"):
        catalog.prepare_os_image(entry(), str(job), print, online=False, cancelled=stop.is_set)
    assert reads == [1024 * 1024]
    assert not list(job.iterdir())


@pytest.mark.parametrize("purpose", PURPOSES)
def test_online_reuse_refresh_and_repair(tmp_path, monkeypatch, purpose):
    get = serve(monkeypatch, response(), response(b"new"), response(b"fix"))
    assert obtain(tmp_path / "first", purpose).sha256 == HASH
    drive_images._published.clear()
    for i, ref in enumerate((replace(IMAGE, digest="sha256:" + HASH),
                             replace(IMAGE, expect=Expect(IMAGE.role, sha256=Sha256(HASH))))):
        assert obtain(tmp_path / str(i), purpose, ref=ref).sha256 == HASH
    assert get.call_count == 1
    for job in ("fresh", "again"):
        assert Path(obtain(tmp_path / job, purpose).path).read_bytes() == b"new"
    assert get.call_count == 2
    path = kept(tmp_path, purpose)
    path.write_bytes(b"bad")
    assert Path(obtain(tmp_path / "repair", purpose).path).read_bytes() == b"fix"
    assert get.call_count == 3 and path.read_bytes() == b"fix"
    assert downloads.record_of(str(path)).sha256 == hashlib.sha256(b"fix").hexdigest()


@pytest.mark.parametrize("checksums", [False, True])
def test_retry_replaces_rejected_downloads_then_reuses_them(tmp_path, monkeypatch, checksums):
    image = entry()
    if checksums:
        image.verify_model = "checksums_sig"
        image.pinned["checksums_url"] = "https://cdimage.kali.org/SHA256SUMS"
        wrong = ("0" * 64 + "  disk.img\n").encode()
        right = f"{HASH}  disk.img\n".encode()
        get = serve(monkeypatch, response(), response(wrong), response(), response(right))
        per_attempt = 2
    else:
        image.pinned["sha256"] = HASH
        get = serve(monkeypatch, response(b"bad"), response())
        per_attempt = 1
    job = tmp_path / "job"
    job.mkdir()
    with pytest.raises(ValueError, match="SHA-256 does not match"):
        catalog.prepare_os_image(image, str(job), print, online=False)
    assert get.call_count == per_attempt
    assert not list(job.iterdir())
    root = kept(tmp_path, Purpose.OS).parent.parent
    assert len(list(root.rglob("*.meta"))) == per_attempt
    for _ in range(2):
        with TemporaryDirectory(dir=tmp_path) as folder:
            result = catalog.prepare_os_image(image, folder, print, online=False)
            assert result.digest == HASH and result.verification == "sha256"
        assert get.call_count == 2 * per_attempt


def test_stop_during_verification_preserves_reuse(tmp_path, monkeypatch):
    get = serve(monkeypatch, response())
    image = entry()
    image.pinned["sha256"] = HASH
    job = tmp_path / "job"
    job.mkdir()
    stop = threading.Event()

    def on_line(line):
        if "SHA-256 MATCH" in line:
            stop.set()

    with pytest.raises(RuntimeError, match="cancelled"):
        catalog.prepare_os_image(image, str(job), on_line, online=False, cancelled=stop.is_set)
    assert stop.is_set() and not list(job.iterdir())
    assert catalog.prepare_os_image(image, str(job), print, online=False).digest == HASH
    assert get.call_count == 1


def test_local_refusal_and_disk_errors_do_not_report_bad_downloads(tmp_path, monkeypatch):
    monkeypatch.setattr(drive_images, "failed_check", forbidden)
    image = entry()
    image.pinned["sha256"] = HASH
    local = tmp_path / "mine.img"
    local.write_bytes(b"other")
    with pytest.raises(ValueError, match="SHA-256 does not match"):
        catalog.prepare_os_image(image, str(tmp_path), print, network=False, local_image=str(local))
    with pytest.raises(ValueError, match="No matching copy"):
        catalog.prepare_os_image(image, str(tmp_path), print, network=False)
    serve(monkeypatch, response())
    error = OSError("busy")
    monkeypatch.setattr(catalog, "check_os_image", Mock(side_effect=error))
    with pytest.raises(OSError) as raised:
        catalog.prepare_os_image(image, str(tmp_path), print, online=False)
    assert raised.value is error


def test_late_failure_drops_matching_bytes_only(tmp_path, monkeypatch):
    get = serve(monkeypatch, response(), response(), response(b"new"), response(b"fix"))
    old = obtain(tmp_path / "old")
    assert obtain(tmp_path / "other", Purpose.TAILS).sha256 == old.sha256
    replacement = replace(IMAGE, digest="sha256:" + hashlib.sha256(b"new").hexdigest())
    new = obtain(tmp_path / "new", ref=replacement)
    drive_images.failed_check(old)
    drive_images.failed_check(old)
    assert obtain(tmp_path / "again").sha256 == new.sha256
    assert get.call_count == 3
    assert obtain(tmp_path / "offline", Purpose.TAILS, network=False).sha256 == old.sha256
    assert obtain(tmp_path / "retry", Purpose.TAILS).sha256 != old.sha256
    assert get.call_count == 4


def test_concurrent_jobs_get_distinct_copies(tmp_path, monkeypatch):
    start = threading.Barrier(2)
    get = serve(monkeypatch, response())

    def run(job):
        start.wait()
        return Path(obtain(tmp_path / job).path)

    with ThreadPoolExecutor(2) as pool:
        a, b = pool.map(run, ("a", "b"))
    assert get.call_count == 1 and not a.samefile(b)
    a.write_bytes(b"new")
    assert b.read_bytes() == b"abc"


def test_catalogue_and_feed_cannot_supply_each_other(tmp_path, monkeypatch):
    info = dict(url=URL, version="7", size=3)
    serve(monkeypatch, response(), response(b"xyz"))
    assert obtain(tmp_path / "one").sha256 == HASH
    job = tmp_path / "two"
    job.mkdir()
    assert tails.obtain_image(info, str(job), print, network=False).why == "not kept"
    assert tails.obtain_image(info, str(job), print, network=True).sha256 != HASH
    assert obtain(tmp_path / "three", network=False).sha256 == HASH
    assert kept(tmp_path, Purpose.TAILS).read_bytes() == b"xyz"
    assert obtain(tmp_path / "four", Purpose.OS, network=False,
                  ref=replace(IMAGE, url=URL + "?other")).why == "not kept"


@pytest.mark.parametrize("purpose", PURPOSES)
def test_refusals_and_redirect_limit(tmp_path, monkeypatch, purpose):
    job = tmp_path / "job"
    for ref in (replace(IMAGE, member="member"), replace(IMAGE, else_from=(URL,))):
        with pytest.raises(ValueError):
            obtain(job, purpose, ref=ref)
    for ref in (replace(IMAGE, expect=Expect("signature")), replace(IMAGE, role="signature"),
                replace(IMAGE, url="http://tails.net/disk.img")):
        assert obtain(job, purpose, ref=ref).why == "not allowed"
    for where in (Purpose.PI, Purpose.ORBIC):
        assert obtain(job, where).why == "not allowed"
    assert obtain(job, said=SAID._replace(firmware="unknown")).why == "not allowed"
    assert obtain(job, Purpose.TAILS, ref=FileRef("signature", Expect("signature"),
                                                "disk.sig", URL)).why == "not allowed"
    outside = response(status=302, Location="https://example.invalid/disk.img")
    refused = response(status=500)
    hops = [response(status=302, Location="/next") for _ in range(8)]
    get = serve(monkeypatch, outside, refused, requests.Timeout("private"), *hops)
    assert obtain(job, purpose).why == "not allowed"
    assert obtain(job, purpose).reason == "The server refused the download."
    assert obtain(job, purpose).reason == "The download failed. Check the connection."
    assert isinstance(obtain(job, purpose), Refused)
    assert get.call_count == 11
    for answer in (outside, refused, *hops):
        answer.close.assert_called_once()
        answer.raw.read.assert_not_called()


def test_image_root_and_firmware_room(tmp_path, monkeypatch):
    assert downloads.MOST_KEPT_BYTES == 2 * 1024**3
    root = tmp_path / "images"
    root.mkdir()
    for path in (root / "x", tmp_path / "y" / "x", root / "a" / "b" / "x"):
        with pytest.raises(downloads.Refused) as refused:
            downloads.keep(forbidden, str(path), URL, SAID, 3, print, image_root=str(root))
        assert str(refused.value) == downloads.not_a_name("x")
    monkeypatch.setattr(downloads, "folder", lambda: str(tmp_path))
    monkeypatch.setattr(downloads, "_kept_bytes", lambda *_: downloads.MOST_KEPT_BYTES)
    with pytest.raises(downloads.Refused, match="2 GB"):
        downloads.keep(forbidden, str(tmp_path / "fw.bin"), URL, downloads.Said(size=1), 3, print)
    serve(monkeypatch, response())
    assert obtain(tmp_path / "job").sha256 == HASH


@pytest.mark.parametrize("stage", ["before", "body", "copy", "publish", "optional"])
def test_stop_leaves_no_job_copy(tmp_path, monkeypatch, stage):
    stop = threading.Event()
    job = tmp_path / "job"
    job.mkdir()
    image = entry()
    image.pinned["sig_url"] = URL + ".sig"
    first, second = response(), response()
    get = serve(monkeypatch, first, second)
    if stage == "body":
        first.raw.read.side_effect = lambda count: stop.set() or b"a"
    if stage in ("publish", "optional"):
        write = downloads._write_record

        def record(path, facts):
            write(path, facts)
            if facts.address == (URL if stage == "publish" else URL + ".sig"):
                stop.set()

        monkeypatch.setattr(downloads, "_write_record", record)

    def cancelled():
        return stop.is_set() or stage == "copy" and (job / IMAGE.name).exists()

    def phase(name):
        if name == "fetch" and stage == "before":
            stop.set()

    with pytest.raises(RuntimeError, match="cancelled"):
        catalog.prepare_os_image(image, str(job), print, online=False, cancelled=cancelled,
                                 on_phase=phase)
    assert get.call_count == {"before": 0, "optional": 2}.get(stage, 1)
    assert not list(job.iterdir())
    assert not list(tmp_path.rglob("*.part*"))
    if stage in ("before", "publish", "body"):
        assert not kept(tmp_path, Purpose.OS).exists()
    if stage == "body":
        assert first.raw.read.call_count == 1


@pytest.mark.parametrize("image_id", ["kali", "parrot", "arch"])
def test_reverify_exact_signed_bytes_offline(tmp_path, monkeypatch, image_id):
    image = catalog.get_image(image_id)
    image.pinned["sha256"] = "0" * 64
    name = image.pinned["image_url"].split("/")[-1]
    sums = f"{HASH}  {name}\r\n".encode()
    answers = [response()]
    if image_id != "arch":
        answers.append(response(sums))
    if image_id != "parrot":
        answers.append(response(b"sig"))
    get = serve(monkeypatch, *answers)
    valid = True

    def verify(path, *args):
        assert Path(path).read_bytes() == (b"abc" if image_id == "arch" else sums)
        if image_id != "parrot":
            assert Path(args[0]).read_bytes() == b"sig"
        return valid

    monkeypatch.setattr(catalog, "verify_gpg_detached", verify)
    monkeypatch.setattr(catalog, "verify_gpg_clearsigned", verify)
    for online in (True, False):
        with TemporaryDirectory(dir=tmp_path) as job:
            result = catalog.prepare_os_image(image, job, print, online=not online, network=online)
            assert result.verification == "signature" and result.digest == HASH
            assert Path(result.image_path) == Path(job) / name
        assert get.call_count == len(answers)
        monkeypatch.setattr(requests, "get", forbidden)
    valid = False
    with TemporaryDirectory(dir=tmp_path) as job, pytest.raises(ValueError, match="NOT valid"):
        catalog.prepare_os_image(image, job, print, network=False)


def test_required_list_and_optional_signature(tmp_path, monkeypatch):
    image = catalog.get_image("kali")
    image.pinned["sha256"] = HASH
    name = image.pinned["image_url"].split("/")[-1]
    monkeypatch.setattr(downloads, "MOST_JSON_BYTES", 2)
    serve(monkeypatch, response(), response(b"big"))
    with TemporaryDirectory(dir=tmp_path) as job, pytest.raises(ValueError, match="SHA256SUMS"):
        catalog.prepare_os_image(image, job, print, online=False)
    listing = f"{HASH}  {name}".encode()
    monkeypatch.setattr(downloads, "MOST_JSON_BYTES", len(listing))
    serve(monkeypatch, response(listing), response(status=404))
    lines = []
    with TemporaryDirectory(dir=tmp_path) as job:
        result = catalog.prepare_os_image(image, job, lines.append, online=False)
        assert result.verification == "sha256"
    assert any("could not fetch SHA256SUMS signature (The server refused" in s for s in lines)


@pytest.mark.parametrize("image_id, warning", [("arch", "signature"), ("parrot", "signed hashes")])
def test_absent_optional_proof_warns_and_still_checks_checksum(
        tmp_path, monkeypatch, image_id, warning):
    image = catalog.get_image(image_id)
    image.pinned["sha256"] = HASH
    get = serve(monkeypatch, response(), response(status=404))
    for network in (True, False):
        lines = []
        with TemporaryDirectory(dir=tmp_path) as job:
            prepared = catalog.prepare_os_image(image, job, lines.append, online=False,
                                                network=network)
            assert prepared.verification == "sha256"
            assert any("could not fetch" in line and warning in line for line in lines)
        assert get.call_count == 2
    image.pinned["sha256"] = "0" * 64
    with TemporaryDirectory(dir=tmp_path) as job, pytest.raises(ValueError, match="SHA-256"):
        catalog.prepare_os_image(image, job, print, network=False)


def test_local_bypass_suffix_and_last_measurement(tmp_path, monkeypatch):
    local = tmp_path / "mine.img"
    local.write_bytes(b"abc")
    assert catalog.prepare_os_image(entry(), str(tmp_path), print, local_image=str(local),
                                    network=False).verification == "unverified"
    wrong = entry()
    wrong.pinned["image_url"] = URL + ".iso"
    with pytest.raises(ValueError, match="img"):
        catalog.prepare_os_image(wrong, str(tmp_path), print, online=False)
    assert isinstance(tails.obtain_image({"url": URL + ".iso"}, str(tmp_path), print,
                                         network=True), Refused)
    serve(monkeypatch, response())

    def change(*args, **kwargs):
        Path(args[2]).write_bytes(b"xyz")
        return "signature"

    monkeypatch.setattr(catalog, "check_os_image", change)
    with pytest.raises(ValueError, match="changed"):
        catalog.prepare_os_image(entry(), str(tmp_path), print, online=False)


@pytest.mark.parametrize("size", [None, 0, -1, True, 2.5, "2"])
def test_unknown_feed_facts(tmp_path, monkeypatch, size):
    serve(monkeypatch, response())
    info = dict(url=URL + ".IMG?query#fragment", version="?", size=size)
    result = tails.obtain_image(info, str(tmp_path), print, network=True)
    assert result.name == "disk.img.IMG" and result.release == ""


@pytest.mark.parametrize("purpose", PURPOSES)
@pytest.mark.parametrize("proof", ["valid", "bad", "person", "feed", "none", "held"])
def test_cli_work_folder_and_proofs(tmp_path, monkeypatch, capsys, caplog, purpose, proof):
    disk = dict(device="fake-disk", name="Test", identity="one", size=4096, removable=True,
                labels_known=True, bus="USB", system=False, boot=False)
    monkeypatch.setattr(sd, "detect_sd_cards", lambda line: [disk])
    monkeypatch.setattr(sd, "raw_write_permission_reason", lambda: "")
    info = dict(url=URL, version="7", size=3)
    if proof != "none":
        info["sha256"] = HASH if proof in ("feed", "bad", "held") else "0" * 64
    monkeypatch.setattr(tails, "try_fetch_latest", lambda line: info)
    image = entry()
    image.pinned["sha256"] = HASH if proof == "person" else info.get("sha256")
    monkeypatch.setattr(catalog, "get_image", lambda image_id: image)
    result = {"valid": True, "bad": False}.get(proof)
    monkeypatch.setattr(catalog, "verify_gpg_detached", lambda *args: result)
    monkeypatch.setattr(tails, "verify_gpg", lambda *args: result)
    serve(monkeypatch, response())
    seen = []

    def check(path):
        copy = Path(path)
        assert copy.parent.parent == tmp_path / "os_work"
        assert copy.read_bytes() == b"abc"
        seen.append(copy)

    monkeypatch.setattr(sd, "write_image", lambda path, *a, **k: check(path) or 0)
    monkeypatch.setattr(sd, "verify_write", lambda path, *a: check(path) or True)
    if proof == "held":
        def busy(folder):
            assert len(seen) == 2 and seen[1].parent == Path(folder.name)
            raise PermissionError("image still open")

        monkeypatch.setattr(TemporaryDirectory, "cleanup", busy)
    args = dict(target=disk["device"], sig="proof.sig", assume_yes=True)
    if purpose == Purpose.OS:
        rc = catalog.run_os_flash_cli("tails", offline=True, **args)
    else:
        rc = tails.run_flash_cli(sha256=HASH if proof == "person" else None, **args)
    assert rc == int(proof == "bad")
    assert len(seen) == (0 if proof == "bad" else 2)
    if proof == "held":
        assert "temporary OS image folder could not be removed" in caplog.text
    else:
        assert not list((tmp_path / "os_work").iterdir())
    assert ("UNVERIFIED" in capsys.readouterr().out) == (proof == "none")
