"""A flash writes what was asked for, to the chip it is for, or nothing.

The esptool path of the flash engine, with stand-ins for the board, for the release and for
esptool. Each refusal is checked for what it says and for what did not happen: nothing fetched
that was not needed, nothing downloaded, nothing written. No esptool is started, no port is
opened and nothing is fetched.
"""
from __future__ import annotations

import hashlib
import shutil
import struct
import urllib.error
from pathlib import Path

import conftest
import pytest

from src.core import downloads, flash_core, flash_engine, releases
from src.core.flash_engine import FirmwareProfile, FlashEngine, FlashOutcome
from tests.github_stand_in import serve

PORT = "PORT-OF-A-TEST"
VERIFIED = ["Wrote 1052672 bytes (642318 compressed) at 0x00000000 in 9.6 seconds (877.2 kbit/s).",
            "Verifying written data...", "Hash of data verified."]
BUILDS = [
    {"name": "fw_old_hardware.bin", "label": "ESP32 with an ILI9341", "chip": "esp32", "url": "u1"},
    {"name": "fw_cyd_2432S028.bin", "label": "Cheap Yellow Display", "chip": "esp32", "url": "u2"},
    {"name": "fw_cyd_2432S028_2usb.bin", "label": "CYD with two USB", "chip": "esp32", "url": "u3"},
    {"name": "fw_multiboardS3.bin", "label": "ESP32-S3 boards", "chip": "esp32s3", "url": "u4"},
]


def merged(size_code: int, chip: str = "esp32", partitions_end: int = 0) -> bytes:
    """A merged image whose bootloader header asks for 4MB (code 2) or 16MB (code 4) of flash,
    with a partition table whose one partition ends at *partitions_end* when that is given."""
    header = bytes([0xE9, 0x02, 0x02, (size_code << 4) | 0x0F])
    image = (b"" if chip == "esp32s3" else b"\xFF" * 0x1000) + header + b"\x00" * 64
    if partitions_end:
        record = (b"\xaa\x50\x00\x10" + struct.pack("<II", 0x10000, partitions_end - 0x10000)
                  + b"app".ljust(16, b"\x00") + bytes(4))
        image = image.ljust(0x8000, b"\xFF") + record + b"\xeb\xeb" + b"\xFF" * 30
    return image


class Core:
    """The firmware's side of a flash: a release with builds, and the write."""

    image_model = flash_core.IMAGE_MERGED

    def __init__(self, builds=BUILDS, says=VERIFIED, code=0):
        self.builds, self.says, self.code = list(builds), list(says), code
        self.fetched, self.written, self.options = 0, [], []

    def latest_release(self):
        self.fetched += 1
        return ("v1", self.builds)

    def variants_for_chip(self, assets, chip):
        return [build for build in assets if build["chip"] == chip]

    def default_variant(self, assets, chip):
        raise AssertionError("the esptool path asked the firmware for a default build")

    def support_files(self, chip, cache, on_line):
        return None

    def has_boot_chain(self, chip):
        return True

    def app_offset(self, chip):
        return "0x0"

    def flash_assets(self, port, chip, app_path, on_line, **options):
        self.written.append((port, chip, Path(app_path).name))
        self.options.append(options)
        for line in self.says:
            on_line(line)
        return self.code

    flash_local = flash_assets


class Rig:
    """One engine with everything around it stood in for, and a count of what happened."""

    def __init__(self, monkeypatch, tmp_path, core, board, image):
        self.core, self.board, self.read, self.downloaded = core, board, [], []
        self.lines, self.progress = [], []
        self.engine = FlashEngine()

        def read_board(port, on_line):
            self.read.append(port)
            return flash_core.Board(*board)

        def download(variant, cache, on_line):
            self.downloaded.append(variant["name"])
            path = tmp_path / variant["name"]
            path.write_bytes(image)
            return str(path)

        monkeypatch.setattr(flash_core, "read_board", read_board)
        def not_asked(*_args):
            pytest.fail("the flash asked for something it was not to ask for")

        monkeypatch.setattr(flash_core, "detect_chip", not_asked)
        monkeypatch.setattr(flash_core, "get_profile", lambda core_id: core)
        monkeypatch.setattr(flash_core, "download_variant_image", download)
        monkeypatch.setattr(flash_core, "cache_dir", lambda: str(tmp_path))
        monkeypatch.setattr(flash_core, "erase", not_asked)

    def flash(self, **profile) -> FlashOutcome:
        fields = {"chip": "auto", "core_id": "marauder", **profile}

        def progress(percent, message):
            self.progress.append((percent, message))
            self.lines.append(message)

        return self.engine.flash_outcome(PORT, FirmwareProfile(**fields), progress)

    def nothing_happened(self) -> bool:
        return self.downloaded == [] and self.core.written == []


@pytest.fixture
def rig(monkeypatch, tmp_path):
    def make(board=("esp32", 4), core=None, image=merged(2)):
        return Rig(monkeypatch, tmp_path, core or Core(), board, image)

    return make


# -- no chip, no flash --------------------------------------------------------------------------

