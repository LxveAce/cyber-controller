"""The one way from a build to a file, for the backends that are not esptool.

The release, the download and the start of a tool are stood in for. Every file is built by the
test from its layout (``tests/tool_file_vectors.py``). No board, no drive, no network.
"""
from __future__ import annotations

import os

import pytest

from src.core import flash_core, flash_engine, qflipper_tool
from src.core.flash_engine import FirmwareProfile, FlashEngine, FlashOutcome
from tests.tool_file_vectors import (
    INTEL_HEX,
    dfuse_file,
    flipper_package,
    nrf_package,
    uf2_file,
    zip_file,
)

PORT = "NO-SUCH-PORT-FOR-A-TEST"
#: The zip that holds the UF2 builds of a firmware's nRF52840 boards, and one board's member.
ARCHIVE, MEMBER = "firmware-nrf52840-2.5.0.zip", "firmware-rak4631-2.5.0.uf2"


class Release:
    """The latest release of a firmware, as a resolver gives it."""

    def __init__(self):
        self.builds: list[dict] = []
        self.asked = 0

    def latest_release(self):
        self.asked += 1
        return "v1", list(self.builds)

    def variants_for_chip(self, assets, chip):
        return [build for build in assets if build.get("chip") == chip]


class Rig:
    """A firmware with a release, the files of its builds, and the tools that are there."""

    def __init__(self, monkeypatch, tmp_path):
        self.tmp, self.release = tmp_path, Release()
        self.files: dict[str, bytes] = {}
        self.downloaded: list[dict] = []
        self.started: list[list[str]] = []
        self.programs: dict[str, str] = {}
        self.said: list[str] = []
        monkeypatch.setattr(flash_core, "PROFILES", {"fw": object()})
        monkeypatch.setattr(flash_core, "get_profile", lambda core_id: self.release)
        monkeypatch.setattr(flash_core, "cache_dir", lambda: str(tmp_path))
        monkeypatch.setattr(flash_core, "download_variant_image", self.download)
        monkeypatch.setattr(flash_core, "_run_stream", self.run)
        monkeypatch.setattr(flash_engine.shutil, "which", self.programs.get)
        monkeypatch.setattr(qflipper_tool, "find_qflipper", lambda *_a: qflipper_tool.QFlipperTools(
            cli=self.programs.get("qFlipper-cli"), gui=None, source="PATH"))
        monkeypatch.delenv("CC_QFLIPPER_AUTOFETCH", raising=False)

    def build(self, name, data, chip="rp2040", **more) -> dict:
        build = {"name": name, "url": f"https://github.com/o/r/releases/download/v1/{name}",
                 "chip": chip, "label": name, **more}
        self.release.builds.append(build)
        self.files[name] = data
        return build

    def download(self, build, cache, on_line):
        self.downloaded.append(build)
        path = os.path.join(cache, build.get("zip_member") or build["name"])
        with open(path, "wb") as file:
            file.write(self.files[build["name"]])
        return path

    def run(self, argv, on_line):
        self.started.append(list(argv))
        return 0

    def flash(self, backend, chip="rp2040", **profile) -> FlashOutcome:
        profile = FirmwareProfile(**{"backend": backend, "core_id": "fw", "chip": chip, **profile})
        return FlashEngine().flash_outcome(PORT, profile, lambda _pct, msg: self.said.append(msg))

    def nothing_happened(self) -> bool:
        return not self.downloaded and not self.started


@pytest.fixture
def rig(monkeypatch, tmp_path):
    return Rig(monkeypatch, tmp_path)


def a_drive(rig, monkeypatch):
    drive = rig.tmp / "drive"
    drive.mkdir()
    (drive / "INFO_UF2.TXT").write_text("UF2 Bootloader v1.0\r\nModel: A board\r\n")
    monkeypatch.setattr(FlashEngine, "_uf2_candidate_volumes", lambda self: [str(drive)])
    return drive


def refused(message: str) -> FlashOutcome:
    return FlashOutcome(False, message=message, wrote=False)


# -- a member out of an archive -------------------------------------------------------------------

