import hashlib
import os
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import zipfile
from dataclasses import FrozenInstanceError, replace
from email.message import Message
from io import BytesIO
from pathlib import Path
from urllib.response import addinfourl

import pytest

from src.core import backup, downloads, firmware_files, flash_core, kept_files
from src.core.firmware import fetch
from src.core.firmware.outcome import Refused
from src.core.firmware.plan import Expect, FileRef
from src.core.firmware.schema import Sha256
from tests.github_stand_in import Answer, serve


def sha(body):
    return Sha256(hashlib.sha256(body).hexdigest())


URL = "https://github.com/example/files/app.uf2"
OTHER = "https://raw.githubusercontent.com/example/files/app.uf2"
OFF_LIST = "https://outside.example/file"
BODY = b"chosen firmware"
APP = FileRef("app", Expect("uf2"), "app.uf2", URL)
BUILD = downloads.Said(firmware="personal", release="v3", build="small", chip="rp2040",
                       label="A small board", updated_at="2026-04-01T00:00:00Z")
OPENER = flash_core._OPENER


@pytest.fixture(autouse=True)
def github(data_root, monkeypatch):
    monkeypatch.setattr(flash_core, "_downloaded_paths", {})
    monkeypatch.setattr(kept_files, "secure_dir", lambda path: None)
    monkeypatch.setattr(kept_files, "secure_file", lambda path: None)
    return serve(monkeypatch, {URL: BODY})


@pytest.fixture
def work(tmp_path):
    path = tmp_path / "work"
    path.mkdir()
    return path


def obtain(work, ref=APP, *, network=True, said=downloads.Said(), on_line=lambda line: None):
    return fetch.obtain(ref, purpose=fetch.Purpose.FIRMWARE, into=str(work), network=network,
                        said=said, on_line=on_line)


def refused(result, why):
    assert isinstance(result, Refused)
    assert result.why == why and not result.opened
    assert result.reason and "https:" not in result.reason and "Traceback" not in result.reason


def stored():
    folder = Path(downloads.folder())
    return {p.name: p.read_bytes() for p in folder.iterdir()}


@pytest.mark.parametrize("first", ["src.core.firmware.fetch", "src.core.flash_core"])
def test_import_in_either_order(first):
    code = f"""
import sys, socket
def forbidden(*args):
    raise AssertionError("unexpected connection")
socket.socket.connect = forbidden
import {first}
from src.core.firmware import fetch
from src.core import flash_core
assert flash_core.fetch.obtain is fetch.obtain
assert 'src.core.firmware.plan' not in sys.modules
assert 'src.core.firmware.request' not in sys.modules
"""
    subprocess.run([sys.executable, "-B", "-c", code], check=True, timeout=60)


def test_only_a_checked_file_can_be_handed_on(work):
    with pytest.raises(TypeError):
        fetch.KeptFile("file", APP.name, APP.role, sha(BODY), len(BODY), "", "", False, "")
    file = obtain(work)
    assert isinstance(file, fetch.KeptFile) and not hasattr(file, "__dict__")
    with pytest.raises(TypeError):
        replace(file, name="other")
    with pytest.raises(FrozenInstanceError):
        file.path = "other"
    with pytest.raises(TypeError):
        file.__setstate__([])


@pytest.mark.parametrize("said", [
    downloads.Said(size=0), downloads.Said(digest="sha256:" + sha(BODY)),
    downloads.Said(pin=sha(BODY)),
])
def test_only_the_ref_can_say_the_size_digest_and_pin(work, github, said):
    with pytest.raises(ValueError):
        obtain(work, said=said)
    assert not github.asked and not list(work.iterdir())


