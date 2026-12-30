"""Offline fallback requires a matching firmware, build and digest with boot files from the
same archive or requested URL. A network failure, server outage or rate limit can permit
reuse. Simulated GitHub and esptool keep RNode and Marauder tests offline and away from
hardware.
"""
from __future__ import annotations

import datetime
import email.message
import errno
import hashlib
import io
import json
import os
import shutil
import tempfile
import types
import urllib.error
import zipfile
from dataclasses import replace
from pathlib import Path

import conftest
import pytest

from src.core import downloads, flash_core, flash_engine, kept_files, releases
from src.core.flash_engine import FirmwareProfile, FlashEngine
from tests.esp_image_vectors import MIB, binary_partition_table, esp_image_bytes
from tests.github_stand_in import Answer, asset, refusal_sent_at, serve

PORT = "PORT-OF-A-TEST"
RNODE_API = "https://api.github.com/repos/markqvist/RNode_Firmware/releases/latest"
MARAUDER_API = "https://api.github.com/repos/justcallmekoko/ESP32Marauder/releases/latest"
TREE = "https://raw.githubusercontent.com/justcallmekoko/ESP32Marauder/{branch}/FlashFiles/"
VERIFIED = ["Wrote 1052672 bytes (642318 compressed) at 0x00010000 in 9.6 seconds.",
            "Hash of data verified."]
OFFLINE = urllib.error.URLError("the network is down")
NO_NETWORK = "GitHub could not be reached. The system said: the network is down."
CHECK = "Check the connection and flash again."


@pytest.fixture(autouse=True)
def empty_stores(monkeypatch, tmp_path):
    for folder in (downloads.folder(), releases._STORE.folder()):
        assert Path(conftest.TEST_HOME).resolve() in Path(folder).resolve().parents, folder
        shutil.rmtree(folder)
    a_new_run(monkeypatch)
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))


def a_new_run(monkeypatch) -> None:
    """What a run of the app keeps in memory is gone when it starts again."""
    flash_core._downloaded_paths.clear()
    monkeypatch.setattr(releases, "_held_until", 0.0)


def archive(**members: bytes) -> bytes:
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as z:
        for name, content in members.items():
            z.writestr(zipfile.ZipInfo(name, date_time=(2026, 4, 24, 8, 51, 44)), content)
    return packed.getvalue()


def refusal(status: int, **named) -> urllib.error.HTTPError:
    headers = email.message.Message()
    for name, value in named.items():
        headers[name.replace("_", "-")] = str(value)
    return urllib.error.HTTPError("https://api.github.com/", status, "refused", headers, None)


class Esptool:
    """esptool, stood in for: each start notes the files it was handed by their places, with
    their bytes as they were when it started."""

    def __init__(self, monkeypatch):
        self.handed: list[dict] = []
        #: The folders of the files of each start.
        self.folders: list[set] = []
        monkeypatch.setattr(flash_core, "_run_stream", self.run)

    def run(self, argv, on_line, *, result=False):
        files = {place: path for place, path in zip(argv, argv[1:])
                 if place.startswith("0x") and os.path.isfile(path)}
        self.handed.append({place: Path(path).read_bytes() for place, path in files.items()})
        self.folders.append({str(Path(path).parent) for path in files.values()})
        for line in VERIFIED:
            on_line(line)
        return 0


def a_board(monkeypatch, chip: str, flash_mb: int = 8) -> None:
    monkeypatch.setattr(flash_core, "read_board",
                        lambda port, on_line: flash_core.Board(chip, flash_mb))


def flash(name: str, core_id: str, **profile):
    said = []
    outcome = FlashEngine().flash_outcome(
        PORT, FirmwareProfile(name=name, core_id=core_id, **profile),
        lambda percent, message: said.append(message))
    return outcome, said


RNODE_ZIP = "rnode_firmware_t3s3.zip"
RNODE_APP = "rnode_firmware_t3s3_rnode_firmware_t3s3.bin"


def rnode_files(tag: str) -> dict:
    return {"rnode_firmware_t3s3.bin": esp_image_bytes(kind="app", chip_id=9, flash_size_code=2)
            + f"the app of {tag}".encode(),
            "rnode_firmware_t3s3.bootloader": f"the bootloader of {tag}".encode(),
            "rnode_firmware_t3s3.partitions": f"the table of {tag}".encode(),
            "rnode_firmware_t3s3.boot_app0": f"boot_app0 of {tag}".encode(),
            "console_image.bin": f"the console of {tag}".encode()}


def written_rnode(tag: str) -> dict:
    files = rnode_files(tag)
    return {"0x0": files["rnode_firmware_t3s3.bootloader"],
            "0x8000": files["rnode_firmware_t3s3.partitions"],
            "0xe000": files["rnode_firmware_t3s3.boot_app0"],
            "0x210000": files["console_image.bin"],
            "0x10000": files["rnode_firmware_t3s3.bin"]}


def rnode_address(tag: str) -> str:
    return f"https://github.com/markqvist/RNode_Firmware/releases/download/{tag}/{RNODE_ZIP}"


def rnode_release(tag: str, **more) -> dict:
    """What GitHub answers for RNode's release *tag*: its list, and its archive."""
    body = archive(**{**rnode_files(tag), **more})
    listed = {"tag_name": tag, "assets": [asset(RNODE_ZIP, body, repo="markqvist/RNode_Firmware",
                                               tag=tag)]}
    return {RNODE_API: json.dumps(listed).encode(), rnode_address(tag): body}


def flash_rnode(monkeypatch):
    a_board(monkeypatch, "esp32s3")
    return flash("RNode", "rnode")


def rnode_was_flashed_once(monkeypatch, tag: str = "1.86") -> Esptool:
    serve(monkeypatch, rnode_release(tag))
    esptool = Esptool(monkeypatch)
    outcome, _said = flash_rnode(monkeypatch)
    assert outcome.ok and esptool.handed == [written_rnode(tag)]
    return esptool


def kept_on(name: str) -> str:
    when = downloads.kept_on(downloads.record_of(os.path.join(downloads.folder(), name)))
    return f"{when:%Y-%m-%d} at {when:%H:%M}"


def select_rnode_by_ending(monkeypatch):
    select = FlashEngine._build_for_board

    def by_ending(*args):
        return {**select(*args), "zip_member": "", "zip_member_ending": "t3s3.bin"}

    monkeypatch.setattr(FlashEngine, "_build_for_board", by_ending)