def test_a_build_that_names_a_member_of_an_archive_gets_the_member(rig, monkeypatch):
    drive = a_drive(rig, monkeypatch)
    build = rig.build("meshtastic-rak4631-2.5.0", uf2_file(), chip="nrf52840",
                      zip_name=ARCHIVE, zip_member=MEMBER)

    outcome = rig.flash("uf2", chip="nrf52840", variant="meshtastic-rak4631-2.5.0")

    assert rig.downloaded == [build], "the build goes to the download whole, with its member"
    assert (drive / MEMBER).read_bytes() == uf2_file()
    assert outcome.ok


def test_a_member_that_is_not_in_the_archive_is_a_refusal(rig, monkeypatch):
    drive = a_drive(rig, monkeypatch)
    rig.build("meshtastic-rak4631-2.5.0", uf2_file(), chip="nrf52840",
              zip_name=ARCHIVE, zip_member=MEMBER)
    said = (f"zip {ARCHIVE!r} has no member named {MEMBER!r} "
            "(has: firmware-t-echo-2.5.0.uf2)")

    def no_such_member(build, cache, on_line):
        raise ValueError(said)

    monkeypatch.setattr(flash_core, "download_variant_image", no_such_member)

    outcome = rig.flash("uf2", chip="nrf52840", variant="meshtastic-rak4631-2.5.0")

    assert outcome == refused(
        f"Nothing was written. meshtastic-rak4631-2.5.0 could not be downloaded: {said}")
    assert os.listdir(drive) == ["INFO_UF2.TXT"]


# -- the tool first -------------------------------------------------------------------------------

@pytest.mark.parametrize("backend, tool", [
    ("dfu", "dfu-util"), ("cc2538_bsl", "cc2538-bsl"), ("hackrf_spiflash", "the hackrf tools"),
    ("nrf_dfu", "adafruit-nrfutil"), ("qflipper", "the qFlipper app"),
])
def test_a_tool_that_is_not_there_is_looked_for_before_anything_is_downloaded(
        rig, backend, tool):
    rig.build("fw.bin", b"\x5a" * 64)

    outcome = rig.flash(backend)

    assert outcome == refused(f"Nothing was written. This firmware is flashed with {tool}, "
                              "which this computer does not have.")
    assert rig.release.asked == 0 and rig.nothing_happened()
    assert rig.said == [outcome.message]


def test_a_tool_the_profile_names_goes_first(rig):
    rig.programs.update({"my-nrfutil": "/opt/my-nrfutil", "adafruit-nrfutil": "/usr/bin/a"})
    rig.build("pkg.zip", nrf_package(rig.tmp / "made.zip").read_bytes())

    rig.flash("nrf_dfu", raw={"nrf_dfu_tool": "my-nrfutil"})

    assert rig.started[0][0] == "/opt/my-nrfutil"


def test_qflipper_is_fetched_first_where_that_is_allowed(rig, monkeypatch):
    monkeypatch.setenv("CC_QFLIPPER_AUTOFETCH", "1")
    fetched = []

    def fetch(on_line=None, **_options):
        fetched.append(True)
        raise RuntimeError("the list of qFlipper's builds could not be read")

    monkeypatch.setattr(qflipper_tool, "provision_qflipper", fetch)
    rig.build("fw.tgz", b"\x1f\x8b", chip="stm32wb55")

    outcome = rig.flash("qflipper", chip="stm32wb55")

    assert outcome == refused("Nothing was written. qFlipper could not be fetched: the list of "
                              "qFlipper's builds could not be read")
    assert fetched == [True] and rig.release.asked == 0 and rig.nothing_happened()


def test_qflipper_that_was_fetched_writes_the_package(rig, monkeypatch):
    monkeypatch.setenv("CC_QFLIPPER_AUTOFETCH", "yes")
    monkeypatch.setattr(qflipper_tool, "provision_qflipper", lambda on_line=None, **_o: "/q/cli")
    rig.build("fw.tgz", flipper_package(rig.tmp / "made.tgz").read_bytes(), chip="stm32wb55")

    rig.flash("qflipper", chip="stm32wb55")

    assert [argv[:4] for argv in rig.started] == [["/q/cli", "-d", "1", "firmware"]]
    assert os.path.basename(rig.started[0][4]) == "firmware.dfu"


