"""The routes for what the app keeps of its downloads (``src/ui/web/downloads_api.py``).

The real app is made, with the store of the suite's throwaway home, which is looked at before it
is emptied. Every kept download is made by the test, as a download leaves it: the file and its
record beside it. Nothing is fetched, no tool is started, no port is opened and no board is
asked.
"""
from __future__ import annotations

import datetime
import errno
import hashlib
import io
import os
import posixpath
import shutil
import threading
import urllib.error
import urllib.parse
import zipfile
from pathlib import Path

import conftest
import pytest

pytest.importorskip("flask")

from src.core import downloads, flash_core, kept_files  # noqa: E402
from src.core.cross_comm import EventBus, TargetPool  # noqa: E402
from src.core.device_manager import DeviceManager  # noqa: E402
from src.core.flash_engine import FlashEngine  # noqa: E402
from src.ui.web.app import create_app  # noqa: E402
from tests.github_stand_in import Answer, serve  # noqa: E402

KEPT = "/api/downloads"
TOKEN = {"X-CSRF-Token": "tok"}


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


@pytest.fixture(autouse=True)
def an_empty_store():
    folder = Path(downloads.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder)


@pytest.fixture(autouse=True)
def holds_as_at_a_start(monkeypatch):
    """No hold is known yet, whatever the tests before have asked for: a download keeps an
    entry for every name it was asked under for as long as the app runs."""
    monkeypatch.setattr(flash_core, "_cache_path_locks", {})


class Records:
    def __init__(self):
        self.made = []

    def record(self, action, details):
        self.made.append((action, {key: value for key, value in details.items() if key != "ip"}))