@pytest.mark.parametrize("by_ending", [False, True], ids=["name", "suffix"])
def test_rnode_is_flashed_from_its_kept_copy_in_a_later_run_and_says_which(monkeypatch, by_ending):
    rnode_was_flashed_once(monkeypatch)
    if by_ending:
        select_rnode_by_ending(monkeypatch)
    a_new_run(monkeypatch)
    github = serve(monkeypatch, {RNODE_API: OFFLINE})
    esptool = Esptool(monkeypatch)

    outcome, said = flash_rnode(monkeypatch)

    message = (f"Flashed the copy of {RNODE_ZIP} from release 1.86, kept on this computer on "
               f"{kept_on(RNODE_APP)}. {NO_NETWORK}")
    assert (outcome.ok, outcome.wrote, outcome.verified, outcome.message) == (
        True, True, True, message)
    assert said[-1] == message
    assert esptool.handed == [written_rnode("1.86")]
    assert github.asked == [RNODE_API], "nothing but the release was asked for"
    assert (f"[release] {NO_NETWORK} The list of builds kept on this computer is used, and "
            "nothing is downloaded.") in said
    assert "[kept] rnode_firmware_t3s3.bin: the copy kept on this computer" in said
    assert "[kept] rnode_firmware_t3s3.bootloader: the copy kept on this computer" in said


def test_a_kept_copy_is_handed_to_esptool_as_a_copy_of_the_flashs_own(monkeypatch):
    rnode_was_flashed_once(monkeypatch)
    serve(monkeypatch, {RNODE_API: OFFLINE})
    esptool = Esptool(monkeypatch)

    outcome, _said = flash_rnode(monkeypatch)

    assert outcome.ok and len(esptool.folders[0]) == 1
    (folder,) = esptool.folders[0]
    assert Path(folder).parent == Path(tempfile.gettempdir())
    assert Path(folder).name.startswith("cc-flash-")


def test_the_sha256_is_held_against_the_copy_that_is_handed(monkeypatch):
    """The copy, and not the kept file, is what esptool writes, so it is what is held."""
    rnode_was_flashed_once(monkeypatch)
    serve(monkeypatch, {RNODE_API: OFFLINE})
    esptool = Esptool(monkeypatch)
    copy_into = flash_core.copy_into

    def a_copy_that_came_out_otherwise(path, folder):
        copied = copy_into(path, folder)
        with open(copied, "ab") as f:
            f.write(b"one byte more")
        return copied

    monkeypatch.setattr(flash_core, "copy_into", a_copy_that_came_out_otherwise)

    outcome, _said = flash_rnode(monkeypatch)

    assert outcome.message.startswith(f"Nothing was written. The copy of {RNODE_ZIP} kept on this "
                                      "computer has changed.")
    assert esptool.handed == []


def test_a_kept_copy_that_cannot_be_copied_for_the_flash_writes_nothing(monkeypatch):
    rnode_was_flashed_once(monkeypatch)
    serve(monkeypatch, {RNODE_API: OFFLINE})
    esptool = Esptool(monkeypatch)
    monkeypatch.setattr(flash_core, "copy_into",
                        raises(OSError(errno.ENOSPC, "No space left on device")))

    outcome, said = flash_rnode(monkeypatch)

    assert (outcome.ok, outcome.wrote, outcome.message) == (False, False, (
        f"Nothing was written. {RNODE_APP} could not be copied for this flash. The system said: "
        "No space left on device."))
    assert esptool.handed == [] and said[-1] == outcome.message


def test_nothing_a_flash_noted_of_its_release_is_left_after_it(monkeypatch):
    rnode_was_flashed_once(monkeypatch)
    assert flash_engine._OF_ITS_RELEASE.get() is None


@pytest.mark.parametrize("cannot", [
    refusal(429, Retry_After=120), refusal(403, X_RateLimit_Remaining=0), OFFLINE, refusal(502),
    TimeoutError("timed out")],
    ids=["limit", "used up", "no network", "server", "a time-out"])
def test_every_way_github_cannot_be_asked_takes_the_kept_copy(monkeypatch, cannot):
    rnode_was_flashed_once(monkeypatch)
    a_new_run(monkeypatch)
    serve(monkeypatch, {RNODE_API: cannot})
    esptool = Esptool(monkeypatch)

    outcome, _said = flash_rnode(monkeypatch)

    assert outcome.ok and outcome.message.startswith(f"Flashed the copy of {RNODE_ZIP}")
    assert esptool.handed == [written_rnode("1.86")]


@pytest.mark.parametrize("failure, words", [
    (refusal(404), "GitHub has no release of RNode at its address. The repository may be "
                   "private, or the release gone."),
    (refusal(401), "GitHub refused to give the latest release of RNode (HTTP 401)."),
    (Answer(b"", declares=4 * MIB + 1),
     "GitHub's answer is 5 MB, and the app takes a download of 4 MB at most."),
    (Answer(b'{"tag_name": "1.87"}', declares=40),
     "The download of GitHub's answer ended early. Try again."),
    (json.dumps({"assets": []}).encode(), "GitHub's answer for RNode names no release."),
], ids=["no release", "refused", "too long", "ended early", "no tag"])
def test_a_refusal_that_is_not_a_failure_to_ask_takes_no_kept_copy(monkeypatch, failure, words):
    rnode_was_flashed_once(monkeypatch)
    serve(monkeypatch, {RNODE_API: failure})
    esptool = Esptool(monkeypatch)

    outcome, said = flash_rnode(monkeypatch)

    assert (outcome.ok, outcome.wrote, outcome.message) == (
        False, False, f"Nothing was written. {words}")
    assert esptool.handed == [] and not any("[kept]" in line for line in said)


def test_a_profile_that_cannot_find_its_builds_takes_no_kept_copy(monkeypatch):
    rnode_was_flashed_once(monkeypatch)
    serve(monkeypatch, {RNODE_API: OFFLINE})
    monkeypatch.setitem(flash_core.get_profile("rnode").cfg["resolver_params"]["per_board_zip"],
                        "boards", [{"board": "t3s3"}])
    esptool = Esptool(monkeypatch)

    outcome, _said = flash_rnode(monkeypatch)

    assert outcome.message == ("Nothing was written. The profile of RNode cannot find its "
                               "builds: 'chip'. That is a fault of the app, not of the board.")
    assert esptool.handed == []


def test_without_a_kept_answer_nothing_is_written(monkeypatch):
    serve(monkeypatch, {RNODE_API: OFFLINE})
    esptool = Esptool(monkeypatch)

    outcome, _said = flash_rnode(monkeypatch)

    assert (outcome.ok, outcome.wrote, outcome.message) == (
        False, False, f"Nothing was written. {NO_NETWORK} {CHECK}")
    assert esptool.handed == []


def test_with_the_list_kept_and_no_copy_of_the_build_nothing_is_written(monkeypatch):
    serve(monkeypatch, rnode_release("1.86"))
    with releases.asking(releases.PICKER_SECONDS):
        flash_core._github_latest(RNODE_API)
    serve(monkeypatch, {RNODE_API: OFFLINE})
    esptool = Esptool(monkeypatch)

    outcome, _said = flash_rnode(monkeypatch)

    assert (outcome.ok, outcome.wrote, outcome.message) == (False, False, (
        f"Nothing was written. {NO_NETWORK} {CHECK} No copy of {RNODE_ZIP} is kept on this "
        "computer."))
    assert esptool.handed == []