def test_a_board_that_does_not_answer_is_not_flashed(rig):
    r = rig(board=(None, None))

    outcome = r.flash()

    assert outcome == FlashOutcome(False, message=flash_engine.NO_CHIP, wrote=False)
    assert r.read == [PORT] and r.core.fetched == 0 and r.nothing_happened(), (
        "nothing is fetched for a chip nobody has seen")
    assert r.progress[-1] == (0, flash_engine.NO_CHIP)
    assert not any("using esp32" in line for line in r.lines), "the board was taken for an ESP32"


NOT_THERE = "could not open port 'PORT-OF-A-TEST': FileNotFoundError(2, 'x', None, 2)"


@pytest.mark.parametrize("why, said, words", [
    (flash_core.NO_PORT, NOT_THERE,
     "Nothing was written. The port PORT-OF-A-TEST could not be opened, so the board was not "
     "asked. Another program may have it open, or the board is no longer plugged in. The "
     "system said: " + NOT_THERE),
    (flash_core.NO_PORT, "",
     "Nothing was written. The port PORT-OF-A-TEST could not be opened, so the board was not "
     "asked. Another program may have it open, or the board is no longer plugged in."),
    (flash_core.NO_TOOL, "python.exe: No module named esptool",
     "Nothing was written. esptool could not be started, so the board was not asked. It said: "
     "python.exe: No module named esptool"),
    (flash_core.NO_TOOL, "",
     "Nothing was written. esptool could not be started, so the board was not asked."),
    (flash_core.UNKNOWN_CHIP, "Unexpected chip ID value 99. Failed to autodetect chip type.",
     "Nothing was written. The board answered, and its chip is not one this esptool knows. "
     "esptool said: Unexpected chip ID value 99. Failed to autodetect chip type."),
    (flash_core.UNKNOWN_CHIP, "",
     "Nothing was written. The board answered, and its chip is not one this esptool knows."),
    (flash_core.NOT_READ, "Something nobody has seen yet",
     "Nothing was written. esptool could not read the board. It said: Something nobody has "
     "seen yet"),
    (flash_core.NOT_READ, "", "Nothing was written. esptool could not read the board."),
    (flash_core.NO_ANSWER, "No serial data received.", flash_engine.NO_CHIP),
    ("", "", flash_engine.NO_CHIP),
])
def test_a_board_that_could_not_be_read_is_not_flashed_and_the_reason_is_said(
        rig, why, said, words):
    r = rig(board=(None, None, why, said))

    outcome = r.flash()

    assert outcome == FlashOutcome(False, message=words, wrote=False, not_read=why)
    assert r.read == [PORT] and r.core.fetched == 0 and r.nothing_happened()
    assert r.progress[-1] == (0, words)
    assert ("BOOT" in words) is (why in (flash_core.NO_ANSWER, "")), (
        "holding BOOT helps a board that did not answer, and nothing else")


def test_a_flash_that_read_its_board_has_no_reason_for_not_reading_it(rig):
    assert rig().flash(variant="fw_old_hardware.bin").not_read == ""
    assert rig().flash().not_read == "", "a question about the build is no such reason"


def test_the_words_for_a_board_that_does_not_answer():
    assert flash_engine.NO_CHIP == (
        "Nothing was written. The board did not answer, so its chip is not known. Hold BOOT "
        "while you press Flash, and check the cable and the port.")


def test_the_board_is_asked_also_when_the_profile_names_a_chip(rig):
    """A profile cannot know what is plugged in. Twenty of the esptool profiles name one chip,
    and for those a board that did not answer used to have its build downloaded all the same."""
    r = rig(board=(None, None))

    outcome = r.flash(chip="esp32s3")

    assert outcome == FlashOutcome(False, message=flash_engine.NO_CHIP, wrote=False)
    assert r.read == [PORT] and r.core.fetched == 0 and r.nothing_happened()


def test_what_the_board_says_goes_before_the_chip_the_profile_names(rig):
    """Meshtastic's profile lists S3 boards only, and its release has builds for a classic
    ESP32 too. With a T-Beam on the port those are the builds to choose from."""
    r = rig(board=("esp32", 4))

    asks = r.flash(chip="esp32s3")
    written = r.flash(chip="esp32s3", variant="fw_cyd_2432S028.bin")

    assert asks.chip == "esp32" and len(asks.choose_from) == 3
    assert written.ok and r.core.written == [(PORT, "esp32", "fw_cyd_2432S028.bin")]
    assert "[chip] the profile names esp32s3, and the board says it is esp32" in r.lines


def test_a_profile_and_a_board_that_agree_are_not_remarked_on(rig):
    r = rig(board=("esp32s3", 8))

    assert r.flash(chip="esp32s3").ok and r.flash(chip="auto").ok and r.flash(chip="").ok
    assert not any("the profile names" in line for line in r.lines)


def test_the_chip_and_the_flash_size_the_board_gave_are_in_the_log(rig):
    r = rig(board=("esp32s3", 8))
    r.flash()
    assert "[chip] using esp32s3, with 8MB of flash" in r.lines

    r = rig(board=("esp32s3", None))
    r.flash()
    assert "[chip] using esp32s3" in r.lines


# -- a build that was chosen ----------------------------------------------------------------------