class Rig:
    def __init__(self, signed_in=True):
        self.records = Records()
        self.app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                                    audit=self.records)
        self.client = self.app.test_client()
        if signed_in:
            with self.client.session_transaction() as sess:
                sess["authenticated"] = True
                sess["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
                sess["csrf"] = "tok"


def kept(name: str, *, fetched: str = "20261120_140300", body: bytes = b"a build",
         **noted) -> Path:
    """A download as the store keeps it: the file, and its record beside it."""
    path = Path(downloads.folder(), name)
    path.write_bytes(body)
    fields = {"address": f"https://github.com/x/y/releases/download/v/{name}", "sha256": "0",
              "size": str(len(body)), "fetched": fetched, **noted}
    Path(f"{path}.meta").write_text("".join(f"{key}={value}\n" for key, value in fields.items()))
    return path


def in_the_store() -> list:
    return sorted(os.listdir(downloads.folder()))


def utc(fetched: str) -> str:
    when = datetime.datetime.strptime(fetched, "%Y%m%d_%H%M%S")
    return datetime.datetime.fromtimestamp(when.timestamp(), datetime.timezone.utc).isoformat(
        timespec="seconds")


def test_the_kept_downloads_are_listed_newest_first_with_no_path():
    kept("rnode_firmware_t3s3.zip", fetched="20261120_140300", firmware="rnode",
         release="1.86", build="rnode_firmware_t3s3.zip", chip="esp32s3", label="LilyGo T3S3")
    kept("esp32_marauder_v1_13_0_old_hardware.bin", fetched="20261121_090000", body=b"x" * 100,
         firmware="marauder", release="v1.13.0", build="esp32_marauder_v1_13_0_old_hardware.bin",
         chip="esp32", label="Generic ESP32")
    kept("marauder_esp32_bootloader.bin", fetched="20261121_090000")

    answer = Rig().client.get(KEPT)

    assert answer.status_code == 200
    assert answer.get_json() == {"downloads": [
        {"name": "marauder_esp32_bootloader.bin", "firmware": "", "release": "", "build": "",
         "chip": "", "label": "", "size": 7, "when": utc("20261121_090000")},
        {"name": "esp32_marauder_v1_13_0_old_hardware.bin", "firmware": "marauder",
         "release": "v1.13.0", "build": "esp32_marauder_v1_13_0_old_hardware.bin",
         "chip": "esp32", "label": "Generic ESP32", "size": 100, "when": utc("20261121_090000")},
        {"name": "rnode_firmware_t3s3.zip", "firmware": "rnode", "release": "1.86",
         "build": "rnode_firmware_t3s3.zip", "chip": "esp32s3", "label": "LilyGo T3S3",
         "size": 7, "when": utc("20261120_140300")}]}


def test_what_is_no_kept_download_is_not_listed():
    kept("fw.bin")
    Path(downloads.folder(), "no-record.bin").write_bytes(b"x")
    Path(downloads.folder(), "0123456789abcdef.part").write_bytes(b"x")
    Path(downloads.folder(), "0123456789abcdef.part.meta").write_text(
        "address=a\nsha256=0\nsize=1\nfetched=20261120_140300\n")
    os.makedirs(os.path.join(downloads.folder(), "rtl8720_bundle"))
    kept("a-time-that-is-none.bin", fetched="yesterday")

    listed = Rig().client.get(KEPT).get_json()["downloads"]

    assert [(row["name"], row["when"]) for row in listed] == [
        ("fw.bin", utc("20261120_140300")), ("a-time-that-is-none.bin", "")]


def test_a_waiting_older_copy_is_named_without_hiding_other_downloads(monkeypatch):
    old = b"THE OLDER BUILD"
    path = kept("fw.bin", body=b"UNVERIFIED NEW BYTES")
    downloads._write_record(str(path), downloads.Record(
        address_of("fw.bin"), hashlib.sha256(old).hexdigest(), len(old), "20261120_140300"))
    recovery = path.parent / ".recovery" / path.name
    recovery.parent.mkdir()
    recovery.write_bytes(old)
    kept("other.bin")
    replace = os.replace

    def cannot_restore(source, target):
        if str(source) == str(recovery) and str(target) == str(path):
            raise PermissionError(errno.EACCES, "Access is denied", source, None, target)
        replace(source, target)

    monkeypatch.setattr(downloads.os, "replace", cannot_restore)
    answer = Rig().client.get(KEPT)

    assert answer.status_code == 200
    body = answer.get_json()
    assert [row["name"] for row in body["downloads"]] == ["other.bin"]
    warning = body["storage_warning"]
    assert "fw.bin" in warning and "older copy" in warning and "restore" in warning
    assert "Check this computer's storage" in warning
    assert str(path.parent) not in warning
    assert recovery.read_bytes() == old


@pytest.mark.parametrize("restored", [False, True])
def test_a_missing_named_file_is_restored_or_reported_in_the_list(monkeypatch, restored):
    old = b"THE OLDER BUILD"
    path = Path(downloads.folder(), "fw.bin")
    downloads._write_record(str(path), downloads.Record(
        address_of("fw.bin"), hashlib.sha256(old).hexdigest(), len(old), "20261120_140300"))
    recovery = path.parent / ".recovery" / path.name
    recovery.parent.mkdir()
    recovery.write_bytes(old)
    kept("other.bin")
    if not restored:
        replace = os.replace

        def cannot_restore(source, target):
            if str(source) == str(recovery) and str(target) == str(path):
                raise PermissionError(errno.EACCES, "Access is denied", source, None, target)
            replace(source, target)

        monkeypatch.setattr(downloads.os, "replace", cannot_restore)

    answer = Rig().client.get(KEPT)

    assert answer.status_code == 200
    body = answer.get_json()
    if restored:
        assert [row["name"] for row in body["downloads"]] == ["other.bin", "fw.bin"]
        assert "storage_warning" not in body
        assert path.read_bytes() == old and not recovery.exists()
    else:
        assert [row["name"] for row in body["downloads"]] == ["other.bin"]
        assert "fw.bin" in body["storage_warning"]
        assert "Check this computer's storage" in body["storage_warning"]
        assert recovery.read_bytes() == old and not path.exists()


def test_the_core_list_does_not_ask_for_a_device_name_in_recovery(monkeypatch):
    old = b"THE OLDER BUILD"
    path = Path(downloads.folder(), "fw.bin")
    downloads._write_record(str(path), downloads.Record(
        address_of("fw.bin"), hashlib.sha256(old).hexdigest(), len(old), "20261120_140300"))
    recovery = path.parent / ".recovery"
    recovery.mkdir()
    (recovery / path.name).write_bytes(old)
    listed = os.listdir

    def with_device_name(folder):
        names = listed(folder)
        return ["CON", *names] if Path(folder) == recovery else names

    record_of = downloads.record_of

    def no_device_record(asked):
        assert Path(asked).name != "CON"
        return record_of(asked)

    monkeypatch.setattr(downloads.os, "listdir", with_device_name)
    monkeypatch.setattr(downloads, "record_of", no_device_record)
    rows, waiting = downloads.kept_and_waiting()

    assert [name for name, _record in rows] == ["fw.bin"]
    assert waiting == {}
    assert path.read_bytes() == old


def test_the_core_list_does_not_walk_a_recovery_folder_outside_the_store(monkeypatch):
    root = Path(downloads.folder())
    recovery = root / ".recovery"
    recovery.mkdir()
    (recovery / "outside.bin").write_bytes(b"not a kept download")
    realpath = os.path.realpath
    listed = os.listdir
    walked = []

    def somewhere_else(path):
        return str(root / "elsewhere") if Path(path) == recovery else realpath(path)

    def note_list(folder):
        walked.append(Path(folder))
        return listed(folder)

    monkeypatch.setattr(downloads.os.path, "realpath", somewhere_else)
    monkeypatch.setattr(downloads.os, "listdir", note_list)
    rows, waiting = downloads.kept_and_waiting()

    assert rows == [] and waiting == {}
    assert recovery not in walked


def test_the_core_list_keeps_other_downloads_after_a_refusal_in_the_middle(monkeypatch):
    kept("first.bin")
    old = b"THE OLDER BUILD"
    path = kept("middle.bin", body=b"UNVERIFIED NEW BYTES")
    downloads._write_record(str(path), downloads.Record(
        address_of("middle.bin"), hashlib.sha256(old).hexdigest(), len(old), "20261120_140300"))
    recovery = path.parent / ".recovery" / path.name
    recovery.parent.mkdir()
    recovery.write_bytes(old)
    kept("last.bin")
    replace = os.replace

    def cannot_restore(source, target):
        if str(source) == str(recovery) and str(target) == str(path):
            raise PermissionError(errno.EACCES, "Access is denied", source, None, target)
        replace(source, target)

    monkeypatch.setattr(downloads.os, "replace", cannot_restore)
    rows, waiting = downloads.kept_and_waiting()

    assert {name for name, _record in rows} == {"first.bin", "last.bin"}
    assert list(waiting) == ["middle.bin"]
    assert "older copy" in waiting["middle.bin"] and "restore" in waiting["middle.bin"]
    assert recovery.read_bytes() == old


def test_a_kept_download_is_deleted_with_its_record_and_in_the_log():
    kept("fw.bin")
    kept("other.bin")
    rig = Rig()

    answer = rig.client.delete(f"{KEPT}/fw.bin", headers=TOKEN)

    assert answer.status_code == 200 and answer.get_json() == {"deleted": "fw.bin"}
    assert in_the_store() == ["other.bin", "other.bin.meta"]
    assert rig.records.made[-1] == ("kept_download_delete", {"user": None, "name": "fw.bin"})
    assert not flash_core._path_lock(os.path.join(downloads.folder(), "fw.bin")).locked(), (
        "the delete let go of the hold, so that a flash can fetch the file again")


@pytest.mark.parametrize("name", ["gone.bin", "fw.bin.meta", "no-record.bin",
                                  "0123456789abcdef.part", "rtl8720_bundle", "COM3.bin",
                                  "..%5Cfw.bin", "C:fw.bin"])
def test_another_name_is_no_kept_download(name):
    kept("fw.bin")
    Path(downloads.folder(), "no-record.bin").write_bytes(b"x")
    Path(downloads.folder(), "0123456789abcdef.part").write_bytes(b"x")
    Path(downloads.folder(), "0123456789abcdef.part.meta").write_text(
        "address=a\nsha256=0\nsize=1\nfetched=20261120_140300\n")
    os.makedirs(os.path.join(downloads.folder(), "rtl8720_bundle"))
    before = in_the_store()
    rig = Rig()

    answer = rig.client.delete(f"{KEPT}/{name}", headers=TOKEN)

    assert answer.status_code == 404
    assert answer.get_json() == {
        "error": f"There is no kept download called {name.replace('%5C', chr(92))}."}
    assert in_the_store() == before
    assert not [action for action, _details in rig.records.made if action == "kept_download_delete"]


@pytest.mark.parametrize("code, words", [
    (kept_files.IN_USE, "fw.bin is in use, so it was not deleted. It can be deleted when that is "
                        "done. The system said: held."),
    (5, "fw.bin was not deleted. The system said: held."),
], ids=["in use", "refused"])
def test_a_download_the_system_does_not_let_go_of_stays(monkeypatch, code, words):
    kept("fw.bin")

    def held(path):
        raise PermissionError(errno.EACCES, "held", path, code)

    monkeypatch.setattr(kept_files.os, "remove", held)

    answer = Rig().client.delete(f"{KEPT}/fw.bin", headers=TOKEN)

    assert answer.status_code == 409 and answer.get_json() == {"error": words}
    assert in_the_store() == ["fw.bin", "fw.bin.meta"]


def test_a_stranger_can_neither_list_nor_delete():
    kept("fw.bin")
    stranger = Rig(signed_in=False)

    assert stranger.client.get(KEPT).status_code == 401
    assert stranger.client.delete(f"{KEPT}/fw.bin", headers=TOKEN).status_code == 401
    assert in_the_store() == ["fw.bin", "fw.bin.meta"]
    assert stranger.records.made == []


def test_a_delete_without_the_request_token_is_refused():
    kept("fw.bin")
    rig = Rig()

    answer = rig.client.delete(f"{KEPT}/fw.bin")

    assert answer.status_code == 403
    assert in_the_store() == ["fw.bin", "fw.bin.meta"]
    assert rig.records.made == []


@pytest.mark.parametrize("method", ["get", "post", "put"])
def test_a_kept_download_is_deleted_by_the_delete_method_alone(method):
    kept("fw.bin")

    answer = getattr(Rig().client, method)(f"{KEPT}/fw.bin", headers=TOKEN)

    assert answer.status_code == 405
    assert in_the_store() == ["fw.bin", "fw.bin.meta"]


@pytest.mark.parametrize("name", ["a" * 300 + ".bin", "fw.bin%00", "fw.bin.", "fw.bin%20",
                                  "fw.bin%00.meta"],
                         ids=["very long", "a NUL", "a dot after it", "a space after it",
                              "a NUL before an ending"])
def test_a_name_the_system_reads_otherwise_deletes_nothing(name):
    kept("fw.bin")
    rig = Rig()

    answer = rig.client.delete(f"{KEPT}/{name}", headers=TOKEN)

    assert answer.status_code == 404
    assert downloads.folder() not in answer.get_data(as_text=True)
    assert in_the_store() == ["fw.bin", "fw.bin.meta"]
    assert rig.records.made == []
    held = os.path.normcase(os.path.join(downloads.folder(), urllib.parse.unquote(name)))
    assert held not in flash_core._cache_path_locks, (
        "no hold is made for a name that is no kept download: a caller would make one for "
        "every name it sends")


@pytest.mark.parametrize("name", ["fw.bin.", "fw.bin "], ids=["a dot after it", "a space after it"])
def test_a_name_a_refused_download_was_asked_under_deletes_nothing(monkeypatch, name):
    kept("fw.bin")
    rig = Rig()
    serve(monkeypatch, {address_of("fw.bin"): b"a newer build"})
    with pytest.raises(downloads.Refused):
        flash_core.download_to(address_of("fw.bin"), downloads.folder(), name, lambda line: None)
    holds = dict(flash_core._cache_path_locks)

    answer = rig.client.delete(f"{KEPT}/{urllib.parse.quote(name)}", headers=TOKEN)

    assert answer.status_code == 404
    assert in_the_store() == ["fw.bin", "fw.bin.meta"]
    assert rig.records.made == []
    assert flash_core._cache_path_locks == holds, "the delete made no hold"
    assert rig.client.delete(f"{KEPT}/fw.bin", headers=TOKEN).status_code == 200


@pytest.mark.parametrize("name", ["no-record.bin", "0123456789abcdef.part"])
def test_the_store_deletes_no_file_that_is_no_kept_download(name):
    """The store's own delete holds to what a kept download is, whoever calls it."""
    kept("0123456789abcdef.part")
    Path(downloads.folder(), "no-record.bin").write_bytes(b"x")
    before = in_the_store()

    assert downloads.delete(name) is False
    assert in_the_store() == before


def test_a_download_that_is_gone_when_it_is_deleted_is_no_kept_download(monkeypatch):
    kept("fw.bin")
    rig = Rig()

    def gone(path):
        raise FileNotFoundError(errno.ENOENT, "No such file or directory", path)

    monkeypatch.setattr(kept_files.os, "remove", gone)

    answer = rig.client.delete(f"{KEPT}/fw.bin", headers=TOKEN)

    assert answer.status_code == 404
    assert answer.get_json() == {"error": "There is no kept download called fw.bin."}
    assert rig.records.made == []


# -- a delete while a flash uses the file ---------------------------------------------------------

IN_USE_BY_A_FLASH = ("{} is in use by a flash, so it was not deleted. It can be deleted when the "
                     "flash is done.")


def address_of(name: str) -> str:
    return f"https://github.com/x/y/releases/download/v/{name}"


def a_delete_while_it_is_used(rig, name: str, line: str):
    """A hook for a download's lines that asks for *name* to be deleted when the line that
    begins with *line* is said: then the download holds the file. The delete is asked on a
    thread of its own, as a page asks it, and it must not wait for the download. Gives what was
    answered."""
    answers = []

    def on_line(said: str):
        if said.startswith(line):
            asking = threading.Thread(target=lambda: answers.append(
                rig.client.delete(f"{KEPT}/{name}", headers=TOKEN)))
            asking.start()
            asking.join(60)
            assert not asking.is_alive(), "the delete waited for the flash to be done"
    return on_line, answers


def test_a_download_a_flash_is_fetching_is_not_deleted(monkeypatch):
    kept("fw.bin")
    rig = Rig()
    serve(monkeypatch, {address_of("fw.bin"): b"a newer build"})
    on_line, answers = a_delete_while_it_is_used(rig, "fw.bin", "[download] fw.bin")

    flash_core.download_to(address_of("fw.bin"), downloads.folder(), "fw.bin", on_line)

    (answer,) = answers
    assert answer.status_code == 409
    assert answer.get_json() == {"error": IN_USE_BY_A_FLASH.format("fw.bin")}
    assert not [action for action, _details in rig.records.made if action == "kept_download_delete"]
    assert Path(downloads.folder(), "fw.bin").read_bytes() == b"a newer build"
    assert rig.client.delete(f"{KEPT}/fw.bin", headers=TOKEN).status_code == 200, (
        "once the flash is done, it can be deleted")


@pytest.mark.parametrize("asked, line", [
    ("fw.zip", "[download] fw.zip"), ("fw_app.bin", "[extract] app.bin")],
    ids=["the archive", "the member taken out of it"])
def test_an_archive_or_its_member_a_flash_is_taking_out_is_not_deleted(monkeypatch, asked, line):
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as z:
        z.writestr("app.bin", b"the app")
    kept("fw.zip", body=b"the archive of an earlier release")
    serve(monkeypatch, {address_of("fw.zip"): packed.getvalue()})
    rig = Rig()
    on_line, answers = a_delete_while_it_is_used(rig, asked, line)

    flash_core.download_and_extract(address_of("fw.zip"), downloads.folder(), "fw.zip",
                                    "app.bin", on_line)

    assert [(answer.status_code, answer.get_json()) for answer in answers] == [
        (409, {"error": IN_USE_BY_A_FLASH.format(asked)})]
    assert in_the_store() == ["fw.zip", "fw.zip.meta", "fw_app.bin", "fw_app.bin.meta"]


@pytest.mark.parametrize("served, ends_with", [
    (urllib.error.URLError("no route to the host"), urllib.error.URLError),
    (Answer(b"a newer build", declares=100), downloads.Refused),
], ids=["the network fails", "fewer bytes come than were declared"])
def test_a_kept_download_can_be_deleted_right_after_a_download_of_it_failed(
        monkeypatch, served, ends_with):
    kept("fw.bin")
    rig = Rig()
    serve(monkeypatch, {address_of("fw.bin"): served})

    with pytest.raises(ends_with):
        flash_core.download_to(address_of("fw.bin"), downloads.folder(), "fw.bin",
                               lambda line: None)

    answer = rig.client.delete(f"{KEPT}/fw.bin", headers=TOKEN)
    assert answer.status_code == 200 and answer.get_json() == {"deleted": "fw.bin"}
    assert in_the_store() == []


@pytest.mark.skipif(os.name != "nt", reason="only Windows reads a name in any case")
def test_a_name_in_other_letters_is_held_as_the_file_it_names_on_windows(monkeypatch):
    kept("fw.bin")
    rig = Rig()
    serve(monkeypatch, {address_of("fw.bin"): b"a newer build"})
    on_line, answers = a_delete_while_it_is_used(rig, "FW.BIN", "[download] fw.bin")

    flash_core.download_to(address_of("fw.bin"), downloads.folder(), "fw.bin", on_line)

    assert [answer.status_code for answer in answers] == [409]
    assert in_the_store() == ["fw.bin", "fw.bin.meta"]


@pytest.mark.skipif(os.name != "nt", reason="only Windows reads a name in any case")
def test_a_download_named_in_other_letters_takes_the_hold_of_the_same_file_on_windows():
    """Two releases can name one file in other letters, and a flash holds the file by the name
    its download gives it."""
    with flash_core._path_lock(os.path.join(downloads.folder(), "fw.bin")):
        assert flash_core._path_lock(os.path.join(downloads.folder(), "FW.BIN")).locked()


def a_volume_that_ignores_case(monkeypatch) -> None:
    """A volume that opens a file by its name in other letters, on a system whose own rule for
    names does not say so: macOS on its own volume, Linux on exFAT. The system's rule is stood
    in for by the one that changes nothing, and the volume is the one the suite runs on."""
    if not os.path.isfile(os.path.join(downloads.folder(), "FW.BIN")):
        pytest.skip("this volume reads a name only in its own letters")
    monkeypatch.setattr(os.path, "normcase", posixpath.normcase)


@pytest.mark.parametrize("asked", ["FW.BIN", "Fw.bin"])
def test_a_delete_in_other_letters_takes_the_hold_of_the_file_it_would_delete(monkeypatch, asked):
    kept("fw.bin")
    a_volume_that_ignores_case(monkeypatch)

    with flash_core._path_lock(os.path.join(downloads.folder(), "fw.bin")):
        with pytest.raises(kept_files.NotDeleted) as refused:
            flash_core.delete_download(asked)

    assert str(refused.value) == IN_USE_BY_A_FLASH.format(asked)
    assert in_the_store() == ["fw.bin", "fw.bin.meta"]
    assert flash_core.delete_download(asked) is True, "once the flash is done, it can be deleted"
    assert in_the_store() == []


def test_a_file_that_goes_while_the_folder_is_read_is_passed_over(monkeypatch):
    kept("fw.bin")
    a_volume_that_ignores_case(monkeypatch)
    listed = os.listdir
    monkeypatch.setattr(downloads.os, "listdir", lambda folder: ["gone.bin", *listed(folder)])

    with flash_core._path_lock(os.path.join(downloads.folder(), "fw.bin")):
        with pytest.raises(kept_files.NotDeleted):
            flash_core.delete_download("FW.BIN")

    assert sorted(listed(downloads.folder())) == ["fw.bin", "fw.bin.meta"]


@pytest.mark.parametrize("asked", ["fw.bin.", "fw.bin ", "FW.BIN."],
                         ids=["a dot after it", "a space after it", "other letters and a dot"])
def test_a_name_windows_takes_for_the_file_deletes_nothing_while_it_is_held(monkeypatch, asked):
    kept("fw.bin")
    a_volume_that_ignores_case(monkeypatch)

    with flash_core._path_lock(os.path.join(downloads.folder(), "fw.bin")):
        assert flash_core.delete_download(asked) is False

    assert in_the_store() == ["fw.bin", "fw.bin.meta"]


def test_the_code_of_a_file_in_use_is_kept_in_one_place():
    assert kept_files.IN_USE == 32
    assert not hasattr(downloads, "_IN_USE") and not hasattr(kept_files, "_IN_USE")