@pytest.mark.parametrize("previous", [False, True])
@pytest.mark.parametrize("wrong", ["pin", "digest", "short", "large"])
def test_refused_download_preserves_the_store(monkeypatch, github, work, tmp_path, previous, wrong):
    if previous:
        github.files[OTHER] = b"earlier"
        assert isinstance(obtain(tmp_path, replace(APP, url=OTHER)), fetch.KeptFile)
    before = stored()
    assert set(before) == ({APP.name, APP.name + ".meta"} if previous else set())
    ref = replace(APP, else_from=(OTHER,))
    if wrong == "pin":
        ref = replace(ref, expect=Expect("uf2", sha256=sha(b"different")))
    if wrong == "digest":
        ref = replace(ref, digest="sha256:" + sha(b"different"))
    if wrong == "short":
        ref = replace(ref, size=len(BODY) + 1)
    if wrong == "large":
        monkeypatch.setattr(downloads, "MOST_FILE_BYTES", len(BODY) - 1)
    github.asked.clear()
    result = obtain(work, ref)
    refused(result, "not fetched")
    assert github.asked == [URL]
    assert stored() == before and not list(work.iterdir())


def test_offline_copy_after_restart_uses_the_record(work, tmp_path, github):
    lines = []
    first = obtain(tmp_path, said=BUILD, on_line=lines.append)
    record = downloads.kept_as(APP.name)
    assert not first.from_kept and lines
    assert (record.firmware, record.build, record.chip, record.label, record.updated_at) == (
        BUILD.firmware, BUILD.build, BUILD.chip, BUILD.label, BUILD.updated_at)
    flash_core._downloaded_paths.clear()
    github.asked.clear()
    result = obtain(work, network=False, said=BUILD._replace(release=""))
    assert github.asked == []
    assert isinstance(result, fetch.KeptFile) and result.from_kept
    assert Path(result.path) == work / APP.name
    assert (result.name, result.role, result.size, result.sha256) == (
        APP.name, APP.role, len(BODY), sha(BODY))
    assert Path(result.path).read_bytes() == BODY == stored()[APP.name]
    assert (result.release, result.kept_on, result.archive) == ("v3", record.fetched, "")


@pytest.mark.parametrize(("fault", "why"), [
    ("bytes", "changed"), ("record", "not kept"), ("build", "not kept"),
    ("release", "not the file"), ("size", "not the file"), ("digest", "not the file"),
    ("handoff", "changed"),
])
def test_offline_misses_and_changes(tmp_path, work, github, fault, why):
    obtain(tmp_path, said=BUILD)
    github.asked.clear()
    flash_core._downloaded_paths.clear()
    saved = Path(downloads.folder()) / APP.name
    ref, said = APP, BUILD
    if fault == "bytes":
        saved.write_bytes(b"other")
    if fault == "record":
        saved.with_name(saved.name + ".meta").rename(tmp_path / "aside")
    if fault == "build":
        said = said._replace(build="large")
    if fault == "release":
        said = said._replace(release="v2")
    if fault == "size":
        ref = replace(ref, size=0)
    if fault == "digest":
        ref = replace(ref, digest="sha256:" + sha(b"another"))

    def during_handoff(line):
        if fault == "handoff" and line.startswith("[kept]"):
            (work / APP.name).write_bytes(b"other")

    result = obtain(work, ref, network=False, said=said, on_line=during_handoff)
    refused(result, why)
    assert not github.asked and not list(work.iterdir())


@pytest.mark.parametrize("change", ["copy", "record", "length", "missing"])
def test_online_handoff_must_still_match_the_record(monkeypatch, work, change):
    copy = flash_core.copy_into

    def replace_during_copy(path, folder):
        handed = copy(path, folder)
        if change == "copy":
            Path(handed).write_bytes(b"new bytes")
        else:
            record = downloads.record_of(path)
            after = {"record": record._replace(sha256=sha(b"replacement")),
                     "length": record._replace(size=0), "missing": None}
            monkeypatch.setattr(downloads, "record_of", lambda path: after[change])
        return handed

    monkeypatch.setattr(flash_core, "copy_into", replace_during_copy)
    refused(obtain(work), "changed")
    assert not list(work.iterdir())


def test_online_digest_hit_needs_no_saved_release_but_must_fit_the_ref(tmp_path, work, github):
    ref = replace(APP, digest="sha256:" + sha(BODY))
    obtain(tmp_path, ref)
    flash_core._downloaded_paths.clear()
    result = obtain(work, ref, said=BUILD)
    assert result.release == "" and not result.from_kept
    for wrong in (replace(ref, size=1),
                  replace(ref, digest="sha256:" + sha(b"different"),
                          expect=Expect("uf2", sha256=sha(BODY)))):
        folder = work / str(wrong.size)
        folder.mkdir()
        refused(obtain(folder, wrong), "not the file")
        assert not list(folder.iterdir())
    assert github.asked == [URL]