def test_a_chosen_build_that_is_not_for_the_boards_chip_is_refused(rig):
    r = rig(board=("esp32s3", 8))

    outcome = r.flash(variant="fw_cyd_2432S028.bin")

    assert outcome.ok is False and outcome.wrote is False and outcome.chip == "esp32s3"
    assert outcome.message == (
        "Nothing was written. fw_cyd_2432S028.bin is not a build for an ESP32-S3, which is "
        "what this board is. Choose a build for it and press Flash again.")
    assert outcome.choose_from == ({"name": "fw_multiboardS3.bin", "label": "ESP32-S3 boards"},)
    assert r.nothing_happened() and r.progress[-1] == (0, outcome.message)
    assert not any("using default" in line for line in r.lines)


@pytest.mark.parametrize("board, asked, said", [
    (("esp32s3", 8), "fw_cyd_2432S028.bin",
     "[variant] fw_cyd_2432S028.bin is not for esp32s3, which has 1 build"),
    (("esp32", 4), "fw_multiboardS3.bin",
     "[variant] fw_multiboardS3.bin is not for esp32, which has 3 builds"),
], ids=["one build", "several builds"])
def test_the_log_says_how_many_builds_there_are_for_the_chip(rig, board, asked, said):
    r = rig(board=board)

    r.flash(variant=asked)

    assert said in r.lines


@pytest.mark.parametrize("asked, written", [
    ("fw_cyd_2432S028.bin", "fw_cyd_2432S028.bin"),
    ("FW_CYD_2432S028.BIN", "fw_cyd_2432S028.bin"),
    ("cyd_2432S028_2usb", "fw_cyd_2432S028_2usb.bin"),
    ("old_hardware", "fw_old_hardware.bin"),
], ids=["its name", "its name in capitals", "the longer fragment", "a fragment of one"])
def test_a_chosen_build_for_the_boards_chip_is_the_one_written(rig, asked, written):
    r = rig()

    outcome = r.flash(variant=asked)

    assert outcome.ok and outcome.wrote and outcome.choose_from == ()
    assert r.downloaded == [written] and r.core.written == [(PORT, "esp32", written)]


def test_a_fragment_of_two_builds_for_the_boards_chip_is_refused_with_both(rig):
    r = rig()

    outcome = r.flash(variant="cyd_2432S028")

    assert outcome == FlashOutcome(
        False, message="Nothing was written. cyd_2432S028 fits more than one build of this "
                       "firmware. Choose one.",
        wrote=False, chip="esp32", choose_from=(
            {"name": "fw_cyd_2432S028.bin", "label": "Cheap Yellow Display"},
            {"name": "fw_cyd_2432S028_2usb.bin", "label": "CYD with two USB"}))
    assert r.nothing_happened() and r.progress[-1] == (0, outcome.message)


def test_esptool_does_not_ask_whether_a_profile_can_find_a_file(rig, monkeypatch):
    """esptool reads the board before anything else, and its resolver says its own words of a
    firmware that is not published as a fixed version yet."""
    from src.core import profile_loader

    monkeypatch.setattr(profile_loader, "why_no_file", lambda _profile: pytest.fail("asked"))
    r = rig()

    assert r.flash(variant="fw_old_hardware.bin").ok


def test_a_build_is_not_named_by_its_label(rig):
    r = rig()

    outcome = r.flash(variant="Cheap Yellow Display")

    assert outcome.wrote is False and outcome.message.startswith(
        "Nothing was written. Cheap Yellow Display is not in the latest release of this "
        "firmware.")
    assert r.nothing_happened()


def test_a_chosen_build_for_a_chip_the_firmware_has_nothing_for_says_so(rig):
    r = rig(board=("esp32c5", 4))

    outcome = r.flash(variant="fw_cyd_2432S028.bin")

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32c5", message=(
        "Nothing was written. This firmware has no build for an ESP32-C5, which is what this "
        "board is."))
    assert "[error] no firmware asset for chip esp32c5 in the marauder release" in r.lines
    assert r.nothing_happened() and r.progress[-1] == (0, outcome.message)


# -- no build chosen ----------------------------------------------------------------------------

def test_with_several_builds_and_none_chosen_the_app_asks(rig):
    r = rig()

    outcome = r.flash()

    assert outcome.ok is False and outcome.wrote is False and outcome.chip == "esp32"
    assert outcome.message == (
        "Nothing was written yet. This firmware has 3 builds for an ESP32. Choose the one for "
        "your board and press Flash again.")
    assert outcome.choose_from == (
        {"name": "fw_old_hardware.bin", "label": "ESP32 with an ILI9341"},
        {"name": "fw_cyd_2432S028.bin", "label": "Cheap Yellow Display"},
        {"name": "fw_cyd_2432S028_2usb.bin", "label": "CYD with two USB"})
    assert r.nothing_happened() and r.progress[-1] == (0, outcome.message)


def test_two_builds_are_enough_for_the_app_to_ask(rig):
    r = rig(core=Core(BUILDS[:2] + BUILDS[3:]))

    outcome = r.flash()

    assert outcome.ok is False and r.nothing_happened()
    assert "This firmware has 2 builds for an ESP32." in outcome.message
    assert [build["name"] for build in outcome.choose_from] == [
        "fw_old_hardware.bin", "fw_cyd_2432S028.bin"]


def test_a_build_with_no_label_is_offered_under_its_name_alone(rig):
    builds = [{"name": "plain_a.bin", "chip": "esp32", "url": "a"},
              {"name": "plain_b.bin", "label": "Board B", "chip": "esp32", "url": "b"}]

    outcome = rig(core=Core(builds)).flash()

    assert outcome.choose_from == ({"name": "plain_a.bin", "label": ""},
                                   {"name": "plain_b.bin", "label": "Board B"})