def test_a_kept_copy_whose_bytes_changed_is_not_written(monkeypatch):
    rnode_was_flashed_once(monkeypatch)
    kept = Path(downloads.folder(), RNODE_APP)
    kept.write_bytes(kept.read_bytes() + b"and one more byte")
    serve(monkeypatch, {RNODE_API: OFFLINE})
    esptool = Esptool(monkeypatch)

    outcome, _said = flash_rnode(monkeypatch)

    assert (outcome.ok, outcome.wrote, outcome.message) == (False, False, (
        f"Nothing was written. The copy of {RNODE_ZIP} kept on this computer has changed. Its "
        "SHA-256 differs. Delete it, and flash again when GitHub can be asked."))
    assert esptool.handed == []


@pytest.mark.parametrize("recorded", [False, True], ids=["damaged on disk", "arrived short"])
def test_offline_suffix_checks_the_zip_before_opening_it(monkeypatch, recorded):
    rnode_was_flashed_once(monkeypatch)
    path = Path(downloads.folder(), RNODE_ZIP)
    short = path.read_bytes()[:-22]
    if recorded:
        downloads.keep(lambda: Answer(short), str(path), rnode_address("1.86"), downloads.Said(),
                       downloads.MOST_ARCHIVE_BYTES, lambda line: None)
    else:
        path.write_bytes(short)
    serve(monkeypatch, {RNODE_API: OFFLINE})
    esptool = Esptool(monkeypatch)
    select_rnode_by_ending(monkeypatch)
    opened = []
    original = zipfile.ZipFile

    def track_open(name, *args, **kwargs):
        opened.append(name)
        return original(name, *args, **kwargs)

    monkeypatch.setattr(zipfile, "ZipFile", track_open)
    outcome, said = flash_rnode(monkeypatch)

    assert (outcome.ok, outcome.wrote) == (False, False)
    assert outcome.message.startswith("Nothing was written.") and RNODE_ZIP in outcome.message
    assert said[-1] == outcome.message
    assert bool(opened) == recorded and not esptool.handed


@pytest.mark.parametrize("by_ending", [False, True], ids=["older record", "suffix"])
def test_a_newer_zip_does_not_mean_the_kept_member_changed(monkeypatch, by_ending):
    rnode_was_flashed_once(monkeypatch)
    member = Path(downloads.folder(), RNODE_APP)
    before = member.read_bytes()
    if by_ending:
        select_rnode_by_ending(monkeypatch)
    else:
        record = downloads.record_of(str(member))
        downloads._write_record(str(member), record._replace(unique_member=""))
    newer = archive(**rnode_files("1.87"))
    downloads.keep(lambda: Answer(newer), os.path.join(downloads.folder(), RNODE_ZIP),
                   rnode_address("1.87"), downloads.Said(), downloads.MOST_ARCHIVE_BYTES,
                   lambda line: None)
    serve(monkeypatch, {RNODE_API: OFFLINE})
    esptool = Esptool(monkeypatch)

    outcome, said = flash_rnode(monkeypatch)

    assert (outcome.ok, outcome.wrote) == (False, False)
    assert outcome.message == (
        f"Nothing was written. The saved {RNODE_ZIP} does not match the archive that supplied "
        "rnode_firmware_t3s3.bin. Flash again when GitHub is available.")
    assert said[-1] == outcome.message and not esptool.handed
    assert member.read_bytes() == before


@pytest.mark.parametrize("field, value", [("firmware", "rnode_nrf"), ("build", "other.zip"),
                                          ("fetched", "yesterday")],
                         ids=["another firmware", "another build", "no time"])
def test_a_file_of_that_name_kept_for_another_firmware_or_build_is_not_written(monkeypatch, field,
                                                                               value):
    rnode_was_flashed_once(monkeypatch)
    meta = Path(downloads.folder(), RNODE_APP + ".meta")
    noted = dict(line.split("=", 1) for line in meta.read_text().splitlines())
    noted[field] = value
    meta.write_text("".join(f"{key}={line}\n" for key, line in noted.items()))
    serve(monkeypatch, {RNODE_API: OFFLINE})
    esptool = Esptool(monkeypatch)

    outcome, _said = flash_rnode(monkeypatch)

    assert outcome.message.endswith(f"No copy of {RNODE_ZIP} is kept on this computer.")
    assert esptool.handed == []


def test_the_boot_chain_comes_out_of_the_archive_the_kept_app_came_out_of(monkeypatch):
    """GitHub lists a newer release, and its archive cannot be fetched. The app of the release
    before is kept, and so is its boot chain: the board gets the two of one release."""
    rnode_was_flashed_once(monkeypatch, "1.86")
    a_new_run(monkeypatch)
    newer = rnode_release("1.87")
    newer[rnode_address("1.87")] = refusal(503)
    github = serve(monkeypatch, newer)
    esptool = Esptool(monkeypatch)

    outcome, said = flash_rnode(monkeypatch)

    assert outcome.ok and esptool.handed == [written_rnode("1.86")]
    assert outcome.message == (
        f"Flashed the copy of {RNODE_ZIP} from release 1.86, kept on this computer on "
        f"{kept_on(RNODE_APP)}. GitHub could not answer just now (HTTP 503).")
    assert github.asked == [RNODE_API, rnode_address("1.87")]
    assert ("[download] GitHub could not answer just now (HTTP 503). A copy kept on this "
            "computer is looked for.") in said


def test_a_boot_chain_taken_out_of_another_archive_than_the_app_is_not_written(monkeypatch):
    rnode_was_flashed_once(monkeypatch, "1.86")
    serve(monkeypatch, rnode_release("1.87"))
    monkeypatch.setattr(flash_core, "read_partition_table",
                        lambda port, chip, on_line, folder: binary_partition_table(8 * MIB))
    outcome, _said = flash("RNode", "rnode", flash_mode="app")
    assert outcome.ok, "the app of 1.87 alone was written"
    serve(monkeypatch, {RNODE_API: OFFLINE})
    esptool = Esptool(monkeypatch)

    outcome, _said = flash_rnode(monkeypatch)

    assert outcome.message == (f"Nothing was written. {NO_NETWORK} {CHECK} No copy of "
                               "rnode_firmware_t3s3.bootloader is kept on this computer.")
    assert esptool.handed == []


def test_a_boot_chain_of_another_archive_at_the_same_address_is_not_written(monkeypatch):
    """The release's archive was put there again with another app in it, under the same tag.
    The app of the new archive was flashed alone, so the boot chain kept is the old archive's."""
    rnode_was_flashed_once(monkeypatch, "1.86")
    rebuilt = esp_image_bytes(kind="app", chip_id=9, flash_size_code=2) + b"rebuilt"
    serve(monkeypatch, rnode_release("1.86", **{"rnode_firmware_t3s3.bin": rebuilt}))
    monkeypatch.setattr(flash_core, "read_partition_table",
                        lambda port, chip, on_line, folder: binary_partition_table(8 * MIB))
    outcome, _said = flash("RNode", "rnode", flash_mode="app")
    assert outcome.ok, "the app of the new archive alone was written"
    serve(monkeypatch, {RNODE_API: OFFLINE})
    esptool = Esptool(monkeypatch)

    outcome, _said = flash_rnode(monkeypatch)

    assert outcome.message == (f"Nothing was written. {NO_NETWORK} {CHECK} No copy of "
                               "rnode_firmware_t3s3.bootloader is kept on this computer.")
    assert esptool.handed == []