def test_only_a_missing_file_tries_the_next_address(work, tmp_path, github):
    ref = replace(APP, url=OTHER, else_from=(URL, OFF_LIST))
    assert obtain(tmp_path, ref).sha256 == sha(BODY)
    assert github.asked == [OTHER, URL]
    github.asked.clear()
    flash_core._downloaded_paths.clear()
    assert obtain(work, ref, network=False).from_kept
    assert not github.asked


def test_no_fallback_for_a_failed_request(work, github):
    github.files[OTHER] = urllib.error.HTTPError(OTHER, 503, "offline", Message(), None)
    refused(obtain(work, replace(APP, url=OTHER, else_from=(URL,))), "not fetched")
    assert github.asked == [OTHER] and not list(work.iterdir())


def test_connection_error_stops_at_the_first_address(work, github):
    github.files[URL] = urllib.error.URLError(URL)
    result = obtain(work, replace(APP, else_from=(OTHER,)))
    refused(result, "not fetched")
    assert "connection" in result.reason
    assert github.asked == [URL] and not stored() and not list(work.iterdir())


def test_late_value_error_is_not_an_address_refusal(work, github):
    def report(line):
        if github.asked:
            raise ValueError(URL)

    result = obtain(work, replace(APP, else_from=(OTHER,)), on_line=report)
    refused(result, "not fetched")
    assert github.asked == [URL] and not list(work.iterdir())


def test_changed_offline_file_stops_before_an_alternate(work, tmp_path, github):
    obtain(tmp_path)
    (Path(downloads.folder()) / APP.name).write_bytes(b"changed")
    github.asked.clear()
    ref = replace(APP, else_from=(OFF_LIST,))
    refused(obtain(work, ref, network=False), "changed")
    assert not github.asked and not list(work.iterdir())


def test_stop_propagates(work, github):
    stop = threading.Event()
    stop.set()
    with downloads.for_work(stop), pytest.raises(downloads.Cancelled):
        obtain(work)
    assert not github.asked and not stored() and not list(work.iterdir())


def test_stop_after_an_offline_copy_removes_only_that_copy(work, tmp_path):
    obtain(tmp_path)
    before = stored()

    def stop(line):
        raise downloads.Cancelled

    with pytest.raises(downloads.Cancelled):
        obtain(work, network=False, on_line=stop)
    assert not list(work.iterdir()) and stored() == before


def test_a_stop_survives_a_busy_work_copy(monkeypatch, work, tmp_path):
    obtain(tmp_path)
    attempts = []

    def busy(path, **kwargs):
        attempts.append(path)
        raise PermissionError("in use")

    def stop(line):
        raise downloads.Cancelled

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", busy)
        with pytest.raises(downloads.Cancelled):
            obtain(work, network=False, on_line=stop)
    assert attempts == [work / APP.name]
    assert (work / APP.name).read_bytes() == stored()[APP.name] == BODY


def test_failed_copy_leaves_no_partial(monkeypatch, work):
    def interrupted(path, folder):
        (Path(folder) / APP.name).write_bytes(b"partial")
        raise OSError(28, "disk full", path)

    monkeypatch.setattr(flash_core, "copy_into", interrupted)
    result = obtain(work)
    refused(result, "not fetched")
    assert result.reason == downloads.not_copied(APP.name, "disk full")
    assert not list(work.iterdir()) and stored()[APP.name] == BODY


@pytest.mark.parametrize("purpose", [p for p in fetch.Purpose if p != fetch.Purpose.FIRMWARE])
def test_only_firmware_before_any_lookup(monkeypatch, work, github, purpose):
    monkeypatch.setattr(downloads, "folder", lambda: pytest.fail("looked in the store"))
    result = fetch.obtain(APP, purpose=purpose, into=str(work), network=True,
                          said=BUILD, on_line=lambda line: None)
    refused(result, "not allowed")
    assert not github.asked