def test_the_only_build_for_the_chip_is_written_without_a_question(rig):
    r = rig(board=("esp32s3", 8), image=merged(2, "esp32s3"))

    outcome = r.flash()

    assert outcome == FlashOutcome(True, wrote=True, verified=True, chip="esp32s3")
    assert r.core.written == [(PORT, "esp32s3", "fw_multiboardS3.bin")]
    assert any("the only build for esp32s3" in line for line in r.lines)
    assert r.progress[-1] == (100, "Flash complete")


def test_a_firmware_with_no_build_for_the_chip_says_so(rig):
    r = rig(board=("esp32c5", 4))

    outcome = r.flash()

    assert outcome.ok is False and outcome.wrote is False and outcome.chip == "esp32c5"
    assert outcome.message.startswith("Nothing was written. This firmware has no build for an ")
    assert "[error] no firmware asset for chip esp32c5 in the marauder release" in r.lines


def test_a_firmware_that_publishes_no_builds_at_all_says_that_in_its_own_words(rig):
    """Nine firmwares are source only. That is not a board the firmware has no build for."""
    r = rig(core=Core([]))

    outcome = r.flash(raw={"resolver_params": {"on_error": "source_only_empty"}})

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32")
    assert any("publishes no prebuilt firmware binaries" in line for line in r.lines)


def test_a_name_the_release_does_not_have_is_said_to_be_missing_from_it(rig):
    """A picker is filled once, and the release is fetched again at the flash. A build of the
    release before is not "a build for another chip"."""
    r = rig()

    outcome = r.flash(variant="fw_v1_12_3_cyd_2432S028.bin")

    assert outcome.wrote is False and r.nothing_happened()
    assert outcome.message == (
        "Nothing was written. fw_v1_12_3_cyd_2432S028.bin is not in the latest release of this "
        "firmware. Choose one of its builds for an ESP32 and press Flash again.")
    assert len(outcome.choose_from) == 3
    assert "[variant] fw_v1_12_3_cyd_2432S028.bin is not in this release; esp32 has 3 builds" in (
        r.lines)


def test_a_firmware_that_cannot_list_another_chips_builds_is_not_asked_twice(rig):
    """Whether a name is another chip's build is asked of the firmware chip by chip. One that
    raises for a chip it does not know has no build for it."""

    class KnowsTwoChips(Core):
        def variants_for_chip(self, assets, chip):
            if chip not in ("esp32", "esp32s3"):
                raise KeyError(chip)
            return super().variants_for_chip(assets, chip)

    r = rig(board=("esp32s3", 8), core=KnowsTwoChips())

    outcome = r.flash(variant="fw_cyd_2432S028.bin")

    assert "is not a build for an ESP32-S3, which is what this board is" in outcome.message


def test_a_build_without_a_name_is_not_offered(rig):
    builds = BUILDS[:2] + [{"label": "no name", "chip": "esp32", "url": "u"}]
    outcome = rig(core=Core(builds)).flash()

    assert [build["name"] for build in outcome.choose_from] == [
        "fw_old_hardware.bin", "fw_cyd_2432S028.bin"]
    assert "3 builds" in outcome.message


# -- an image too large for the board -----------------------------------------------------------

def test_an_image_too_large_for_the_board_is_refused_before_it_is_written(rig):
    r = rig(board=("esp32", 4), image=merged(4))

    outcome = r.flash(variant="fw_old_hardware.bin")

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32", message=(
        "Nothing was written. This build needs 16MB of flash and the board has 4MB, so it "
        "would not boot. Choose a build made for a 4MB board."))
    assert r.downloaded == ["fw_old_hardware.bin"] and r.core.written == []
    assert r.progress[-1] == (0, outcome.message)


@pytest.mark.parametrize("code, has_mb", [(2, 4), (2, 16), (4, 16)],
                         ids=["4MB on 4MB", "4MB on 16MB", "16MB on 16MB"])
def test_an_image_the_board_has_room_for_is_written(rig, code, has_mb):
    r = rig(board=("esp32", has_mb), image=merged(code))

    assert r.flash(variant="fw_old_hardware.bin").ok
    assert len(r.core.written) == 1


def test_where_the_board_gave_no_size_the_verdict_still_comes_after_the_write(rig):
    core = Core(says=["Detected flash size: 4MB", *VERIFIED])
    r = rig(board=("esp32", None), core=core, image=merged(4))

    outcome = r.flash(variant="fw_old_hardware.bin")

    assert outcome.ok is False and outcome.wrote is True and outcome.verified is False
    assert outcome.message.startswith("Flash failed: the firmware was written, but it needs 16MB")
    assert len(core.written) == 1


def test_where_the_profile_names_the_chip_the_image_is_held_against_the_board_too(rig):
    """It used to be written first there, and reported as failed afterwards."""
    r = rig(board=("esp32", 4), image=merged(4))

    outcome = r.flash(chip="esp32", variant="fw_old_hardware.bin")

    assert r.read == [PORT] and r.core.written == []
    assert outcome.wrote is False and "needs 16MB of flash" in outcome.message