# -- each refusal, with its words, before a tool is started ---------------------------------------

def test_a_firmware_with_no_release_and_no_file_is_refused(rig):
    rig.programs["dfu-util"] = "/usr/bin/dfu-util"

    outcome = rig.flash("dfu", core_id="no-such-firmware")

    assert outcome == refused("Nothing was written. The app has no release to download this "
                              "firmware from, and no file was given.")
    assert rig.nothing_happened()


def test_a_release_that_could_not_be_fetched_is_said(rig, monkeypatch):
    rig.programs["dfu-util"] = "/usr/bin/dfu-util"

    def offline():
        raise RuntimeError("HTTP Error 404: Not Found")

    monkeypatch.setattr(rig.release, "latest_release", offline)

    outcome = rig.flash("dfu")

    assert outcome == refused("Nothing was written. The latest release of this firmware could "
                              "not be fetched: HTTP Error 404: Not Found")
    assert rig.nothing_happened()


def test_a_release_with_no_build_for_the_chip_is_said(rig):
    rig.programs["dfu-util"] = "/usr/bin/dfu-util"
    rig.build("fw.dfu", dfuse_file(), chip="stm32f4")

    outcome = rig.flash("dfu", chip="rp2040")

    assert outcome == refused(
        "Nothing was written. The latest release of this firmware has no build for RP2040.")
    assert rig.nothing_happened()


def test_a_download_that_failed_is_said(rig, monkeypatch):
    rig.programs["cc2538-bsl"] = "/usr/bin/cc2538-bsl"
    rig.build("sniffle.hex", INTEL_HEX)

    def failed(build, cache, on_line):
        raise OSError("the connection was reset")

    monkeypatch.setattr(flash_core, "download_variant_image", failed)

    outcome = rig.flash("cc2538_bsl")

    assert outcome == refused(
        "Nothing was written. sniffle.hex could not be downloaded: the connection was reset")
    assert rig.started == []


def test_a_file_that_is_not_the_one_the_build_pins_is_refused(rig):
    rig.programs["cc2538-bsl"] = "/usr/bin/cc2538-bsl"
    rig.build("sniffle.hex", INTEL_HEX, sha256="0" * 64)

    outcome = rig.flash("cc2538_bsl")

    assert outcome == refused("Nothing was written. sniffle.hex does not match the SHA-256 this "
                              "firmware pins, so it is not the file that was meant.")
    assert rig.started == []


def test_a_file_that_is_the_one_the_build_pins_is_written(rig):
    import hashlib

    rig.programs["cc2538-bsl"] = "/usr/bin/cc2538-bsl"
    rig.build("sniffle.hex", INTEL_HEX, sha256=hashlib.sha256(INTEL_HEX).hexdigest())

    assert rig.flash("cc2538_bsl").ok and len(rig.started) == 1


def test_an_empty_download_is_refused(rig):
    rig.programs["dfu-util"] = "/usr/bin/dfu-util"
    rig.build("fw.dfu", b"")

    outcome = rig.flash("dfu")

    assert outcome == refused("Nothing was written. fw.dfu is empty or cannot be read, so there "
                              "is nothing in it to write.")
    assert rig.started == []


def test_a_file_the_profile_names_is_checked_as_a_download_is(rig):
    rig.programs["dfu-util"] = "/usr/bin/dfu-util"

    outcome = rig.flash("dfu", local_path=str(rig.tmp / "gone.dfu"))

    assert outcome == refused("Nothing was written. gone.dfu is empty or cannot be read, so there "
                              "is nothing in it to write.")
    assert rig.release.asked == 0 and rig.nothing_happened()


def test_a_file_the_profile_names_is_written_without_a_download(rig):
    rig.programs["dfu-util"] = "/usr/bin/dfu-util"
    given = rig.tmp / "mine.dfu"
    given.write_bytes(dfuse_file())

    assert rig.flash("dfu", local_path=str(given)).ok
    assert rig.release.asked == 0 and rig.downloaded == []
    assert rig.started == [["dfu-util", "-a", "0", "-D", str(given), "-R"]]


# -- which build ----------------------------------------------------------------------------------

