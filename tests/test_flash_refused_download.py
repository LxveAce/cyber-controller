"""A flash whose download was refused says why, and writes nothing.

The esptool path of the flash engine with the real download functions under it. The board and
the firmware's release are stood in for, and so is GitHub (``tests/github_stand_in.py``): no
esptool is started, no port is opened and nothing is fetched. A copy of the build that a flash
on an earlier day kept lies ready in every test, with its record, and a refused download must
not take it.
"""
from __future__ import annotations

import errno
import hashlib
import shutil
import urllib.error
from pathlib import Path

import conftest
import pytest

from src.core import downloads, flash_core
from src.core.flash_engine import FirmwareProfile, FlashEngine, FlashOutcome
from tests.github_stand_in import serve

pytestmark = pytest.mark.usefixtures("an_esp32_on_the_port")

PORT = "PORT-OF-A-TEST"
FILE = "https://github.com/someone/firmware/releases/download/v1/fw.bin"
BODY = b"\xe9" + b"THE BUILD OF THE RELEASE" * 40


@pytest.fixture(autouse=True)
def an_empty_store():
    folder = Path(downloads.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder)
    flash_core._downloaded_paths.clear()


class Core:
    """The firmware's side of a flash: a release with one build, and the write."""

    image_model = flash_core.IMAGE_MERGED

    def __init__(self, a_build: dict):
        self.builds, self.written = [a_build], []

    def latest_release(self):
        return ("v1", self.builds)

    def variants_for_chip(self, assets, chip):
        return list(assets)

    def support_files(self, chip, cache, on_line):
        return None

    def has_boot_chain(self, chip):
        return True

    def app_offset(self, chip):
        return "0x0"

    def flash_assets(self, port, chip, app_path, on_line, **options):
        self.written.append(Path(app_path).read_bytes())
        return 0


KEPT = b"\xe9" + b"A KEPT COPY" * 8


class Flash:
    """One flash of a build, with a copy of fw.bin that an earlier flash kept lying ready."""

    def __init__(self, monkeypatch, tmp_path, a_build: dict):
        self.core, self.said = Core(a_build), []
        monkeypatch.setattr(flash_core, "get_profile", lambda core_id: self.core)
        # Written with the plain file functions: a test stands in for the store's.
        kept = Path(downloads.folder(), "fw.bin")
        kept.write_bytes(KEPT)
        Path(f"{kept}.meta").write_text("".join(f"{line}\n" for line in (
            f"address={FILE}", f"sha256={hashlib.sha256(KEPT).hexdigest()}", f"size={len(KEPT)}",
            "fetched=20261120_140300", "firmware=marauder", "release=v0", "build=fw.bin")))

    def outcome(self) -> FlashOutcome:
        profile = FirmwareProfile(chip="auto", core_id="marauder")
        return FlashEngine().flash_outcome(
            PORT, profile, lambda percent, message: self.said.append((percent, message)))


def build(name: str = "fw.bin", **says) -> dict:
    return {"name": name, "url": FILE, "chip": "esp32", "label": "A board", **says}