def test_a_file_of_ones_own_is_held_against_the_board_too(rig, tmp_path):
    mine = tmp_path / "mine.bin"
    mine.write_bytes(merged(4))
    r = rig(board=("esp32", 4))

    outcome = r.flash(local_path=str(mine))

    assert outcome.ok is False and outcome.wrote is False and "needs 16MB" in outcome.message
    assert r.core.written == [] and r.core.fetched == 0


def test_a_header_that_esptool_sets_in_the_write_is_not_held_against_the_board(rig):
    """On an S3 the bootloader lies where the image is written, and esptool sets the size in its
    header to the board's. What the image declared never reaches the board."""
    r = rig(board=("esp32s3", 4), image=merged(4, "esp32s3"))

    outcome = r.flash()

    assert outcome.ok and r.core.written == [(PORT, "esp32s3", "fw_multiboardS3.bin")]


@pytest.mark.parametrize("board, image, needs", [
    (("esp32s3", 4), merged(2, "esp32s3", partitions_end=0x600000), 6),
    (("esp32s3", 4), merged(4, "esp32s3", partitions_end=0x800000), 8),
    (("esp32", 4), merged(2, partitions_end=0x800000), 8),
], ids=["an S3", "an S3 with a larger header too", "a classic ESP32 whose header fits"])
def test_partitions_that_reach_past_the_flash_are_refused_on_every_chip(rig, board, image, needs):
    """The bootloader refuses a table that reaches past the end of the flash, whatever the
    header says and whoever set it."""
    builds = [build for build in BUILDS if build["chip"] == board[0]][:1]
    r = rig(board=board, core=Core(builds), image=image)

    outcome = r.flash()

    assert outcome.ok is False and outcome.wrote is False and r.core.written == []
    assert outcome.message == (
        f"Nothing was written. This build needs {needs}MB of flash and the board has 4MB, so it "
        "would not boot. Choose a build made for a 4MB board.")


def test_partitions_that_end_where_the_flash_ends_are_written(rig):
    r = rig(board=("esp32s3", 8), image=merged(4, "esp32s3", partitions_end=0x800000))

    assert r.flash().ok and len(r.core.written) == 1


@pytest.mark.parametrize("said, ok", [
    ("Warning: Image file at 0x0 is protected with a hash checksum, so not changing the flash "
     "size setting.", False),
    ("Flash parameters set to 0x0220.", True),
], ids=["esptool left the header as it was", "esptool set the header"])
def test_a_header_that_esptool_said_it_kept_is_held_against_the_board_after_the_write(
        rig, said, ok):
    """esptool 4 does not change a header whose image carries a hash of itself, and says so. The
    board's size is not known before this write, so the verdict comes after it."""
    core = Core(says=["Detected flash size: 4MB", said, *VERIFIED])
    r = rig(board=("esp32s3", None), core=core, image=merged(4, "esp32s3"))

    outcome = r.flash()

    assert outcome.ok is ok and outcome.wrote is True and len(core.written) == 1
    if not ok:
        assert outcome.message.startswith(
            "Flash failed: the firmware was written, but it needs 16MB of flash")


def test_an_esp8266_build_is_not_refused_for_a_byte_read_at_the_wrong_place(rig):
    """A build for an ESP8266 has a second header 0x1000 in, with the ESP8266's codes: 4 is 4MB
    there, and it used to be read as 16MB."""
    core = Core([{"name": "deauther_4mb.bin", "label": "", "chip": "esp8266", "url": "u"}])
    r = rig(board=("esp8266", 4), core=core, image=merged(4))

    outcome = r.flash()

    assert outcome.ok and core.written == [(PORT, "esp8266", "deauther_4mb.bin")]


def no_network(*_args, **_kwargs):
    raise releases.NotAsked(releases.NO_NETWORK, said="no network")


REAL_DOWNLOAD = flash_core.download_variant_image
SOMEONES = "https://github.com/someone/firmware/releases/download/v0/"
API = "https://api.github.com/repos/someone/firmware/releases/latest"


def _remove_the_kept_answers() -> None:
    folder = Path(releases._STORE.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder)


@pytest.fixture
def no_kept_answer():
    _remove_the_kept_answers()
    yield
    _remove_the_kept_answers()


def github_cannot_be_asked(r, monkeypatch, tmp_path, step: str, image: bytes) -> None:
    """GitHub cannot be asked at *step*, for the release or for the download of the build, and
    a copy of fw_old_hardware.bin is kept with its record, as a flash on an earlier day left
    it. GitHub's list was kept then too."""
    r.core.builds = [{**build, "url": SOMEONES + build["name"]} for build in r.core.builds]
    kept = tmp_path / "fw_old_hardware.bin"
    kept.write_bytes(image)
    downloads._write_record(str(kept), downloads.Record(
        SOMEONES + kept.name, hashlib.sha256(image).hexdigest(), len(image), "20261120_140300",
        firmware="marauder", release="v0", build=kept.name))
    serve(monkeypatch, {API: b'{"tag_name": "v0"}'})
    flash_core._github_latest(API)
    offline = urllib.error.URLError("no network")
    serve(monkeypatch, {API: offline, SOMEONES + kept.name: offline})
    monkeypatch.setattr(flash_core, "download_variant_image", REAL_DOWNLOAD)
    if step == "the release":
        monkeypatch.setattr(r.core, "latest_release",
                            lambda: (flash_core._github_latest(API)[0], r.core.builds))