def three_builds(rig) -> list[dict]:
    """Three builds for the profile's chip, and one for another chip, as a release has them."""
    rig.programs["dfu-util"] = "/usr/bin/dfu-util"
    builds = [rig.build(f"fw-{board}.dfu", dfuse_file()) for board in ("pico", "tiny", "feather")]
    rig.build("fw-nucleo.dfu", dfuse_file(), chip="stm32f4")
    return builds


def as_offered(builds) -> tuple:
    return tuple({"name": build["name"], "label": build["label"]} for build in builds)


def test_a_named_build_that_is_not_there_is_not_replaced_by_another(rig):
    builds = three_builds(rig)

    outcome = rig.flash("dfu", variant="fw-pico-w.dfu")

    assert outcome == FlashOutcome(
        False, message="Nothing was written. fw-pico-w.dfu is not a build in the latest release "
                       "of this firmware. Choose one of its builds and press Flash again.",
        wrote=False, choose_from=as_offered(builds))
    assert rig.nothing_happened()


def test_a_named_build_of_another_chip_is_not_taken(rig):
    three_builds(rig)

    outcome = rig.flash("dfu", variant="fw-nucleo.dfu")

    assert outcome.wrote is False and "fw-nucleo.dfu is not a build" in outcome.message
    assert rig.nothing_happened()


def test_a_named_build_is_found_among_several(rig):
    builds = three_builds(rig)

    assert rig.flash("dfu", variant="tiny").ok
    assert rig.downloaded == [builds[1]]


def test_several_builds_and_none_named_end_the_flash_with_the_builds_to_choose_from(rig):
    builds = three_builds(rig)

    outcome = rig.flash("dfu")

    assert outcome == FlashOutcome(
        False, message="Nothing was written yet. This firmware has 3 builds for RP2040. Choose "
                       "the one for your board and press Flash again.",
        wrote=False, choose_from=as_offered(builds))
    assert rig.nothing_happened()


def test_the_one_build_for_the_chip_is_taken(rig):
    rig.programs["dfu-util"] = "/usr/bin/dfu-util"
    only = rig.build("fw-pico.dfu", dfuse_file())
    rig.build("fw-nucleo.dfu", dfuse_file(), chip="stm32f4")

    assert rig.flash("dfu").ok
    assert rig.downloaded == [only]


def test_a_profile_that_names_no_chip_chooses_among_all_the_builds(rig):
    builds = three_builds(rig)

    outcome = rig.flash("dfu", chip="auto")

    assert outcome.choose_from == as_offered([*builds, rig.release.builds[3]])
    assert outcome.message.startswith("Nothing was written yet. This firmware has 4 builds. ")
    assert rig.nothing_happened()


def test_a_profile_that_names_no_chip_takes_a_release_of_one_build(rig):
    rig.programs["dfu-util"] = "/usr/bin/dfu-util"
    only = rig.build("fw-any.dfu", dfuse_file(), chip="whatever the resolver stamped")

    assert rig.flash("dfu", chip="auto").ok
    assert rig.downloaded == [only]


# -- the kind of file each tool takes -------------------------------------------------------------

def file_of(kind, tmp_path) -> bytes:
    """A file of *kind*, built from its layout."""
    from tests.esp_image_vectors import app_descriptor, esp_image_bytes

    return {
        "uf2": uf2_file,
        "dfuse": dfuse_file,
        "nrf dfu package": lambda: nrf_package(tmp_path / "made.zip").read_bytes(),
        "flipper package": lambda: flipper_package(tmp_path / "made.tgz").read_bytes(),
        "archive": lambda: zip_file(tmp_path / "other.zip", "readme.txt").read_bytes(),
        "intel hex": lambda: INTEL_HEX,
        "app": lambda: esp_image_bytes(kind="app", chip_id=9, flash_size_code=2,
                                       first_segment=app_descriptor()),
        "unknown": lambda: b"\x5a" * 1024,
    }[kind]()


TAKES = {"uf2": "a UF2 file", "cc2538_bsl": "an Intel HEX file", "dfu": "a DfuSe file",
         "nrf_dfu": "an nRF DFU package", "qflipper": "a Flipper package",
         "hackrf_spiflash": "a raw binary with no mark of another kind"}