def test_a_download_that_is_refused_after_a_fresh_list_takes_no_kept_copy(monkeypatch):
    rnode_was_flashed_once(monkeypatch, "1.86")
    newer = rnode_release("1.87")
    newer[rnode_address("1.87")] = refusal(404)
    serve(monkeypatch, newer)
    esptool = Esptool(monkeypatch)

    outcome, _said = flash_rnode(monkeypatch)

    assert outcome.message == ("Nothing was written. GitHub has no release of RNode at its "
                               "address. The repository may be private, or the release gone.")
    assert esptool.handed == []


def test_a_download_that_fails_in_another_way_takes_no_kept_copy(monkeypatch):
    rnode_was_flashed_once(monkeypatch, "1.86")
    newer = rnode_release("1.87")
    newer[rnode_address("1.87")] = ValueError("a broken answer")
    serve(monkeypatch, newer)
    esptool = Esptool(monkeypatch)

    outcome, _said = flash_rnode(monkeypatch)

    assert outcome.message == (f"Nothing was written. {RNODE_ZIP} could not be downloaded: "
                               "a broken answer")
    assert esptool.handed == []


def raises(failure):
    def stand_in(*_args, **_kwargs):
        raise failure
    return stand_in


def fails_for(name: str, failure):
    """``_sha256_file``, which fails as *failure* for the file called *name* alone."""
    real = flash_core._sha256_file

    def sha256_file(path):
        if os.path.basename(path) == name:
            raise failure
        return real(path)
    return sha256_file


def a_fault_of_this_computer(monkeypatch, fault: str) -> str:
    """Make this computer's own disk fail as *fault* says, in the download step of a flash that
    GitHub answers. Gives what the system says of it."""
    if fault == "the archive is gone":
        failure = FileNotFoundError(errno.ENOENT, "No such file or directory")
        monkeypatch.setattr(zipfile, "ZipFile", raises(failure))
    elif fault == "another program holds the archive":
        failure = PermissionError(errno.EACCES, "The process cannot access the file because it "
                                  "is being used by another process", None, kept_files.IN_USE)
        monkeypatch.setattr(zipfile, "ZipFile", raises(failure))
    elif fault == "the kept archive cannot be opened":
        failure = PermissionError(errno.EACCES, "Permission denied")
        monkeypatch.setattr(flash_core, "_sha256_file", raises(failure))
    elif fault == "the kept member cannot be opened":
        failure = PermissionError(errno.EACCES, "Permission denied")
        monkeypatch.setattr(flash_core, "_sha256_file", fails_for(RNODE_APP, failure))
    else:
        failure = OSError(errno.EIO, "Input/output error")
        monkeypatch.setattr(zipfile.ZipFile, "open", raises(failure))
    return failure.strerror


@pytest.mark.parametrize("fault, release, name", [
    ("the archive is gone", "1.87", RNODE_ZIP),
    ("another program holds the archive", "1.87", RNODE_ZIP),
    ("the kept archive cannot be opened", "1.86", RNODE_ZIP),
    ("the kept member cannot be opened", "1.86", RNODE_APP),
    ("the archive cannot be unpacked", "1.87", RNODE_ZIP)])
def test_a_fault_of_this_computers_own_disk_takes_no_kept_copy(monkeypatch, fault, release,
                                                               name):
    """GitHub answered, so it can be asked: what failed is this computer's disk, and the copy
    kept of an earlier release is not written in place of the build asked for."""
    rnode_was_flashed_once(monkeypatch, "1.86")
    serve(monkeypatch, rnode_release(release))
    esptool = Esptool(monkeypatch)
    system_said = a_fault_of_this_computer(monkeypatch, fault)

    outcome, said = flash_rnode(monkeypatch)

    assert (outcome.ok, outcome.wrote, outcome.not_asked, outcome.message) == (
        False, False, "", f"Nothing was written. {name} kept on this computer could not be "
                          f"read. The system said: {system_said}.")
    assert esptool.handed == [] and not any("[kept]" in line for line in said)


def test_a_kept_copy_this_computer_cannot_read_writes_nothing(monkeypatch):
    rnode_was_flashed_once(monkeypatch)
    serve(monkeypatch, {RNODE_API: OFFLINE})
    esptool = Esptool(monkeypatch)
    monkeypatch.setattr(flash_core, "_sha256_file", fails_for(
        RNODE_APP, PermissionError(errno.EACCES, "Permission denied")))

    outcome, _said = flash_rnode(monkeypatch)

    assert (outcome.ok, outcome.wrote, outcome.message) == (False, False, (
        "Nothing was written. rnode_firmware_t3s3.bin kept on this computer could not be read. "
        "The system said: Permission denied."))
    assert esptool.handed == []


def test_an_archive_that_is_no_archive_takes_no_kept_copy(monkeypatch):
    rnode_was_flashed_once(monkeypatch, "1.86")
    serve(monkeypatch, rnode_release("1.87"))
    esptool = Esptool(monkeypatch)
    monkeypatch.setattr(zipfile, "ZipFile", raises(zipfile.BadZipFile("File is not a zip file")))

    outcome, said = flash_rnode(monkeypatch)

    assert (outcome.ok, outcome.wrote, outcome.not_asked, outcome.message) == (
        False, False, "", f"Nothing was written. {RNODE_ZIP} could not be downloaded: File is "
                          "not a zip file")
    assert esptool.handed == [] and not any("[kept]" in line for line in said)


def test_an_optional_part_whose_kept_copy_changed_writes_nothing(monkeypatch):
    rnode_was_flashed_once(monkeypatch)
    Path(downloads.folder(), "rnode_firmware_t3s3_console_image.bin").write_bytes(b"another")
    serve(monkeypatch, {RNODE_API: OFFLINE})
    esptool = Esptool(monkeypatch)

    outcome, _said = flash_rnode(monkeypatch)

    assert outcome.message == (
        "Nothing was written. The copy of console_image.bin kept on this computer has changed. "
        "Its SHA-256 differs. Delete it, and flash again when GitHub can be asked.")
    assert esptool.handed == []


@pytest.mark.parametrize("has_zip", [True, False], ids=["original zip", "missing zip"])
def test_an_optional_file_with_an_old_record_needs_its_archive(monkeypatch, tmp_path, has_zip):
    rnode_was_flashed_once(monkeypatch)
    folder = Path(downloads.folder())
    console = folder / "rnode_firmware_t3s3_console_image.bin"
    record = downloads.record_of(str(console))
    downloads._write_record(str(console), record._replace(unique_member=""))
    if not has_zip:
        for name in (RNODE_ZIP, RNODE_ZIP + ".meta"):
            (folder / name).rename(tmp_path / name)
    a_new_run(monkeypatch)
    github = serve(monkeypatch, {RNODE_API: OFFLINE})
    esptool = Esptool(monkeypatch)

    outcome, said = flash_rnode(monkeypatch)

    assert (outcome.ok, outcome.wrote) == (has_zip, has_zip)
    assert github.asked == [RNODE_API]
    assert not any("console_image.bin" in line and "skipping" in line for line in said)
    if has_zip:
        assert esptool.handed == [written_rnode("1.86")]
    else:
        assert not esptool.handed
        assert outcome.message == (
            f"Nothing was written. The app needs {RNODE_ZIP} to verify the saved copy of "
            "console_image.bin. Flash again when GitHub is available.")