def digest_of(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


def no_room(path, how="r", **more):
    """A disk that takes no more: what is on it can still be read."""
    if "w" not in how:
        return open(path, how, **more)
    raise OSError(errno.ENOSPC, "No space left on device", path)


def held_by_a_tool(kept, aside):
    raise PermissionError(errno.EACCES, "The process cannot access the file because it is being "
                          "used by another process", kept, 32, aside)


def read_only(source, target):
    raise PermissionError(errno.EACCES, "Access is denied", source, 5, target)


REFUSALS = {
    "a name of a device": (
        build("COM3.bin"), BODY, None,
        "Nothing was written. 'COM3.bin' is not a name the app keeps a file under."),
    "listed as too large": (
        build(size=170_272_165), BODY, None,
        "Nothing was written. fw.bin is 163 MB, and the app takes a download of 64 MB at most."),
    "ended early": (
        build(size=len(BODY)), BODY[:-1], None,
        "Nothing was written. The download of fw.bin ended early. Try again."),
    "longer than listed": (
        build(size=len(BODY) - 1), BODY, None,
        "Nothing was written. The download of fw.bin is not the file the release lists. It is "
        "longer than the release says. Try again."),
    "over all that is kept": (
        build(size=len(BODY)), BODY,
        (downloads, "_kept_bytes", lambda folder, but: downloads.MOST_KEPT_BYTES),
        "Nothing was written. The app keeps 2 GB of downloads at most, and fw.bin would go over "
        "it. Delete kept downloads to make room."),
    "a disk that takes no more": (
        build(), BODY, (downloads, "open", no_room),
        "Nothing was written. fw.bin could not be kept on this computer. The system said: No "
        "space left on device."),
    "in use": (
        build(), BODY, (downloads.os, "replace", held_by_a_tool),
        "Nothing was written. fw.bin is in use. Try again when that is done. The system said: "
        "The process cannot access the file because it is being used by another process."),
    "a file the system will not replace": (
        build(), BODY, (downloads.os, "replace", read_only),
        "Nothing was written. fw.bin could not be kept on this computer. The system said: "
        "Access is denied."),
    "not the file the release lists": (
        build(digest=digest_of(b"ANOTHER FILE")), BODY, None,
        "Nothing was written. The download of fw.bin is not the file the release lists. Its "
        "SHA-256 differs. Try again."),
}


@pytest.mark.parametrize("refusal", sorted(REFUSALS))
def test_a_refused_download_ends_the_flash_with_its_words(monkeypatch, tmp_path, refusal):
    a_build, served, stood_in, words = REFUSALS[refusal]
    serve(monkeypatch, {FILE: served})
    if stood_in:
        monkeypatch.setattr(*stood_in, raising=False)
    flash = Flash(monkeypatch, tmp_path, a_build)

    outcome = flash.outcome()

    assert outcome == FlashOutcome(False, message=words, wrote=False, chip="esp32")
    assert flash.said[-1] == (0, words)
    assert flash.core.written == [], "nothing was written, and no kept copy in its place"
    assert not any("[kept]" in message for _percent, message in flash.said)


def test_a_download_that_is_not_refused_is_written(monkeypatch, tmp_path):
    serve(monkeypatch, {FILE: BODY})
    flash = Flash(monkeypatch, tmp_path, build(size=len(BODY), digest=digest_of(BODY)))

    outcome = flash.outcome()

    assert outcome.ok and outcome.wrote and outcome.message == ""
    assert flash.core.written == [BODY]


def test_a_download_github_could_not_answer_goes_on_to_the_kept_copy(monkeypatch, tmp_path):
    serve(monkeypatch, {FILE: urllib.error.URLError("the network is down")})
    flash = Flash(monkeypatch, tmp_path, build())

    outcome = flash.outcome()

    assert outcome.ok and outcome.wrote
    assert flash.core.written == [KEPT]


def test_a_download_github_does_not_have_takes_no_kept_copy(monkeypatch, tmp_path):
    serve(monkeypatch, {})
    flash = Flash(monkeypatch, tmp_path, build())

    outcome = flash.outcome()

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32", message=(
        "Nothing was written. GitHub has no release of marauder at its address. The repository "
        "may be private, or the release gone."))
    assert flash.core.written == []


def test_a_download_that_fails_with_a_value_error_of_no_refusal_takes_no_kept_copy(
        monkeypatch, tmp_path):
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("another.bin", b"NOT THE MEMBER")
    serve(monkeypatch, {FILE: buffer.getvalue()})
    flash = Flash(monkeypatch, tmp_path, build("board.zip", zip_member="app.bin"))

    outcome = flash.outcome()

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32", message=(
        "Nothing was written. board.zip could not be downloaded: zip 'board.zip' has no member "
        "named 'app.bin' (has: another.bin)"))
    assert flash.core.written == []


def test_a_disk_that_is_full_when_the_file_is_closed_takes_no_kept_copy(monkeypatch, tmp_path):
    class FullWhenClosed:
        def __init__(self, real):
            self.real = real

        def write(self, piece):
            raise OSError(errno.ENOSPC, "No space left on device")

        def close(self):
            self.real.close()
            raise OSError(errno.ENOSPC, "No space left on device")

        def __enter__(self):
            return self

        def __exit__(self, *failure):
            self.close()

    serve(monkeypatch, {FILE: BODY})
    monkeypatch.setattr(downloads, "open", lambda path, how="r", **more: (
        FullWhenClosed(open(path, how)) if "w" in how else open(path, how, **more)),
        raising=False)
    flash = Flash(monkeypatch, tmp_path, build())

    outcome = flash.outcome()

    words = ("Nothing was written. fw.bin could not be kept on this computer. The system said: "
             "No space left on device.")
    assert outcome == FlashOutcome(False, message=words, wrote=False, chip="esp32")
    assert flash.core.written == []