LABEL = {"uf2": "A UF2 bootloader", "cc2538_bsl": "cc2538-bsl", "dfu": "dfu-util",
         "nrf_dfu": "nrfutil", "qflipper": "qFlipper", "hackrf_spiflash": "hackrf_spiflash"}
IS = {"uf2": "a UF2 file", "dfuse": "a DfuSe file", "nrf dfu package": "an nRF DFU package",
      "flipper package": "a Flipper package", "archive": "an archive",
      "intel hex": "an Intel HEX file", "app": "an app for the ESP32 family",
      "unknown": "a file of no kind this app knows"}
TAKEN = {"uf2": "uf2", "cc2538_bsl": "intel hex", "dfu": "dfuse", "nrf_dfu": "nrf dfu package",
         "qflipper": "flipper package", "hackrf_spiflash": "unknown"}


def all_tools(rig):
    rig.programs.update({"dfu-util": "/usr/bin/dfu-util", "cc2538-bsl": "/usr/bin/cc2538-bsl",
                         "hackrf_spiflash": "/usr/bin/hackrf_spiflash",
                         "adafruit-nrfutil": "/usr/bin/adafruit-nrfutil",
                         "qFlipper-cli": "/usr/bin/qFlipper-cli"})


@pytest.mark.parametrize("backend", sorted(TAKES))
@pytest.mark.parametrize("kind", sorted(IS))
def test_a_tool_is_handed_the_kind_it_takes_and_no_other(rig, monkeypatch, backend, kind):
    all_tools(rig)
    a_drive(rig, monkeypatch)
    rig.build("fw.bin", file_of(kind, rig.tmp))

    outcome = rig.flash(backend)

    if kind == TAKEN[backend]:
        assert outcome.ok and outcome.wrote is not False, outcome
    else:
        assert outcome == refused(f'Nothing was written. {LABEL[backend]} takes '
                                  f'{TAKES[backend]}, and "fw.bin" is {IS[kind]}.')
        assert rig.started == []
        assert os.listdir(rig.tmp / "drive") == ["INFO_UF2.TXT"]


def test_cc2538_bsl_is_not_handed_an_archive(rig):
    """The tool takes any file that is no Intel HEX file for a raw binary, erases the chip and
    writes it (its README)."""
    all_tools(rig)
    rig.build("CC1352P2_CC2652P_launchpad_coordinator_20250321.zip",
              zip_file(rig.tmp / "z.zip", "coordinator.hex").read_bytes())

    outcome = rig.flash("cc2538_bsl")

    assert outcome.message == (
        'Nothing was written. cc2538-bsl takes an Intel HEX file, and '
        '"CC1352P2_CC2652P_launchpad_coordinator_20250321.zip" is an archive.')
    assert rig.started == []


def test_nrfutil_takes_intel_hex_where_the_profile_says_how_to_make_a_package_of_it(rig):
    all_tools(rig)
    rig.build("sniffer.hex", INTEL_HEX)

    made = rig.flash("nrf_dfu", raw={"nrf_dfu_pkg_generate": {"hw_version": 52}})
    refused_hex = rig.flash("nrf_dfu")

    assert made.ok and [argv[1:3] for argv in rig.started] == [["dfu", "genpkg"],
                                                               ["dfu", "serial"]]
    assert refused_hex.message == ('Nothing was written. nrfutil takes an nRF DFU package, and '
                                   '"sniffer.hex" is an Intel HEX file.')


def test_a_package_whose_name_ends_in_hex_is_not_taken_for_intel_hex(rig):
    """The kind goes by the bytes, so no package is made from a package."""
    all_tools(rig)
    rig.build("rnode_firmware_rak4631.hex", nrf_package(rig.tmp / "p.zip").read_bytes())

    assert rig.flash("nrf_dfu", raw={"nrf_dfu_pkg_generate": {"hw_version": 52}}).ok
    assert [argv[1:3] for argv in rig.started] == [["dfu", "serial"]]