@pytest.mark.parametrize("url", [
    OFF_LIST, "https://archlinux.org/x", "http://github.com/x", "//outside.example/x",
    None, "", "  ", r"https://evil.example\@github.com/x", r"//evil.example\@github.com/x",
    r"https://evil.example\.kali.download/x",
])
def test_personal_profile_cannot_choose_another_host(url, work, github):
    ref = replace(APP, url=url, else_from=(URL,))
    refused(obtain(work, ref, said=BUILD), "not allowed")
    assert not github.asked and not list(work.iterdir())


def test_each_alternate_is_checked(work, github):
    ref = replace(APP, url=OTHER, else_from=(OFF_LIST, URL))
    refused(obtain(work, ref, said=BUILD), "not allowed")
    assert github.asked == [OTHER]


def test_the_prepared_address_is_requested_and_recorded(work, github):
    prepared = "https://user@github.com:443/release%20notes"
    github.files[prepared] = BODY
    result = obtain(work, replace(APP, url="https://user@GitHub.com:443/release notes"))
    assert result.sha256 == sha(BODY)
    assert github.asked == [prepared] and downloads.kept_as(APP.name).address == prepared


@pytest.mark.parametrize("target", [OFF_LIST, "https://objects.githubusercontent.com/file"])
def test_redirects_are_checked_by_the_firmware_opener(monkeypatch, work, target):
    calls = []

    def answer(self, connection, req, **options):
        address = req.full_url
        calls.append(address)
        headers = Message()
        if address == URL:
            headers["Location"] = target
            reply = addinfourl(BytesIO(), headers, address, 302)
            reply.msg = "Found"
        else:
            reply = addinfourl(BytesIO(BODY), headers, address, 200)
            reply.msg = "OK"
        return reply

    monkeypatch.setattr(urllib.request.AbstractHTTPHandler, "do_open", answer)
    monkeypatch.setattr(flash_core, "_OPENER", OPENER)
    result = obtain(work, said=BUILD)
    if target == OFF_LIST:
        refused(result, "not fetched")
        assert calls == [URL] and not stored() and not list(work.iterdir())
    else:
        assert result.sha256 == sha(BODY) and calls == [URL, target]


def test_work_file_cannot_be_replaced(work, github):
    other = work / APP.name
    other.write_bytes(b"already taken")
    refused(obtain(work), "not fetched")
    assert other.read_bytes() == b"already taken" and not github.asked


@pytest.mark.parametrize("check", ["islink", "isjunction"])
def test_work_folder_must_exist_and_must_not_be_a_link(monkeypatch, work, github, check):
    refused(obtain(work / "missing"), "not fetched")
    monkeypatch.setattr(os.path, check, lambda path: path == str(work))
    refused(obtain(work), "not fetched")
    assert not github.asked and not list(work.iterdir())


def test_download_store_cannot_be_the_work_folder(github):
    refused(obtain(downloads.folder()), "not fetched")
    assert not github.asked and not stored()


def test_a_plain_file_cannot_request_an_archive(work, github):
    refused(obtain(work, said=downloads.Said(archive=sha(BODY))), "not the file")
    assert not github.asked and not list(work.iterdir())


@pytest.mark.parametrize("name", ["../outside", r"..\outside", "file:stream", "device.bin"])
def test_names_are_checked_before_a_lookup(monkeypatch, work, github, name):
    monkeypatch.setattr(kept_files, "is_device_name", lambda text: text == "device.bin")
    monkeypatch.setattr(os.path, "lexists", lambda path: pytest.fail("unsafe lookup"))
    result = obtain(work, replace(APP, name=name))
    refused(result, "not fetched")
    assert name not in result.reason and not github.asked


ZIP = "https://github.com/example/files/fw.zip"
BOOT = b"boot bytes"


@pytest.fixture
def member(github):
    data = BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("board/app.uf2", BODY)
        archive.writestr("board/boot.bin", BOOT)
    body = data.getvalue()
    github.files[ZIP] = body
    return FileRef("app", Expect("uf2", sha256=sha(BODY)), "fw_app.uf2", ZIP,
                   member="board/app.uf2", size=len(body), digest="sha256:" + sha(body))