def test_a_kept_copy_whose_write_failed_does_not_say_it_was_flashed(monkeypatch):
    rnode_was_flashed_once(monkeypatch)
    serve(monkeypatch, {RNODE_API: OFFLINE})
    monkeypatch.setattr(flash_core, "_run_stream", lambda argv, on_line, *, result=False: 2)

    outcome, said = flash_rnode(monkeypatch)

    assert (outcome.ok, outcome.wrote, outcome.message) == (False, False, "")
    assert said[-1] == "Flash failed"


def test_an_optional_part_that_was_never_in_the_archive_is_passed_over_offline(monkeypatch):
    files = rnode_files("1.86")
    del files["console_image.bin"]
    body = archive(**files)
    serve(monkeypatch, {RNODE_API: json.dumps({"tag_name": "1.86", "assets": [asset(
        RNODE_ZIP, body, repo="markqvist/RNode_Firmware", tag="1.86")]}).encode(),
        rnode_address("1.86"): body})
    Esptool(monkeypatch)
    a_board(monkeypatch, "esp32s3")
    assert flash("RNode", "rnode")[0].ok
    serve(monkeypatch, {RNODE_API: OFFLINE})
    esptool = Esptool(monkeypatch)

    outcome, said = flash_rnode(monkeypatch)

    expected = written_rnode("1.86")
    del expected["0x210000"]
    assert outcome.ok and esptool.handed == [expected]
    assert "[info] optional member console_image.bin has no copy kept; skipping" in said


C5_APP = "esp32_marauder_v1_13_0_mini_v3.bin"
ESP32_APP = "esp32_marauder_v1_13_0_old_hardware.bin"
BOOT = {"0x1000": "MarauderV4/esp32_marauder.ino.bootloader.bin",
        "0x8000": "MarauderV4/esp32_marauder.ino.partitions.bin",
        "0xe000": "FlipperZeroMultiBoardS3/boot_app0.bin"}
KEPT_BOOT = {"0x1000": "marauder_esp32_bootloader.bin", "0x8000": "marauder_esp32_partitions.bin",
             "0xe000": "marauder_boot_app0.bin"}


def marauder_release(branch: str = "master") -> dict:
    apps = {ESP32_APP: esp_image_bytes(kind="app", chip_id=0, flash_size_code=2) + b"v1.13.0",
            C5_APP: esp_image_bytes(kind="app", chip_id=23, flash_size_code=2) + b"v1.13.0"}
    listed = {"tag_name": "v1.13.0", "assets": [
        asset(name, body, repo="justcallmekoko/ESP32Marauder", tag="v1.13.0")
        for name, body in apps.items()]}
    served = {MARAUDER_API: json.dumps(listed).encode()}
    served.update({asset(name, repo="justcallmekoko/ESP32Marauder",
                         tag="v1.13.0")["browser_download_url"]: body
                   for name, body in apps.items()})
    served.update({TREE.format(branch=branch) + path: f"{path} of the tree".encode()
                   for path in BOOT.values()})
    return served


def written_marauder() -> dict:
    return {**{place: f"{path} of the tree".encode() for place, path in BOOT.items()},
            "0x10000": esp_image_bytes(kind="app", chip_id=0, flash_size_code=2) + b"v1.13.0"}


def marauder_was_flashed_once(monkeypatch, branch: str = "master") -> None:
    serve(monkeypatch, marauder_release(branch))
    esptool = Esptool(monkeypatch)
    a_board(monkeypatch, "esp32", 4)
    outcome, _said = flash("Marauder", "marauder")
    assert outcome.ok and esptool.handed == [written_marauder()]


@pytest.mark.parametrize("branch", ["master", "main"])
def test_boot_files_all_kept_are_written_with_the_kept_app(monkeypatch, branch):
    marauder_was_flashed_once(monkeypatch, branch)
    a_new_run(monkeypatch)
    github = serve(monkeypatch, {MARAUDER_API: OFFLINE})
    esptool = Esptool(monkeypatch)

    outcome, _said = flash("Marauder", "marauder")

    assert outcome.ok and esptool.handed == [written_marauder()]
    assert outcome.message.startswith(f"Flashed the copy of {ESP32_APP} from release v1.13.0")
    assert github.asked == [MARAUDER_API]


def test_a_boot_file_that_is_not_kept_writes_nothing(monkeypatch):
    marauder_was_flashed_once(monkeypatch)
    os.remove(os.path.join(downloads.folder(), KEPT_BOOT["0x8000"]))
    serve(monkeypatch, {MARAUDER_API: OFFLINE})
    esptool = Esptool(monkeypatch)

    outcome, _said = flash("Marauder", "marauder")

    assert outcome.message == (f"Nothing was written. {NO_NETWORK} {CHECK} No copy of "
                               f"{KEPT_BOOT['0x8000']} is kept on this computer.")
    assert esptool.handed == []


def test_a_boot_file_kept_from_another_address_writes_nothing(monkeypatch):
    marauder_was_flashed_once(monkeypatch)
    meta = Path(downloads.folder(), KEPT_BOOT["0x8000"] + ".meta")
    meta.write_text(meta.read_text().replace(
        "address=https://raw.githubusercontent.com/justcallmekoko/ESP32Marauder/",
        "address=https://raw.githubusercontent.com/someone/another-firmware/"))
    serve(monkeypatch, {MARAUDER_API: OFFLINE})
    esptool = Esptool(monkeypatch)

    outcome, _said = flash("Marauder", "marauder")

    assert outcome.message == (f"Nothing was written. {NO_NETWORK} {CHECK} No copy of "
                               f"{KEPT_BOOT['0x8000']} is kept on this computer.")
    assert esptool.handed == []


@pytest.mark.parametrize("branch", ["master", "main"])
def test_a_boot_file_whose_bytes_changed_writes_nothing(monkeypatch, branch):
    marauder_was_flashed_once(monkeypatch, branch)
    Path(downloads.folder(), KEPT_BOOT["0x1000"]).write_bytes(b"another bootloader")
    serve(monkeypatch, {MARAUDER_API: OFFLINE})
    esptool = Esptool(monkeypatch)

    outcome, _said = flash("Marauder", "marauder")

    assert outcome.message == (
        f"Nothing was written. The copy of {KEPT_BOOT['0x1000']} kept on this computer has "
        "changed. Its SHA-256 differs. Delete it, and flash again when GitHub can be asked.")
    assert esptool.handed == []