def test_the_kind_of_a_file_the_profile_names_is_held_against_the_tool_too(rig):
    all_tools(rig)
    given = rig.tmp / "mine.uf2"
    given.write_bytes(uf2_file())

    outcome = rig.flash("dfu", local_path=str(given))

    assert outcome.message == ('Nothing was written. dfu-util takes a DfuSe file, and "mine.uf2" '
                               'is a UF2 file.')
    assert rig.nothing_happened()


# -- the drive of a board in bootloader mode ------------------------------------------------------

def drives(rig, monkeypatch, *infos) -> list:
    """Folders for the flash to look in, each with an INFO_UF2.TXT of *infos* where one is not
    None. The lines of a file are those of microsoft/uf2's README."""
    folders = []
    for number, info in enumerate(infos):
        folder = rig.tmp / f"drive{number}"
        folder.mkdir()
        if info is not None:
            (folder / "INFO_UF2.TXT").write_text(info)
        folders.append(folder)
    monkeypatch.setattr(FlashEngine, "_uf2_candidate_volumes",
                        lambda self: [str(folder) for folder in folders])
    return folders


def a_uf2_build(rig) -> None:
    rig.build("fw.uf2", uf2_file())


def copied(folders) -> list:
    return [folder.name for folder in folders if (folder / "fw.uf2").exists()]


NO_BOARD = ("Nothing was written. No board in bootloader mode was found. Put the board in "
            "bootloader mode, so that it shows up as a drive, and flash again.")


def test_with_no_board_in_bootloader_mode_nothing_is_written(rig, monkeypatch):
    folders = drives(rig, monkeypatch, None, None)
    a_uf2_build(rig)

    outcome = rig.flash("uf2")

    assert outcome == refused(NO_BOARD)
    assert copied(folders) == []


def test_the_one_board_in_bootloader_mode_gets_the_file_and_the_last_word_says_what_is_known(
        rig, monkeypatch):
    folders = drives(rig, monkeypatch, None, "UF2 Bootloader v1.1.3 SFA\nModel: Arduino Zero\n")
    a_uf2_build(rig)

    outcome = rig.flash("uf2")

    said = (f"Copied to {folders[1]}. The app cannot see whether the board took the file.")
    assert outcome == FlashOutcome(True, message=said, wrote=True, verified=False)
    assert (folders[1] / "fw.uf2").read_bytes() == uf2_file()
    assert rig.said[-1] == said


def test_with_two_boards_in_bootloader_mode_nothing_is_written_and_each_is_named(
        rig, monkeypatch):
    folders = drives(
        rig, monkeypatch,
        "UF2 Bootloader v1.1.3 SFA\r\nModel: Arduino Zero\r\nBoard-ID: SAMD21G18A-Zero-v0\r\n",
        "UF2 Bootloader\nModel: Another board\n",
        "UF2 Bootloader\n")
    a_uf2_build(rig)

    outcome = rig.flash("uf2")

    assert outcome == refused(
        "Nothing was written. More than one board is in bootloader mode: "
        f"{folders[0]} (Model: Arduino Zero, Board-ID: SAMD21G18A-Zero-v0), "
        f"{folders[1]} (Model: Another board), {folders[2]}. "
        "Leave one plugged in and flash again.")
    assert copied(folders) == []


def test_what_a_board_says_of_itself_is_shown_as_plain_text(rig, monkeypatch):
    drives(rig, monkeypatch, "Model: \x1b[2Jodd\x00\nBoard-ID: x\n", "Model: B\n")
    a_uf2_build(rig)

    assert "(Model: [2Jodd, Board-ID: x)" in rig.flash("uf2").message


def test_a_drive_the_profile_names_is_a_board_only_with_its_info_file(rig, monkeypatch):
    def no_scan(self):
        raise AssertionError("the drives are not looked through when the profile names one")

    monkeypatch.setattr(FlashEngine, "_uf2_candidate_volumes", no_scan)
    named = rig.tmp / "named"
    named.mkdir()
    a_uf2_build(rig)

    outcome = rig.flash("uf2", raw={"uf2_target": str(named)})

    assert outcome == refused(NO_BOARD)
    assert not (named / "fw.uf2").exists()
    (named / "INFO_UF2.TXT").write_text("UF2 Bootloader\n")
    assert rig.flash("uf2", raw={"uf2_target": str(named)}).ok
    assert (named / "fw.uf2").read_bytes() == uf2_file()