def test_bad_archive_digest_keeps_nothing(member, work):
    refused(obtain(work, replace(member, digest="sha256:" + sha(BODY))), "not fetched")
    assert not stored() and not list(work.iterdir())


@pytest.mark.parametrize("compression", [zipfile.ZIP_DEFLATED, zipfile.ZIP_LZMA])
def test_damaged_stream_in_an_archive_with_a_matching_digest(member, work, github, compression):
    data = BytesIO()
    with zipfile.ZipFile(data, "w", compression=compression) as archive:
        archive.writestr(member.member, BODY)
    body = bytearray(data.getvalue())
    name = member.member.encode()
    start = body.index(name) + len(name)
    if compression == zipfile.ZIP_LZMA:
        # Leave the LZMA version and properties intact so the decoder sees the bad stream.
        start += 4 + int.from_bytes(body[start + 2:start + 4], "little")
    body[start] = 0xff
    github.files[ZIP] = bytes(body)
    ref = replace(member, size=len(body), digest="sha256:" + sha(body), else_from=(OTHER,))
    refused(obtain(work, ref), "not fetched")
    assert github.asked == [ZIP] and not list(work.iterdir())
    assert set(stored()) == {"fw.zip", "fw.zip.meta"}


def test_invalid_utf8_in_an_archive_name_is_a_fetch_failure(member, work, github):
    data = BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("café.bin", BOOT)
    body = data.getvalue().replace("é".encode(), b"\xff\xff")
    github.files[ZIP] = body
    ref = replace(member, size=len(body), digest="sha256:" + sha(body))
    refused(obtain(work, ref), "not fetched")
    assert github.asked == [ZIP] and not list(work.iterdir())


@pytest.mark.parametrize("network", [True, False])
def test_plain_pin_matches_bytes_previously_kept_as_a_member(member, work, tmp_path, github,
                                                            network):
    first = obtain(tmp_path, member)
    before = stored()
    flash_core._downloaded_paths.clear()
    plain = replace(APP, name=member.name, expect=member.expect, size=len(BODY))
    result = obtain(work, plain, network=network)
    assert isinstance(result, fetch.KeptFile)
    assert result.sha256 == first.sha256 == sha(BODY)
    assert Path(result.path).read_bytes() == BODY
    assert result.from_kept == (not network)
    assert github.asked == [ZIP] and stored() == before


@pytest.mark.parametrize("archive", ["", "x" * 64])
def test_member_needs_a_valid_recorded_archive_even_without_a_listing(
        member, work, tmp_path, github, monkeypatch, archive):
    obtain(tmp_path, member)
    record = downloads.kept_as(member.name)._replace(archive=archive)
    monkeypatch.setattr(downloads, "record_of", lambda path: record)
    result = obtain(work, replace(member, digest=""), network=False)
    refused(result, "not the file")
    assert result.reason == ("Nothing was written. The record for app.uf2 does not identify "
                             "its archive. Flash again when GitHub is available.")
    assert github.asked == [ZIP] and not list(work.iterdir())


@pytest.mark.parametrize("requested", ["other/app.uf2", "Board/app.uf2"])
@pytest.mark.parametrize("legacy", [False, True])
def test_offline_reuse_checks_the_folder_even_with_both_pins(
        member, work, tmp_path, github, requested, legacy):
    if legacy:
        keep_without_member_name(member, github.files[ZIP])
    else:
        assert obtain(tmp_path, member).sha256 == sha(BODY)
        Path(downloads.folder(), "fw.zip").rename(tmp_path / "elsewhere.zip")
    flash_core._downloaded_paths.clear()
    github.asked.clear()
    before = stored()
    lines = []
    wrong = replace(member, member=requested, else_from=(OTHER,))
    result = obtain(work, wrong, network=False, on_line=lines.append)
    refused(result, "not the file")
    reason = ("The archive fw.zip has no app.uf2 at the requested path." if legacy else
              "The copy of app.uf2 came from a different path in fw.zip.")
    assert result.reason == (f"Nothing was written. {reason} "
                             "Check the file name and folder in the profile.")
    assert not list(work.iterdir()) and not lines
    assert stored() == before and not github.asked