@pytest.mark.parametrize("step", ["the release", "the download"])
def test_a_copy_kept_for_offline_use_is_held_against_the_board_before_it_is_written(
        rig, monkeypatch, tmp_path, no_kept_answer, step):
    r = rig(board=("esp32", 4))
    github_cannot_be_asked(r, monkeypatch, tmp_path, step, merged(4))

    outcome = r.flash(variant="fw_old_hardware.bin")

    assert outcome.ok is False and outcome.wrote is False and "needs 16MB" in outcome.message
    assert r.core.written == []


# -- a file with nothing in it -------------------------------------------------------------------

def test_a_build_that_came_down_empty_is_not_handed_to_esptool(rig):
    """esptool skips a file of no bytes with a warning and ends well, and that read "Flash
    complete" with nothing written."""
    r = rig(image=b"")

    outcome = r.flash(variant="fw_old_hardware.bin")

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32", message=(
        "Nothing was written. fw_old_hardware.bin is empty or cannot be read, so there is "
        "nothing in it to write."))
    assert r.downloaded == ["fw_old_hardware.bin"] and r.core.written == []
    assert "[error] fw_old_hardware.bin is empty or cannot be read" in r.lines


def test_a_full_flash_with_an_empty_boot_file_is_not_started(rig, tmp_path):
    """With an empty app or boot file esptool wrote the others, verified them, and the board
    read "verified" with a part of its firmware missing."""
    partitions = tmp_path / "partitions.bin"
    partitions.write_bytes(b"")
    bootloader = tmp_path / "bootloader.bin"
    bootloader.write_bytes(b"\xE9" + bytes(31))

    class WithBootFiles(Core):
        def support_files(self, chip, cache, on_line):
            return {"0x1000": str(bootloader), "0x8000": str(partitions)}

    r = rig(core=WithBootFiles())

    outcome = r.flash(variant="fw_old_hardware.bin", flash_mode="full")

    assert outcome.wrote is False and r.core.written == []
    assert outcome.message.startswith("Nothing was written. partitions.bin is empty or cannot")


def test_a_file_of_ones_own_that_is_not_there_is_said_to_be_unreadable(rig, tmp_path):
    r = rig()

    outcome = r.flash(local_path=str(tmp_path / "gone.bin"))

    assert outcome.wrote is False and r.core.written == []
    assert outcome.message.startswith("Nothing was written. gone.bin is empty or cannot be read")


def test_boot_files_with_something_in_them_are_written_with_the_build(rig, tmp_path):
    boot = tmp_path / "bootloader.bin"
    boot.write_bytes(b"\xE9" + bytes(31))

    class WithBootFiles(Core):
        def support_files(self, chip, cache, on_line):
            return {"0x1000": str(boot)}

    r = rig(core=WithBootFiles())

    assert r.flash(variant="fw_old_hardware.bin", flash_mode="full").ok
    assert r.core.options[0]["support"] == {"0x1000": str(boot)}


# -- what esptool said of what it wrote ---------------------------------------------------------

@pytest.mark.parametrize("says, verified", [
    (VERIFIED, True),
    (VERIFIED[:2], False),
    ([], False),
    (VERIFIED + ["Wrote 3072 bytes at 0x00008000 in 0.1 seconds (245.0 kbit/s)."], False),
], ids=["said so", "did not say so", "said nothing", "one region of two"])
def test_a_flash_is_verified_when_esptool_said_so_of_every_region(rig, says, verified):
    outcome = rig(core=Core(says=says)).flash(variant="fw_old_hardware.bin")

    assert outcome == FlashOutcome(True, wrote=True, verified=verified, chip="esp32")


def test_a_write_that_failed_is_not_verified_whatever_was_said(rig):
    r = rig(core=Core(says=VERIFIED, code=2))

    outcome = r.flash(variant="fw_old_hardware.bin")

    assert outcome == FlashOutcome(False, wrote=True, chip="esp32")
    assert r.progress[-1] == (0, "Flash failed")


# -- the yes or no, and the other backends ------------------------------------------------------

def test_flash_still_answers_yes_or_no(rig):
    assert rig().engine.flash(PORT, FirmwareProfile(chip="auto", core_id="marauder")) is False
    r = rig()
    profile = FirmwareProfile(chip="auto", core_id="marauder", variant="fw_old_hardware.bin")
    assert r.engine.flash(PORT, profile) is True


def test_a_backend_that_answers_yes_or_no_does_not_say_whether_it_wrote(rig, monkeypatch):
    """RayHunter's install answers yes or no. A no can come after the tool wrote for a minute,
    so it is not taken for "nothing was written"."""
    r = rig()
    monkeypatch.setitem(r.engine._backends, "dfu", lambda port, profile, progress: True)
    monkeypatch.setitem(r.engine._backends, "uf2", lambda port, profile, progress: False)

    yes = r.engine.flash_outcome(PORT, FirmwareProfile(backend="dfu"))
    no = r.engine.flash_outcome(PORT, FirmwareProfile(backend="uf2"))

    assert yes == FlashOutcome(True, wrote=None) and no == FlashOutcome(False, wrote=None)


def test_a_backend_nobody_knows_wrote_nothing(rig):
    r = rig()

    outcome = r.engine.flash_outcome(PORT, FirmwareProfile(backend="none"))

    assert outcome == FlashOutcome(False, wrote=False)