def test_a_copy_that_stopped_does_not_say_whether_anything_was_written(rig, monkeypatch):
    folders = drives(rig, monkeypatch, "UF2 Bootloader\n")
    a_uf2_build(rig)

    def disk_full(src, dst, **_options):
        raise OSError(28, "No space left on device", dst)

    monkeypatch.setattr(flash_engine.shutil, "copy2", disk_full)

    outcome = rig.flash("uf2")

    assert outcome == FlashOutcome(
        False, wrote=None,
        message=(f"Flash failed. The copy to {folders[0]} did not end, so part of the file may "
                 "be on the board. The system said: No space left on device"))


# -- what each handler answers --------------------------------------------------------------------
# No stand-in prints a tool's lines here: none were read from the tools' sources. A stand-in
# gives an exit code and nothing else.

@pytest.mark.parametrize("backend", ["dfu", "cc2538_bsl", "hackrf_spiflash", "nrf_dfu",
                                     "qflipper"])
@pytest.mark.parametrize("code", [0, 1, 74])
def test_once_a_tool_was_started_something_was_written_and_nothing_is_verified(
        rig, monkeypatch, backend, code):
    all_tools(rig)
    rig.build("fw.bin", file_of(TAKEN[backend], rig.tmp))
    monkeypatch.setattr(flash_core, "_run_stream", lambda argv, on_line: rig.run(argv, on_line)
                        or code)

    outcome = rig.flash(backend)

    assert outcome == FlashOutcome(code == 0, wrote=True, verified=False)
    assert len(rig.started) == 1
    assert rig.said[-1] == ("Flash complete" if code == 0 else "Flash failed")


def test_a_transport_nrfutil_is_not_driven_over_ends_before_anything(rig):
    all_tools(rig)
    rig.build("pkg.zip", nrf_package(rig.tmp / "p.zip").read_bytes())

    outcome = rig.flash("nrf_dfu", raw={"nrf_dfu_transport": "ble"})

    assert outcome == refused("Nothing was written. Only nrfutil's DFU over a serial port is "
                              "wired, and this profile asks for ble.")
    assert rig.release.asked == 0 and rig.nothing_happened()


def test_a_package_that_could_not_be_made_from_intel_hex_wrote_nothing(rig, monkeypatch):
    all_tools(rig)
    rig.build("sniffer.hex", INTEL_HEX)
    monkeypatch.setattr(flash_core, "_run_stream", lambda argv, on_line: rig.run(argv, on_line)
                        or 2)

    outcome = rig.flash("nrf_dfu", raw={"nrf_dfu_pkg_generate": {"hw_version": 52}})

    assert outcome == refused("Nothing was written. nrfutil could not make a package of "
                              "sniffer.hex.")
    assert [argv[1:3] for argv in rig.started] == [["dfu", "genpkg"]]


class RealtekRig:
    """The BW16's bundle and the Realtek ImageTool, for the handler that is not one file's."""

    def __init__(self, rig, monkeypatch):
        from src.core.backends import rtl8720_backend

        self.rig, self.flashed, self.found, self.code = rig, [], True, 0
        for name in ("km0_boot_all.bin", "km4_boot_all.bin", "km0_km4_image2.bin"):
            rig.build(name, b"\x5a" * 64, chip="rtl8720")
        monkeypatch.setattr(rtl8720_backend, "ambd_tool_available", lambda *a: self.found)
        monkeypatch.setattr(flash_core, "download_to", self.download)
        monkeypatch.setattr(rtl8720_backend, "flash_ambd", self.flash_ambd)

    def download(self, url, folder, name, on_line):
        path = os.path.join(folder, name)
        with open(path, "wb") as file:
            file.write(self.rig.files[name])
        return path

    def flash_ambd(self, port, bundle, **options):
        if isinstance(self.code, Exception):
            raise self.code
        self.flashed.append(port)
        return self.code