def keep_without_member_name(member, body):
    folder = Path(downloads.folder())
    saved = downloads.keep(lambda: Answer(body), str(folder / "fw.zip"), ZIP,
                           downloads.Said(), downloads.MOST_ARCHIVE_BYTES, lambda line: None)
    downloads.keep(lambda: Answer(BODY), str(folder / member.name), ZIP,
                   downloads.Said(archive=saved.sha256), downloads.MOST_MEMBER_BYTES,
                   lambda line: None)


def test_a_replacement_zip_cannot_prove_the_folder_of_a_kept_member(member, work, github):
    keep_without_member_name(member, github.files[ZIP])
    with zipfile.ZipFile(Path(downloads.folder(), "fw.zip"), "w") as archive:
        archive.writestr("other/app.uf2", BODY)
    wrong = replace(member, member="other/app.uf2", size=None, digest="")
    result = obtain(work, wrong, network=False)
    refused(result, "changed")
    assert result.reason == ("Nothing was written. The saved fw.zip does not match the archive "
                             "that supplied app.uf2. Flash again when GitHub is available.")
    assert not github.asked and not list(work.iterdir())


def test_offline_reuse_of_an_old_record_needs_the_zip(member, work, tmp_path, github):
    keep_without_member_name(member, github.files[ZIP])
    Path(downloads.folder(), "fw.zip").rename(tmp_path / "elsewhere.zip")
    result = obtain(work, member, network=False)
    refused(result, "not the file")
    assert result.reason == ("Nothing was written. The app needs fw.zip to verify the saved "
                             "copy of app.uf2. Flash again when GitHub is available.")
    assert not github.asked and not list(work.iterdir())


@pytest.mark.parametrize("second", ["other/app.uf2", "board/App.uf2"])
def test_offline_reuse_refuses_an_ambiguous_member_kept_by_an_older_version(
        member, work, github, second):
    data = BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(member.member, BODY)
        archive.writestr(second, BOOT)
    body = data.getvalue()
    keep_without_member_name(member, body)
    ref = replace(member, member="app.uf2", size=len(body), digest="sha256:" + sha(body))
    result = obtain(work, ref, network=False)
    refused(result, "not fetched")
    assert "2 files named app.uf2" in result.reason
    assert not github.asked and not list(work.iterdir())


@pytest.mark.parametrize("requested", ["app.uf2", "board/app.uf2"])
def test_offline_reuse_of_a_proven_member_needs_no_zip(member, work, tmp_path, github, requested):
    first = obtain(tmp_path, member)
    Path(downloads.folder(), "fw.zip").rename(tmp_path / "elsewhere.zip")
    flash_core._downloaded_paths.clear()
    result = obtain(work, replace(member, member=requested), network=False)
    assert result.from_kept and result.archive == first.archive
    assert Path(result.path).read_bytes() == BODY and github.asked == [ZIP]


def test_offline_reuse_of_an_old_record_checks_the_original_zip(member, work, github):
    keep_without_member_name(member, github.files[ZIP])
    result = obtain(work, member, network=False)
    assert result.from_kept and result.archive == sha(github.files[ZIP])
    assert Path(result.path).read_bytes() == BODY and not github.asked


def test_missing_member_names_only_the_archive_and_requested_file(member, work, github):
    missing = replace(member, member="board/other.bin", name="fw_other.bin", else_from=(OTHER,))
    result = obtain(work, missing)
    refused(result, "not the file")
    assert result.reason == "The archive fw.zip does not contain other.bin."
    assert github.asked == [ZIP]
    assert set(stored()) == {"fw.zip", "fw.zip.meta"} and not list(work.iterdir())


@pytest.mark.parametrize("fault", ["limit", "broken"])
def test_failed_extraction_leaves_no_member(monkeypatch, member, work, github, fault):
    if fault == "limit":
        monkeypatch.setattr(downloads, "MOST_MEMBER_BYTES", len(BODY) - 1)
    if fault == "broken":
        github.files[ZIP] = b"not a zip"
        member = replace(member, digest="", size=None)
    refused(obtain(work, member), "not fetched")
    assert set(stored()) == {"fw.zip", "fw.zip.meta"} and not list(work.iterdir())