def test_an_app_alone_on_a_c5_is_written_from_its_kept_copy_where_the_board_says(monkeypatch):
    table = binary_partition_table(4 * MIB)
    monkeypatch.setattr(flash_core, "read_partition_table",
                        lambda port, chip, on_line, folder: table)
    serve(monkeypatch, marauder_release())
    Esptool(monkeypatch)
    a_board(monkeypatch, "esp32c5", 4)
    assert flash("Marauder", "marauder", flash_mode="app")[0].ok
    a_new_run(monkeypatch)
    serve(monkeypatch, {MARAUDER_API: refusal(429)})
    esptool = Esptool(monkeypatch)

    outcome, _said = flash("Marauder", "marauder", flash_mode="app")

    app = esp_image_bytes(kind="app", chip_id=23, flash_size_code=2) + b"v1.13.0"
    assert (outcome.ok, outcome.mode) == (True, "app")
    assert esptool.handed == [{"0x10000": app}]
    assert outcome.message.startswith(f"Flashed the copy of {C5_APP} from release v1.13.0")
    assert "GitHub takes no more requests from this computer until" in outcome.message


def test_what_is_kept_beside_a_download_names_the_firmware_its_release_and_the_build(
        monkeypatch):
    rnode_was_flashed_once(monkeypatch)
    for name in (RNODE_ZIP, RNODE_APP):
        record = downloads.record_of(os.path.join(downloads.folder(), name))
        assert (record.firmware, record.release) == ("rnode", "1.86"), name
    assert downloads.record_of(os.path.join(downloads.folder(), RNODE_APP)).build == RNODE_ZIP
    body = rnode_release("1.86")[rnode_address("1.86")]
    assert downloads.record_of(os.path.join(downloads.folder(), RNODE_ZIP)).sha256 == (
        hashlib.sha256(body).hexdigest())


def utc_of(name: str) -> str:
    when = downloads.kept_on(downloads.record_of(os.path.join(downloads.folder(), name)))
    return releases.iso(when.timestamp())


def test_a_flash_names_the_release_it_wrote(monkeypatch):
    serve(monkeypatch, rnode_release("1.86"))
    Esptool(monkeypatch)

    outcome, _said = flash_rnode(monkeypatch)

    assert (outcome.ok, outcome.release, outcome.kept_copy, outcome.not_asked,
            outcome.wait_until) == (True, "1.86", "", "", "")


def test_a_flash_of_a_kept_copy_names_its_release_when_it_was_kept_and_why(monkeypatch):
    rnode_was_flashed_once(monkeypatch, "1.86")
    newer = rnode_release("1.87")
    newer[rnode_address("1.87")] = OFFLINE
    serve(monkeypatch, newer)
    Esptool(monkeypatch)

    outcome, _said = flash_rnode(monkeypatch)

    assert outcome.ok
    assert (outcome.release, outcome.kept_copy, outcome.not_asked, outcome.wait_until) == (
        "1.86", utc_of(RNODE_APP), "no network", "")


def test_a_kept_copy_under_a_limit_says_until_when(monkeypatch):
    rnode_was_flashed_once(monkeypatch)
    a_new_run(monkeypatch)
    serve(monkeypatch, {RNODE_API: refusal(429, Retry_After=120)})
    Esptool(monkeypatch)

    outcome, _said = flash_rnode(monkeypatch)

    assert outcome.ok and outcome.not_asked == "limit"
    assert outcome.wait_until == releases.iso(releases._held_until)


@pytest.mark.parametrize("failure, why", [(refusal(429), "limit"), (OFFLINE, "no network"),
                                          (refusal(404), "no release"), (refusal(401), "refused")],
                         ids=["limit", "no network", "no release", "refused"])
def test_a_flash_that_got_no_release_says_why_by_its_name(monkeypatch, failure, why):
    serve(monkeypatch, {RNODE_API: failure})
    Esptool(monkeypatch)

    outcome, _said = flash_rnode(monkeypatch)

    assert (outcome.ok, outcome.not_asked, outcome.release, outcome.kept_copy) == (
        False, why, "", "")
    assert bool(outcome.wait_until) is (why == "limit")


def test_a_flash_that_wrote_nothing_names_no_release(monkeypatch):
    listed = {"tag_name": "v1.13.0", "assets": [
        asset(name, repo="justcallmekoko/ESP32Marauder", tag="v1.13.0")
        for name in ("esp32_marauder_v1_13_0_old_hardware.bin", "esp32_marauder_v1_13_0_lddb.bin")]}
    serve(monkeypatch, {MARAUDER_API: json.dumps(listed).encode()})
    a_board(monkeypatch, "esp32", 4)

    outcome, _said = flash("Marauder", "marauder")

    assert len(outcome.choose_from) == 2 and outcome.release == ""


def test_a_write_that_failed_names_the_release_it_wrote(monkeypatch):
    serve(monkeypatch, rnode_release("1.86"))

    def fails_as_it_writes(argv, on_line, *, result=False):
        on_line("Writing at 0x00000000...")
        return 2

    monkeypatch.setattr(flash_core, "_run_stream", fails_as_it_writes)

    outcome, _said = flash_rnode(monkeypatch)

    assert (outcome.ok, outcome.wrote, outcome.release) == (False, True, "1.86")


def test_another_tool_says_why_it_got_no_release(monkeypatch):
    serve(monkeypatch, {
        "https://api.github.com/repos/portapack-mayhem/mayhem-firmware/releases/latest":
            refusal(429, Retry_After=60)})
    monkeypatch.setattr(shutil, "which", lambda program: "/usr/bin/" + program)

    outcome, _said = flash("Mayhem", "mayhem", backend="hackrf_spiflash")

    assert (outcome.ok, outcome.not_asked) == (False, "limit") and outcome.wait_until


MAYHEM_API = "https://api.github.com/repos/portapack-mayhem/mayhem-firmware/releases/latest"
REALTEK_API = "https://api.github.com/repos/someone/bw16-deauther/releases/latest"
LIMIT_WORDS = "Nothing was written. GitHub takes no more requests from this computer until"


def a_kept_answer(monkeypatch, address: str, age: float) -> None:
    """An answer GitHub gave *age* seconds ago for *address*, kept, with a build in it."""
    clock = Clock(NOW)
    monkeypatch.setattr(releases, "time", types.SimpleNamespace(time=clock.time))
    releases._keep(releases.Answer(address, "v2.4.0", [asset(
        "FIRMWARE_mayhem_v2.4.0.zip", b"a build", repo="portapack-mayhem/mayhem-firmware",
        tag="v2.4.0")], NOW - age))


@pytest.mark.parametrize("cannot, words", [
    (refusal(429, Retry_After=60), LIMIT_WORDS), (OFFLINE, f"Nothing was written. {NO_NETWORK}")],
    ids=["limit", "no network"])
@pytest.mark.parametrize("age", [60, 86400], ids=["a young kept answer", "an old kept answer"])
def test_a_tool_that_is_not_esptool_takes_no_kept_list(monkeypatch, cannot, words, age):
    a_kept_answer(monkeypatch, MAYHEM_API, age)
    github = serve(monkeypatch, {MAYHEM_API: cannot})
    monkeypatch.setattr(shutil, "which", lambda program: "/usr/bin/" + program)

    outcome, _said = flash("Mayhem", "mayhem", backend="hackrf_spiflash")

    assert (outcome.ok, outcome.wrote) == (False, False) and outcome.message.startswith(words)
    assert github.asked == [MAYHEM_API], "GitHub was asked, and nothing was downloaded"