@pytest.mark.parametrize("code", [0, 1])
def test_the_realtek_tool_that_was_started_wrote_and_verified_nothing(rig, monkeypatch, code):
    realtek = RealtekRig(rig, monkeypatch)
    realtek.code = code

    assert rig.flash("rtl8720") == FlashOutcome(code == 0, wrote=True, verified=False)
    assert realtek.flashed == [PORT]


def test_the_realtek_ends_before_its_tool_wrote_nothing(rig, monkeypatch):
    from src.core.backends import rtl8720_backend

    realtek = RealtekRig(rig, monkeypatch)
    realtek.found = False
    missing = rig.flash("rtl8720")
    realtek.found = True
    realtek.code = FileNotFoundError("AmebaD firmware bundle incomplete in x: missing ['a.bin']")
    incomplete = rig.flash("rtl8720")
    realtek.code = rtl8720_backend.AmbdToolNotFound("The ImageTool is gone.")
    gone = rig.flash("rtl8720")

    assert missing == refused("Nothing was written. This firmware is flashed with the Realtek "
                              "AmebaD ImageTool, which this computer does not have.")
    assert incomplete == refused("Nothing was written. AmebaD firmware bundle incomplete in x: "
                                 "missing ['a.bin']")
    assert gone == refused("Nothing was written. The ImageTool is gone.")
    assert realtek.flashed == []


def test_a_realtek_bundle_whose_release_could_not_be_fetched_wrote_nothing(rig, monkeypatch):
    realtek = RealtekRig(rig, monkeypatch)

    def offline():
        raise RuntimeError("no network")

    monkeypatch.setattr(rig.release, "latest_release", offline)

    assert rig.flash("rtl8720") == refused(
        "Nothing was written. The latest release of this firmware could not be fetched: "
        "no network")
    assert realtek.flashed == []


def test_a_realtek_bundle_that_could_not_be_downloaded_wrote_nothing(rig, monkeypatch):
    realtek = RealtekRig(rig, monkeypatch)

    def broken(url, folder, name, on_line):
        raise OSError("the connection was reset")

    monkeypatch.setattr(flash_core, "download_to", broken)

    assert rig.flash("rtl8720") == refused(
        "Nothing was written. km0_boot_all.bin could not be downloaded: the connection was reset")
    assert realtek.flashed == []


def test_a_realtek_bundle_file_that_is_not_the_pinned_one_wrote_nothing(rig, monkeypatch):
    realtek = RealtekRig(rig, monkeypatch)
    rig.release.builds[1]["sha256"] = "0" * 64

    outcome = rig.flash("rtl8720")

    assert outcome == refused("Nothing was written. km4_boot_all.bin does not match the SHA-256 "
                              "this firmware pins, so it is not the file that was meant.")
    assert realtek.flashed == []


def test_an_sd_image_is_never_written_from_here_and_says_so(rig):
    outcome = rig.flash("sd", name="Pwnagotchi")

    assert outcome.ok is False and outcome.wrote is False
    assert "flash_sd_image" in outcome.message and rig.said == [outcome.message]


def test_the_ends_of_the_adb_install_before_its_installer_wrote_nothing(rig, monkeypatch):
    from src.core.backends import adb_backend

    monkeypatch.setattr(adb_backend, "find_adb", lambda: None)
    monkeypatch.setattr(adb_backend, "full_install",
                        lambda *a, **k: pytest.fail("the installer was started"))

    other = rig.flash("adb", core_id="not-rayhunter")
    no_adb = rig.flash("adb", core_id="rayhunter")

    assert other.wrote is False and "only supports 'rayhunter'" in other.message
    assert no_adb == refused("Nothing was written. This firmware is flashed with Android "
                             "platform-tools (adb), which this computer does not have.")


def test_the_adb_install_does_not_say_whether_it_wrote(rig, monkeypatch):
    """The install downloads first and then runs the installer, and its code does not say
    which of the two ended it."""
    from src.core.backends import adb_backend

    monkeypatch.setattr(adb_backend, "find_adb", lambda: "/usr/bin/adb")
    monkeypatch.setattr(adb_backend, "full_install", lambda on_line, *a, **k: 1)

    assert rig.flash("adb", core_id="rayhunter") == FlashOutcome(False, wrote=None)