def test_an_error_in_a_backend_is_a_flash_that_failed(rig, monkeypatch):
    r = rig()

    def broken(port, profile, progress):
        raise RuntimeError("the tool fell over")

    monkeypatch.setitem(r.engine._backends, "esptool", broken)
    said = []

    outcome = r.engine.flash_outcome(PORT, FirmwareProfile(), lambda pct, msg: said.append(msg))

    assert outcome == FlashOutcome(False, wrote=None), "it may have raised after it wrote"
    assert said == ["Error: the tool fell over"]
    assert r.engine.status is flash_engine.FlashStatus.ERROR


def test_a_port_that_is_busy_is_a_flash_that_did_not_happen(rig):
    r = rig()
    with r.engine._port_guard(PORT):
        outcome = r.flash(variant="fw_old_hardware.bin")

    assert outcome == FlashOutcome(False, wrote=False, busy=True) and r.nothing_happened()
    assert "is busy with another flash/backup/erase" in r.lines[-1]


def test_a_build_of_another_chip_is_known_for_one_by_a_part_of_its_name_too(rig):
    """A build can be named by a part of its name, and is found that way among the builds for
    the board's chip. One that the release has for another chip is found the same way, so
    that it is not said to be missing from the release."""
    r = rig()

    outcome = r.flash(variant="multiboardS3")

    assert outcome.message == (
        "Nothing was written. multiboardS3 is not a build for an ESP32, which is what this "
        "board is. Choose a build for it and press Flash again.")
    assert outcome.wrote is False and r.nothing_happened()
    assert "[variant] multiboardS3 is not for esp32, which has 3 builds" in r.lines
    assert not any("matched" in line for line in r.lines), (
        "the look at the other chips' builds does not write into the log")


def test_a_firmware_that_knows_nothing_of_another_chip_has_no_build_for_it(rig):
    class OneChip(Core):
        def variants_for_chip(self, assets, chip):
            if chip != "esp32":
                raise KeyError(chip)
            return super().variants_for_chip(assets, chip)

    r = rig(core=OneChip())

    outcome = r.flash(variant="fw_gone.bin")

    assert outcome.message == (
        "Nothing was written. fw_gone.bin is not in the latest release of this firmware. "
        "Choose one of its builds for an ESP32 and press Flash again.")
    assert outcome.wrote is False and r.nothing_happened()


def test_no_other_refusal_says_the_port_is_busy(rig):
    assert rig(board=(None, None)).flash().busy is False
    assert rig().flash().busy is False
    assert rig().flash(variant="fw_old_hardware.bin").busy is False


# -- the builds a page can offer ----------------------------------------------------------------

def test_the_builds_of_a_firmware_come_with_no_reason_when_the_release_was_read(rig):
    r = rig()
    profile = FirmwareProfile(chip="esp32", core_id="marauder")

    listed = r.engine.builds_of(profile)
    builds, problem = listed.builds, listed.problem

    assert [build["name"] for build in builds] == [
        "fw_old_hardware.bin", "fw_cyd_2432S028.bin", "fw_cyd_2432S028_2usb.bin"]
    assert problem == "" and r.engine.list_variants(profile) == builds


def test_the_builds_for_one_chip_can_be_asked_for_by_both_names(rig):
    """A chip that is named in the question goes before the one the profile names."""
    r = rig()
    profile = FirmwareProfile(chip="esp32", core_id="marauder")

    for builds in (r.engine.list_variants(profile, "esp32s3"),
                   r.engine.builds_of(profile, "esp32s3")[0]):
        assert [build["name"] for build in builds] == ["fw_multiboardS3.bin"]


def test_a_list_that_could_not_be_fetched_says_so(rig, monkeypatch):
    r = rig()
    monkeypatch.setattr(r.core, "latest_release", no_network)
    profile = FirmwareProfile(chip="esp32", core_id="marauder")

    listed = r.engine.builds_of(profile)
    assert (listed.builds, listed.problem, listed.fetched) == (
        [], "GitHub could not be reached. The system said: no network. Check the "
            "connection and flash again.", False)
    assert r.engine.list_variants(profile) == []


def test_a_firmware_that_has_no_release_has_no_builds_and_no_reason(rig):
    r = rig()

    assert r.engine.builds_of(FirmwareProfile(core_id="no-such-core")) == (
        flash_engine.BuildList([]))


def test_the_backends_other_than_esptool_do_not_fall_back_to_a_default_either(rig):
    """A name that fits nothing is refused there too, and several builds are asked about, also
    where the firmware has a default. ``Core`` fails a test that asks it for one."""
    engine, lines = FlashEngine(), []

    for variant, said in (("no-such-build", "no-such-build is not a build"), ("", "3 builds")):
        picked = engine._build_named_for(
            Core(), BUILDS, FirmwareProfile(chip="esp32", variant=variant), lines.append, None)

        assert isinstance(picked, FlashOutcome) and picked.wrote is False
        assert said in picked.message
        assert [build["name"] for build in picked.choose_from] == [
            "fw_old_hardware.bin", "fw_cyd_2432S028.bin", "fw_cyd_2432S028_2usb.bin"]


# -- the erase a profile asks for ---------------------------------------------------------------
# The rig fails a test in which the engine starts an erase of its own (``flash_core.erase``).