@pytest.mark.parametrize("age", [60, 86400], ids=["a young kept answer", "an old kept answer"])
def test_the_realtek_tool_takes_no_kept_list(monkeypatch, age):
    from src.core.backends import rtl8720_backend

    a_kept_answer(monkeypatch, REALTEK_API, age)
    github = serve(monkeypatch, {REALTEK_API: refusal(429, Retry_After=60)})
    monkeypatch.setattr(flash_core.get_profile("rtl8720"), "latest_release",
                        lambda: flash_core._github_latest(REALTEK_API))
    monkeypatch.setattr(rtl8720_backend, "find_ambd_tool", lambda *_a: "/opt/realtek/tool")
    flashed = []
    monkeypatch.setattr(rtl8720_backend, "flash_ambd",
                        lambda port, bundle, **_options: flashed.append(port) or 0)

    outcome, _said = flash("BW16 deauther", "rtl8720", backend="rtl8720")

    assert (outcome.ok, outcome.wrote) == (False, False)
    assert outcome.message.startswith(LIMIT_WORDS)
    assert flashed == [] and github.asked == [REALTEK_API]


class Clock:
    """The clock ``releases`` reads, moved by the test."""

    def __init__(self, now: float):
        self.now = now

    def time(self) -> float:
        return self.now


NOW = 1_794_969_000.0


def a_picker():
    return FlashEngine().builds_of(FirmwareProfile(name="RNode", core_id="rnode", chip="esp32s3"))


def rnode_listed_at(monkeypatch, when: float) -> Clock:
    """RNode was flashed with the list GitHub gave at *when*. Gives the clock of ``releases``."""
    clock = Clock(when)
    monkeypatch.setattr(releases, "time", types.SimpleNamespace(time=clock.time))
    rnode_was_flashed_once(monkeypatch)
    return clock


def test_a_picker_says_when_github_gave_its_list_and_which_builds_are_kept(monkeypatch):
    rnode_listed_at(monkeypatch, NOW)
    serve(monkeypatch, {})

    listed = a_picker()

    assert [(build["name"], build["kept"]) for build in listed.builds] == [(RNODE_ZIP, "1.86")]
    assert (listed.problem, listed.asked, listed.not_asked, listed.wait_until, listed.fetched) == (
        "", releases.iso(NOW), "", "", True)


@pytest.mark.parametrize("later, day", [(660, False), (2 * 86400, True)],
                         ids=["the same day", "two days later"])
def test_a_picker_that_cannot_ask_github_gives_the_list_github_gave_last(monkeypatch, later, day):
    clock = rnode_listed_at(monkeypatch, NOW)
    clock.now = NOW + later
    github = serve(monkeypatch, {RNODE_API: OFFLINE})

    listed = a_picker()

    given = datetime.datetime.fromtimestamp(NOW)
    when = f"on {given:%Y-%m-%d} at {given:%H:%M}" if day else f"at {given:%H:%M}"
    assert [build["name"] for build in listed.builds] == [RNODE_ZIP]
    assert listed.problem == f"{NO_NETWORK} {CHECK} This is the list GitHub gave {when}."
    assert (listed.asked, listed.not_asked, listed.fetched) == (
        releases.iso(NOW), "no network", True)
    assert github.asked == [RNODE_API]


def test_a_picker_under_a_limit_says_until_when(monkeypatch):
    clock = rnode_listed_at(monkeypatch, NOW)
    clock.now = NOW + releases.PICKER_SECONDS
    serve(monkeypatch, {RNODE_API: refusal(429, Retry_After=300)})

    listed = a_picker()

    assert (listed.not_asked, listed.wait_until) == ("limit", releases.iso(NOW + 900))
    assert listed.builds and listed.builds[0]["kept"] == "1.86"


@pytest.mark.parametrize("off", [-7200, 7200],
                         ids=["a clock two hours behind", "a clock two hours ahead"])
def test_on_a_clock_two_hours_off_a_limit_says_what_is_kept_and_until_when(monkeypatch, off):
    clock = rnode_listed_at(monkeypatch, NOW + off)
    clock.now += releases.PICKER_SECONDS
    sent = NOW + releases.PICKER_SECONDS
    serve(monkeypatch, {RNODE_API: refusal_sent_at(sent, 403, X_RateLimit_Remaining=0,
                                                   X_RateLimit_Reset=int(sent) + 900)})

    listed = a_picker()

    assert (listed.not_asked, listed.wait_until) == ("limit", releases.iso(clock.now + 900))
    assert listed.builds[0]["kept"] == "1.86"
    Esptool(monkeypatch)
    outcome, _said = flash_rnode(monkeypatch)
    assert (outcome.ok, outcome.release, outcome.wait_until) == (
        True, "1.86", releases.iso(clock.now + 900))


def test_a_flash_asks_github_though_a_picker_was_given_a_list_a_moment_ago(monkeypatch):
    github = serve(monkeypatch, rnode_release("1.86"))
    assert a_picker().builds
    github.files = rnode_release("1.87")
    esptool = Esptool(monkeypatch)

    outcome, _said = flash_rnode(monkeypatch)

    assert outcome.ok and esptool.handed == [written_rnode("1.87")]
    assert github.asked == [RNODE_API, RNODE_API, rnode_address("1.87")]


def test_nothing_is_left_asking_after_a_picker(monkeypatch):
    serve(monkeypatch, rnode_release("1.86"))
    a_picker()
    assert releases._ASKING.get() is None
    serve(monkeypatch, {RNODE_API: refusal(404)})
    a_picker()
    assert releases._ASKING.get() is None


def test_a_picker_given_a_list_by_github_now_says_when(monkeypatch):
    clock = Clock(NOW)
    monkeypatch.setattr(releases, "time", types.SimpleNamespace(time=clock.time))
    serve(monkeypatch, rnode_release("1.86"))

    listed = a_picker()

    assert (listed.asked, listed.problem, listed.not_asked) == (releases.iso(NOW), "", "")


def test_a_build_with_no_copy_kept_says_so(monkeypatch):
    serve(monkeypatch, rnode_release("1.86"))

    listed = a_picker()

    assert [(build["name"], build["kept"]) for build in listed.builds] == [(RNODE_ZIP, "")]


@pytest.mark.parametrize("deleted, kept", [(RNODE_APP, ""), (RNODE_ZIP, "1.86")],
                         ids=["the member", "the archive"])
def test_a_build_out_of_an_archive_is_kept_where_its_member_is(monkeypatch, deleted, kept):
    """A flash that cannot ask GitHub takes the member a build names, never its archive."""
    rnode_was_flashed_once(monkeypatch)
    assert downloads.delete(deleted)
    serve(monkeypatch, rnode_release("1.86"))

    assert [(build["name"], build["kept"]) for build in a_picker().builds] == [(RNODE_ZIP, kept)]

    serve(monkeypatch, {RNODE_API: OFFLINE})
    outcome, _said = flash_rnode(monkeypatch)
    assert outcome.ok is bool(kept), "a flash takes the copy the picker said is kept, or none"