def test_wrong_member_pin_stays_out_of_work_but_the_extractor_keeps_the_pair(member, work, github):
    wrong = replace(member, expect=Expect("uf2", sha256=sha(github.files[ZIP])))
    for network in (True, False):
        result = obtain(work, wrong, network=network)
        refused(result, "not the file")
        assert result.reason == "This file is not the one this firmware pins."
    assert github.asked == [ZIP]
    assert not list(work.iterdir())
    assert set(stored()) == {"fw.zip", "fw.zip.meta", member.name, member.name + ".meta"}
    assert stored()[member.name] == BODY and stored()["fw.zip"] == github.files[ZIP]
    assert downloads.kept_as(member.name).sha256 == sha(BODY)


def test_a_second_member_cannot_come_from_a_different_archive_online(member, work):
    wrong = BUILD._replace(archive=sha(b"another archive"))
    refused(obtain(work, member, said=wrong), "not the file")
    assert not list(work.iterdir())


def test_zip_and_member_pins_and_siblings_across_runs(member, work, tmp_path, github):
    first = obtain(work, member, said=BUILD)
    assert first.sha256 == sha(BODY) and first.archive == sha(github.files[ZIP])
    assert Path(first.path).read_bytes() == BODY
    sibling = replace(member, name="fw_boot.bin", member="board/boot.bin",
                      role="boot", expect=Expect("bin", sha256=sha(BOOT)))
    same = BUILD._replace(archive=first.archive)
    second = obtain(work, sibling, said=same)
    assert second.sha256 == sha(BOOT) and second.archive == first.archive
    assert github.asked == [ZIP]
    flash_core._downloaded_paths.clear()
    github.asked.clear()
    offline = obtain(tmp_path, sibling, network=False, said=same)
    assert offline.from_kept and offline.archive == first.archive and offline.sha256 == sha(BOOT)
    wrong = BUILD._replace(archive=sha(b"other archive"))
    refused(obtain(tmp_path, member, network=False, said=wrong), "not kept")
    refused(obtain(tmp_path, member, network=False, said=BUILD._replace(release="v1")),
            "not the file")
    bad = replace(member, digest="sha256:" + wrong.archive)
    refused(obtain(tmp_path, bad, network=False, said=BUILD), "not the file")
    assert not github.asked and not (tmp_path / member.name).exists()


@pytest.mark.parametrize("collision", [False, True])
def test_member_under_an_unexpected_name_does_not_overwrite_work(member, work, collision):
    actual = work / member.name
    if collision:
        actual.write_bytes(b"taken")
    result = obtain(work, replace(member, name="unexpected.bin"))
    assert isinstance(result, Refused)
    assert not (work / "unexpected.bin").exists()
    if collision:
        assert actual.read_bytes() == b"taken"
    else:
        assert not list(work.iterdir())


@pytest.mark.parametrize(("store", "module"), [
    ("firmware-files", firmware_files), ("backups", backup),
])
def test_personal_files_must_still_be_the_reviewed_files(monkeypatch, store, module):
    path = Path(module.folder()) / "reviewed.bin"
    body = BODY * 100_000
    path.write_bytes(body)

    def staged(name=path.name, where=store):
        return fetch.staged(name, sha(body), store=where, role="restore")

    result = staged()
    assert isinstance(result, fetch.KeptFile)
    assert (result.path, result.name, result.role) == (str(path), path.name, "restore")
    assert result.sha256 == sha(body) and result.size == len(body)
    assert (result.release, result.kept_on, result.from_kept, result.archive) == ("", "", False, "")
    refused(staged(where="downloads"), "no file")
    refused(staged("missing.bin"), "no file")
    refused(staged("../reviewed.bin"), "no file")
    refused(staged(r"..\reviewed.bin"), "no file")
    with monkeypatch.context() as patch:
        patch.setattr(os.path, "islink", lambda name: name == str(path))
        refused(staged(), "no file")
    assert path.read_bytes() == body
    path.write_bytes(b"new bytes")
    refused(staged(), "changed")
    assert path.read_bytes() == b"new bytes"