def test_the_erase_a_profile_asks_for_is_part_of_the_write(rig):
    r = rig()

    outcome = r.flash(erase_first=True, variant="fw_old_hardware.bin")

    assert outcome.ok and len(r.core.written) == 1
    assert r.core.options[0]["extra_args"] == ["--erase-all"]
    assert "[erase] the whole flash is erased before the write, in the same esptool call" in r.lines


def test_no_erase_is_made_that_the_profile_did_not_ask_for(rig):
    r = rig()

    assert r.flash(variant="fw_old_hardware.bin").ok
    assert r.core.options[0]["extra_args"] is None
    assert not any(line.startswith("[erase]") for line in r.lines)


def test_the_options_of_a_profile_stay_with_the_erase(rig):
    r = rig()

    r.flash(erase_first=True, variant="fw_old_hardware.bin", extra_args=["--flash_mode", "dio"])
    r.flash(variant="fw_old_hardware.bin", extra_args=["--flash_mode", "dio"])

    assert r.core.options[0]["extra_args"] == ["--flash_mode", "dio", "--erase-all"]
    assert r.core.options[1]["extra_args"] == ["--flash_mode", "dio"]


@pytest.mark.parametrize("given", ["--erase-all", "-e"])
def test_an_erase_the_profile_already_asks_esptool_for_is_not_asked_for_twice(rig, given):
    r = rig()

    r.flash(erase_first=True, variant="fw_old_hardware.bin", extra_args=[given])

    assert r.core.options[0]["extra_args"] == [given]


@pytest.mark.parametrize("board, image, asked", [
    (("esp32", 4), merged(2), {}),
    (("esp32s3", 8), merged(2), {"variant": "fw_cyd_2432S028.bin"}),
    (("esp32", 4), merged(4), {"variant": "fw_old_hardware.bin"}),
    (("esp32", 4), merged(2, partitions_end=0x800000), {"variant": "fw_old_hardware.bin"}),
    ((None, None), merged(2), {"variant": "fw_old_hardware.bin"}),
], ids=["it has to ask", "a build for another chip", "a header too large", "partitions too large",
        "a board that does not answer"])
def test_a_flash_that_is_refused_has_erased_nothing(rig, board, image, asked):
    """The erase is in the write, and a flash that is refused never gets to a write."""
    r = rig(board=board, image=image)

    outcome = r.flash(erase_first=True, **asked)

    assert outcome.ok is False and outcome.wrote is False
    assert r.core.written == [] and r.core.options == []


def test_a_download_that_fails_has_erased_nothing(rig, monkeypatch):
    r = rig()
    monkeypatch.setattr(flash_core, "download_variant_image", no_network)

    outcome = r.flash(erase_first=True, variant="fw_old_hardware.bin")

    assert outcome.ok is False and outcome.wrote is False and r.core.written == []


def test_a_file_of_ones_own_is_erased_for_in_its_write(rig, tmp_path):
    mine = tmp_path / "mine.bin"
    mine.write_bytes(merged(2))
    r = rig()

    outcome = r.flash(erase_first=True, local_path=str(mine))

    assert outcome.ok and r.core.written == [(PORT, "esp32", "mine.bin")]
    assert r.core.options[0]["extra_args"] == ["--erase-all"]


def test_a_copy_kept_for_offline_use_is_erased_for_in_its_write(rig, monkeypatch, tmp_path,
                                                                no_kept_answer):
    r = rig()
    github_cannot_be_asked(r, monkeypatch, tmp_path, "the release", merged(2))

    outcome = r.flash(erase_first=True, variant="fw_old_hardware.bin")

    assert outcome.ok and r.core.written == [(PORT, "esp32", "fw_old_hardware.bin")]
    assert outcome.message.startswith("Flashed the copy of fw_old_hardware.bin from release v0")
    assert r.core.options[0]["extra_args"] == ["--erase-all"]


def test_a_write_that_fails_with_the_erase_in_it_is_a_flash_that_failed(rig):
    r = rig(core=Core(says=["A fatal error occurred: Failed to enter flash download mode"], code=2))

    outcome = r.flash(erase_first=True, variant="fw_old_hardware.bin")

    assert outcome == FlashOutcome(False, wrote=True, chip="esp32")
    assert r.progress[-1] == (0, "Flash failed")


# -- the mode a firmware of parts was written in -------------------------------------------------

def test_a_firmware_of_parts_says_it_was_written_in_full(rig, tmp_path):
    boot = tmp_path / "bootloader.bin"
    boot.write_bytes(b"\xE9" + bytes(31))

    class InParts(Core):
        image_model = flash_core.IMAGE_MULTI

        def support_files(self, chip, cache, on_line):
            return {"0x1000": str(boot)}

    outcome = rig(core=InParts()).flash(variant="fw_old_hardware.bin")

    assert outcome == FlashOutcome(True, wrote=True, verified=True, chip="esp32", mode="full")
    assert outcome.try_mode == ""


def test_a_firmware_that_comes_as_one_whole_image_names_no_mode(rig):
    outcome = rig().flash(variant="fw_old_hardware.bin", flash_mode="full")

    assert outcome == FlashOutcome(True, wrote=True, verified=True, chip="esp32")
    assert (outcome.mode, outcome.try_mode) == ("", "")