def test_a_copy_kept_of_another_firmware_is_not_the_builds(monkeypatch):
    rnode_was_flashed_once(monkeypatch)
    for name in (RNODE_ZIP, RNODE_APP):
        meta = Path(downloads.folder(), name + ".meta")
        meta.write_text(meta.read_text().replace("firmware=rnode", "firmware=rnode_nrf"))

    assert a_picker().builds[0]["kept"] == ""


MAYHEM_ZIP = "FIRMWARE_mayhem_v2.4.0.zip"
#: Mayhem's one archive holds a build for each HackRF board, and a flash is handed the member
#: of the board it names.
MAYHEM_MEMBERS = {"hackrf": "firmware/firmware_hackrf.bin",
                  "portarf": "firmware/firmware_portarf.bin",
                  "hpro": "firmware/firmware_hpro.bin"}


def mayhem_release() -> dict:
    body = archive(**{member: b"\x5a" * 1024 for member in MAYHEM_MEMBERS.values()})
    listed = {"tag_name": "v2.4.0", "assets": [asset(
        MAYHEM_ZIP, body, repo="portapack-mayhem/mayhem-firmware", tag="v2.4.0")]}
    address = ("https://github.com/portapack-mayhem/mayhem-firmware/releases/download/v2.4.0/"
               + MAYHEM_ZIP)
    return {MAYHEM_API: json.dumps(listed).encode(), address: body}


def test_a_build_whose_flash_takes_no_kept_copy_is_not_said_to_be_kept(monkeypatch):
    """Only esptool's path writes a kept copy where GitHub cannot be asked. A build that goes
    to another tool needs GitHub at the time of its flash, whatever is kept of it."""
    github = serve(monkeypatch, mayhem_release())
    monkeypatch.setattr(shutil, "which", lambda program: "/usr/bin/" + program)
    monkeypatch.setattr(flash_core, "_run_stream", lambda argv, on_line, *, result=False: 0)
    mayhem = FirmwareProfile(name="Mayhem", core_id="mayhem", backend="hackrf_spiflash",
                             chip="lpc43xx", variant="hackrf")
    outcome = FlashEngine().flash_outcome(PORT, mayhem)
    assert outcome.ok and sorted(name for name, _record in downloads.kept()) == [
        MAYHEM_ZIP, "FIRMWARE_mayhem_v2.4.0_firmware_hackrf.bin"]

    assert [(build["name"], build["kept"]) for build in FlashEngine().builds_of(mayhem).builds] \
        == [(f"FIRMWARE_mayhem_v2.4.0-{word}", "") for word in MAYHEM_MEMBERS]

    github.files[MAYHEM_API] = OFFLINE
    outcome = FlashEngine().flash_outcome(PORT, mayhem)
    assert (outcome.ok, outcome.wrote) == (False, False), "a flash takes no kept copy of it"


MESHTASTIC_API = "https://api.github.com/repos/meshtastic/firmware/releases/latest"


def meshtastic_release() -> dict:
    files, assets = {}, []
    for chip, member in (("esp32s3", "firmware-heltec-v3-2.6.0.factory.bin"),
                         ("nrf52840", "firmware-rak4631-2.6.0.uf2")):
        name = f"firmware-{chip}-2.6.0.zip"
        body = archive(**{member: b"\x5a" * 1024})
        assets.append(asset(name, body, repo="meshtastic/firmware", tag="v2.6.0"))
        files[f"https://github.com/meshtastic/firmware/releases/download/v2.6.0/{name}"] = body
    return {MESHTASTIC_API: json.dumps({"tag_name": "v2.6.0", "assets": assets}).encode(),
            **files}


@pytest.mark.parametrize("chip, board, kept", [("esp32s3", "heltec-v3", "v2.6.0"),
                                               ("nrf52840", "rak4631", "")],
                         ids=["esptool writes it", "copied as a UF2"])
def test_a_build_is_said_to_be_kept_by_the_tool_its_own_chip_goes_to(monkeypatch, chip, board,
                                                                     kept):
    serve(monkeypatch, meshtastic_release())
    meshtastic = FlashEngine().load_profile(
        Path(flash_engine.__file__).parents[1] / "config" / "profiles" / "meshtastic.json")
    core = flash_core.get_profile("meshtastic")
    tag, assets = core.latest_release()
    (build,) = [found for found in core.variants_for_chip(assets, chip) if board in found["name"]]
    flash_core.download_variant_image({**build, "firmware": "meshtastic", "release": tag},
                                      flash_core.cache_dir(), lambda line: None)

    for profile in (meshtastic, replace(meshtastic, chip=chip)):
        listed = FlashEngine().builds_of(profile, chip).builds
        assert [found["kept"] for found in listed if found["name"] == build["name"]] == [kept]


@pytest.mark.parametrize("failure, why", [(OFFLINE, "no network"), (refusal(404), "no release"),
                                          (refusal(429, Retry_After=60), "limit")],
                         ids=["no network", "no release", "limit"])
def test_a_picker_with_no_list_kept_says_why_and_that_none_was_given(monkeypatch, failure, why):
    serve(monkeypatch, {RNODE_API: failure})

    listed = a_picker()

    assert (listed.builds, listed.asked, listed.not_asked, listed.fetched) == ([], "", why, False)
    assert listed.problem.startswith("GitHub")
    assert bool(listed.wait_until) is (why == "limit")


def test_a_copy_whose_record_says_no_time_is_not_offered_as_kept(monkeypatch):
    rnode_was_flashed_once(monkeypatch)
    for name in (RNODE_ZIP, RNODE_APP):
        meta = Path(downloads.folder(), name + ".meta")
        meta.write_text(meta.read_text().replace("fetched=", "fetched=not a time "))

    assert a_picker().builds[0]["kept"] == ""


@pytest.mark.parametrize("given", ["NaN", "1e400", "-1", "1e30"],
                         ids=["no number", "endless", "before the clock began", "far later"])
def test_a_picker_with_a_kept_answer_of_no_real_time_says_why_and_does_not_raise(monkeypatch,
                                                                                given):
    Path(releases._path_of(RNODE_API)).write_text(
        f'{{"address": "{RNODE_API}", "tag": "1.86", "assets": [], "given": {given}}}')
    serve(monkeypatch, {RNODE_API: OFFLINE})

    listed = a_picker()

    assert (listed.builds, listed.asked, listed.not_asked, listed.fetched) == (
        [], "", "no network", False)
    assert listed.problem == f"{NO_NETWORK} {CHECK}"


def test_a_picker_of_a_list_kept_by_github_refusing_takes_no_kept_list(monkeypatch):
    clock = rnode_listed_at(monkeypatch, NOW)
    clock.now = NOW + releases.PICKER_SECONDS
    serve(monkeypatch, {RNODE_API: refusal(404)})

    listed = a_picker()

    assert (listed.builds, listed.not_asked, listed.fetched) == ([], "no release", False)
