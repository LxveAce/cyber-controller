"""The routes for what the app keeps of its downloads (``src/ui/web/downloads_api.py``).

The real app is made, with the store of the suite's throwaway home, which is looked at before it
is emptied. Every kept download is made by the test, as a download leaves it: the file and its
record beside it. Nothing is fetched, no tool is started, no port is opened and no board is
asked.
"""
from __future__ import annotations

import datetime
import errno
import os
import shutil
from pathlib import Path

import conftest
import pytest

pytest.importorskip("flask")

from src.core import downloads, kept_files  # noqa: E402
from src.core.cross_comm import EventBus, TargetPool  # noqa: E402
from src.core.device_manager import DeviceManager  # noqa: E402
from src.core.flash_engine import FlashEngine  # noqa: E402
from src.ui.web.app import create_app  # noqa: E402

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


def test_a_kept_download_is_deleted_with_its_record_and_in_the_log():
    kept("fw.bin")
    kept("other.bin")
    rig = Rig()

    answer = rig.client.delete(f"{KEPT}/fw.bin", headers=TOKEN)

    assert answer.status_code == 200 and answer.get_json() == {"deleted": "fw.bin"}
    assert in_the_store() == ["other.bin", "other.bin.meta"]
    assert rig.records.made[-1] == ("kept_download_delete", {"user": None, "name": "fw.bin"})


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

    assert stranger.client.get(KEPT).status_code in (401, 302)
    assert stranger.client.delete(f"{KEPT}/fw.bin", headers=TOKEN).status_code in (401, 302)
    assert in_the_store() == ["fw.bin", "fw.bin.meta"]


def test_a_delete_without_the_request_token_is_refused():
    kept("fw.bin")

    answer = Rig().client.delete(f"{KEPT}/fw.bin")

    assert answer.status_code in (400, 403)
    assert in_the_store() == ["fw.bin", "fw.bin.meta"]


def test_the_code_of_a_file_in_use_is_kept_in_one_place():
    assert kept_files.IN_USE == 32
    assert not hasattr(downloads, "_IN_USE") and not hasattr(kept_files, "_IN_USE")
