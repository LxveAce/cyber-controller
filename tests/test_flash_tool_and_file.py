"""The one way from a build to a file, for the backends that are not esptool.

The release, the download and the start of a tool are stood in for. Every file is built by the
test from its layout (``tests/tool_file_vectors.py``). No board, no drive, no network.
"""
from __future__ import annotations

import os

import pytest

from src.core import flash_core, flash_engine, qflipper_tool, releases, tool_process
from src.core.backends import rtl8720_backend
from src.core.cross_comm import EventBus, TargetPool
from src.core.flash_engine import FirmwareProfile, FlashEngine, FlashOutcome
from src.core.serial_handler import ConnectionState, SerialConnection
from src.core.target_ingest import TargetIngestor
from src.protocols import get_protocol
from tests.github_stand_in import serve
from tests.test_bytes_are_heard import _Reads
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


def tool_error(name: str, code: int) -> str:
    detail = f" (exit {code})" if code > 0 else ""
    return (f"The {name} tool ended with an error{detail}. "
            "What is on the board now is not known.")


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


def cached_as(build) -> str:
    """The name the download gives the file of *build*: a member of an archive is named after
    the archive and itself (``flash_core.download_and_extract``)."""
    member = build.get("zip_member")
    if not member:
        return build["name"]
    archive = os.path.splitext(build.get("zip_name") or build["name"])[0]
    return f"{archive}_{os.path.basename(member)}"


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
        path = os.path.join(cache, cached_as(build))
        with open(path, "wb") as file:
            file.write(self.files[build["name"]])
        return path

    def run(self, argv, on_line, **_kwargs):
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


def of_its_release(build: dict) -> dict:
    """*build* as the download is handed it: with the firmware's id and the tag of its release,
    which the record beside the download notes."""
    return {**build, "firmware": "fw", "release": "v1"}


# -- a member out of an archive -------------------------------------------------------------------

def test_a_build_that_names_a_member_of_an_archive_gets_the_member(rig, monkeypatch):
    drive = a_drive(rig, monkeypatch)
    build = rig.build("meshtastic-rak4631-2.5.0", uf2_file(), chip="nrf52840",
                      zip_name=ARCHIVE, zip_member=MEMBER)

    outcome = rig.flash("uf2", chip="nrf52840", variant="meshtastic-rak4631-2.5.0")

    assert rig.downloaded == [of_its_release(build)], (
        "the build goes to the download whole, with its member, its firmware and its release")
    on_the_board = "firmware-nrf52840-2.5.0_firmware-rak4631-2.5.0.uf2"
    assert sorted(os.listdir(drive)) == ["INFO_UF2.TXT", on_the_board]
    assert (drive / on_the_board).read_bytes() == uf2_file()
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
    ("nrf_dfu", "adafruit-nrfutil"),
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
        raise releases.NotAsked(releases.NO_RELEASE)

    monkeypatch.setattr(rig.release, "latest_release", offline)

    outcome = rig.flash("dfu")

    assert outcome == refused("Nothing was written. GitHub has no release of fw at its "
                              "address. The repository may be private, or the release gone.")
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
    assert rig.started == [["/usr/bin/dfu-util", "-a", "0", "-D", str(given), "-R"]]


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
    assert rig.downloaded == [of_its_release(builds[1])]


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
    assert rig.downloaded == [of_its_release(only)]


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
    assert rig.downloaded == [of_its_release(only)]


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


def named_as(kind) -> str:
    """The name of a build of *kind*: cc2538-bsl goes by the ending of a name."""
    return "fw.hex" if kind == "intel hex" else "fw.bin"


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
    name = named_as(kind)
    rig.build(name, file_of(kind, rig.tmp))

    outcome = rig.flash(backend)

    if kind == TAKEN[backend]:
        assert outcome.ok and outcome.wrote is not False, outcome
    else:
        assert outcome == refused(f'Nothing was written. {LABEL[backend]} takes '
                                  f'{TAKES[backend]}, and "{name}" is {IS[kind]}.')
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

    monkeypatch.setattr(flash_engine.shutil, "copyfile", disk_full)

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
    rig.build(named_as(TAKEN[backend]), file_of(TAKEN[backend], rig.tmp))
    monkeypatch.setattr(flash_core, "_run_stream",
                        lambda argv, on_line, **_kwargs: rig.run(argv, on_line)
                        or code)

    outcome = rig.flash(backend)

    message = "" if code == 0 else tool_error(os.path.basename(rig.started[0][0]), code)
    assert outcome == FlashOutcome(code == 0, message=message, wrote=True, verified=False)
    assert len(rig.started) == 1
    assert rig.said[-1] == ("Flash complete" if code == 0 else message)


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
    monkeypatch.setattr(flash_core, "_run_stream",
                        lambda argv, on_line, **_kwargs: rig.run(argv, on_line)
                        or 2)

    outcome = rig.flash("nrf_dfu", raw={"nrf_dfu_pkg_generate": {"hw_version": 52}})

    assert outcome == refused("Nothing was written. nrfutil could not make a package of "
                              "sniffer.hex.")
    assert [argv[1:3] for argv in rig.started] == [["dfu", "genpkg"]]


REALTEK_TOOL = "/opt/realtek/upload_image_tool"


class RealtekRig:
    """The BW16's bundle and the Realtek ImageTool, for the handler that is not one file's."""

    def __init__(self, rig, monkeypatch):
        from src.core.backends import rtl8720_backend

        self.rig, self.flashed, self.found, self.code = rig, [], True, 0
        for name in ("km0_boot_all.bin", "km4_boot_all.bin", "km0_km4_image2.bin"):
            rig.build(name, b"\x5a" * 64, chip="rtl8720")
        monkeypatch.setattr(rtl8720_backend, "find_ambd_tool",
                            lambda *a: REALTEK_TOOL if self.found else None)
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
        return rtl8720_backend.RunResult(self.code, True, 300)


@pytest.mark.parametrize("code", [0, 1])
def test_the_realtek_tool_that_was_started_wrote_and_verified_nothing(rig, monkeypatch, code):
    realtek = RealtekRig(rig, monkeypatch)
    realtek.code = code

    message = "" if code == 0 else tool_error("upload_image_tool", code)
    assert rig.flash("rtl8720") == FlashOutcome(code == 0, message=message, wrote=True,
                                                 verified=False)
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
        raise releases.NotAsked(releases.NO_NETWORK, said="no network")

    monkeypatch.setattr(rig.release, "latest_release", offline)

    assert rig.flash("rtl8720") == refused(
        "Nothing was written. GitHub could not be reached. The system said: no network. "
        "Check the connection and flash again.")
    assert realtek.flashed == []


def test_a_realtek_bundle_github_has_no_release_of_names_the_firmware_and_why(rig,
                                                                              monkeypatch):
    realtek = RealtekRig(rig, monkeypatch)

    def gone():
        raise releases.NotAsked(releases.NO_RELEASE)

    monkeypatch.setattr(rig.release, "latest_release", gone)

    outcome = rig.flash("rtl8720", name="BW16 deauther")

    assert outcome.message == ("Nothing was written. GitHub has no release of BW16 deauther at "
                               "its address. The repository may be private, or the release gone.")
    assert outcome.not_asked == "no release" and realtek.flashed == []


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


SHIPPED = os.path.join(os.path.dirname(flash_core.__file__), "..", "config", "profiles")
NO_SD_WRITER = "Nothing was written. Writing SD card images is not available in the workspace yet."
NO_IMAGE = ("Nothing was written. The app has no single image of this firmware to write, so "
            "there is nothing to flash.")


def the_sd_writer_fails_the_test(monkeypatch):
    from src.core.backends import sd_backend

    for name in ("flash_sd", "discover_images"):
        monkeypatch.setattr(sd_backend, name,
                            lambda *_a, _name=name, **_k: pytest.fail(f"{_name} was called"))
    for name in ("flash_sd_image", "discover_sd_images"):
        monkeypatch.setattr(FlashEngine, name,
                            lambda *_a, _name=name, **_k: pytest.fail(f"{_name} was called"))


@pytest.mark.parametrize("file, words", [("pwnagotchi.json", NO_SD_WRITER),
                                         ("kali_arm.json", NO_IMAGE),
                                         ("raspyjack.json", NO_IMAGE)])
def test_an_sd_firmware_says_the_sentence_of_its_row_and_starts_nothing(rig, monkeypatch, file,
                                                                        words):
    from src.core import flash_badges

    the_sd_writer_fails_the_test(monkeypatch)
    profile = FirmwareProfile.from_file(os.path.join(SHIPPED, file))

    outcome = FlashEngine().flash_outcome(PORT, profile, lambda _pct, msg: rig.said.append(msg))

    assert outcome == refused(words) and rig.said == [words] and rig.nothing_happened()
    row = next(row for row in flash_badges.rows(lambda _backend: True) if row.id == profile.id)
    assert words == "Nothing was written. " + row.reason
    assert not any(word in words for word in ("flash_sd_image", "[sd]", "—"))


def the_adb_install_fails_the_test(monkeypatch):
    """Every way the adb backend has to look for a program, fetch or install fails the test."""
    from src.core.backends import adb_backend

    for name in ("find_adb", "full_install", "install_rayhunter", "provision_installer",
                 "install_orbic_network", "_github_latest", "_open", "_kept_archive",
                 "_run_adb"):
        monkeypatch.setattr(adb_backend, name,
                            lambda *_a, _name=name, **_k: pytest.fail(f"{_name} was called"))


RAYHUNTER_ELSEWHERE = refused(
    "Nothing was written. RayHunter is installed over the network from the Orbic card on the "
    "Dashboard, not from the firmware list.")


def test_rayhunter_from_the_firmware_list_starts_nothing_and_says_where_it_is_installed(
        rig, monkeypatch):
    the_adb_install_fails_the_test(monkeypatch)

    outcome = rig.flash("adb", core_id="rayhunter")

    assert outcome == RAYHUNTER_ELSEWHERE
    assert rig.said == [outcome.message] and rig.nothing_happened()


def test_the_shipped_rayhunter_profile_starts_nothing(monkeypatch):
    the_adb_install_fails_the_test(monkeypatch)
    said: list[str] = []
    profile = FirmwareProfile.from_file(os.path.join(
        os.path.dirname(flash_core.__file__), "..", "config", "profiles", "rayhunter.json"))

    outcome = FlashEngine().flash_outcome(PORT, profile, lambda _pct, msg: said.append(msg))

    assert outcome == RAYHUNTER_ELSEWHERE and said == [outcome.message]


def no_program_is_looked_for_and_no_folder_made(rig, monkeypatch):
    """Every way the engine has to look for a program fails the test, and the app's own folder,
    where every download, tool and kept file goes, is a folder of the test's own. The rig's
    download folder is the test's folder too. Gives a check that both are as they were."""
    from src.core import flash_backends

    home = rig.tmp / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("CC_TOOLS_DIR", str(home / ".cyber-controller" / "tools"))
    monkeypatch.setattr(flash_engine.shutil, "which",
                        lambda *_a, **_k: pytest.fail("shutil.which was called"))
    monkeypatch.setattr(flash_backends, "program",
                        lambda *_a, **_k: pytest.fail("flash_backends.program was called"))
    return lambda: os.listdir(rig.tmp) == ["home"] and os.listdir(home) == []


@pytest.mark.parametrize("backend, profile", [
    ("adb", {"core_id": "rayhunter"}), ("adb", {"core_id": "not-rayhunter"}),
    ("sd", {"id": "pwnagotchi"}), ("sd-image", {"id": "kali_arm"}), ("sd", {"id": "raspyjack"})],
    ids=["rayhunter", "another adb firmware", "pwnagotchi", "kali arm", "raspyjack"])
def test_a_handler_that_starts_nothing_looks_for_no_program_and_makes_no_folder(
        rig, monkeypatch, backend, profile):
    the_adb_install_fails_the_test(monkeypatch)
    the_sd_writer_fails_the_test(monkeypatch)
    as_it_was = no_program_is_looked_for_and_no_folder_made(rig, monkeypatch)

    outcome = rig.flash(backend, **profile)

    assert outcome.wrote is False and outcome.message.startswith("Nothing was written. ")
    assert as_it_was() and rig.nothing_happened()


def test_another_firmware_on_the_adb_backend_starts_nothing_and_says_the_list_s_reason(
        rig, monkeypatch):
    from src.core import flash_badges

    the_adb_install_fails_the_test(monkeypatch)

    outcome = rig.flash("adb", core_id="not-rayhunter")

    assert outcome == refused("Nothing was written. Not flashed from this list. Use the Orbic / "
                              "rayhunter card on the Dashboard.")
    assert rig.said == [outcome.message] and rig.nothing_happened()
    adb_rows = [row for row in flash_badges.rows(lambda _backend: True) if row.backend == "adb"]
    assert adb_rows and all(outcome.message == "Nothing was written. " + row.reason
                            for row in adb_rows)


# -- what the progress hears ----------------------------------------------------------------------

def flash_seen(rig, backend, chip="rp2040", **profile):
    """A flash, and everything the progress heard of it as (percent, words) pairs."""
    heard: list = []
    profile = FirmwareProfile(**{"backend": backend, "core_id": "fw", "chip": chip, **profile})
    outcome = FlashEngine().flash_outcome(PORT, profile, lambda pct, msg: heard.append((pct, msg)))
    return outcome, heard


@pytest.mark.parametrize("code", [0, 1, 74, -9])
def test_the_end_of_a_tool_that_was_started_is_said_to_the_progress_by_its_code(code):
    heard: list = []

    outcome = FlashEngine._tool_ended(code, "/usr/bin/tool",
                                      lambda pct, msg: heard.append((pct, msg)))

    message = "" if code == 0 else tool_error("tool", code)
    assert outcome == FlashOutcome(code == 0, message=message, wrote=True)
    assert heard == [(100, "Flash complete") if code == 0 else (0, message)]
    assert FlashEngine._tool_ended(code, "/usr/bin/tool", None) == outcome


def test_the_realtek_runners_own_limit_is_no_silence():
    """``rtl8720_backend`` ends its tool at a limit on the whole run, also while it prints, and
    answers -1 then."""
    assert FlashEngine._tool_ended(-1, "/usr/bin/upload_image_tool_linux", None) == FlashOutcome(
        False, message=tool_error("upload_image_tool_linux", -1), wrote=True)


@pytest.mark.parametrize("code", [0, 1])
def test_the_end_of_the_realtek_tool_is_said_to_the_progress(rig, monkeypatch, code):
    realtek = RealtekRig(rig, monkeypatch)
    realtek.code = code

    _outcome, heard = flash_seen(rig, "rtl8720")

    assert heard[-1] == ((100, "Flash complete") if code == 0
                        else (0, tool_error("upload_image_tool", code)))


# -- which build, again ---------------------------------------------------------------------------

def test_a_named_build_in_a_release_with_no_build_for_the_chip_is_said_to_have_none(rig):
    rig.programs["dfu-util"] = "/usr/bin/dfu-util"
    rig.build("fw-nucleo.dfu", dfuse_file(), chip="stm32f4")

    outcome = rig.flash("dfu", chip="rp2040", variant="fw-nucleo.dfu")

    assert outcome == refused(
        "Nothing was written. The latest release of this firmware has no build for RP2040.")
    assert rig.nothing_happened()


# -- qFlipper and the allowance to fetch it -------------------------------------------------------

def test_qflipper_that_is_there_is_not_fetched(rig, monkeypatch):
    monkeypatch.setenv("CC_QFLIPPER_AUTOFETCH", "1")
    monkeypatch.setattr(qflipper_tool, "provision_qflipper",
                        lambda *a, **k: pytest.fail("qFlipper was fetched where it was found"))
    rig.programs["qFlipper-cli"] = "/opt/cli"
    rig.build("fw.tgz", flipper_package(rig.tmp / "made.tgz").read_bytes(), chip="stm32wb55")

    assert rig.flash("qflipper", chip="stm32wb55").ok
    assert rig.started[0][0] == "/opt/cli"


@pytest.mark.parametrize("allowed", ["1", "true", "yes", "TRUE", "Yes"])
def test_qflipper_is_fetched_where_the_allowance_says_so_in_any_case(rig, monkeypatch, allowed):
    monkeypatch.setenv("CC_QFLIPPER_AUTOFETCH", allowed)
    fetched = []
    monkeypatch.setattr(qflipper_tool, "provision_qflipper",
                        lambda on_line=None, **_o: fetched.append(allowed) or "/q/cli")
    rig.build("fw.tgz", flipper_package(rig.tmp / "made.tgz").read_bytes(), chip="stm32wb55")

    assert rig.flash("qflipper", chip="stm32wb55").ok
    assert fetched == [allowed]


@pytest.mark.parametrize("allowed", ["", "0", "no", "false", "2"])
def test_qflipper_is_not_fetched_where_nothing_allows_it(rig, monkeypatch, allowed):
    monkeypatch.setenv("CC_QFLIPPER_AUTOFETCH", allowed)
    monkeypatch.setattr(qflipper_tool, "provision_qflipper",
                        lambda *a, **k: pytest.fail("qFlipper was fetched without leave"))
    rig.build("fw.tgz", b"\x1f\x8b", chip="stm32wb55")

    assert rig.flash("qflipper", chip="stm32wb55") == refused(NO_QFLIPPER_CLI + GET_QFLIPPER)


@pytest.mark.parametrize("error", [OSError("the disk is full"), RuntimeError("no list")],
                         ids=["an OS error", "a runtime error"])
def test_a_fetch_of_qflipper_that_failed_for_any_reason_is_said(rig, monkeypatch, error):
    monkeypatch.setenv("CC_QFLIPPER_AUTOFETCH", "1")

    def failing(on_line=None, **_options):
        raise error

    monkeypatch.setattr(qflipper_tool, "provision_qflipper", failing)
    rig.build("fw.tgz", b"\x1f\x8b", chip="stm32wb55")

    assert rig.flash("qflipper", chip="stm32wb55") == refused(
        f"Nothing was written. qFlipper could not be fetched: {error}")


# -- the program a tool is started by -------------------------------------------------------------

def test_a_backend_that_starts_no_program_is_ready_with_the_name_of_none(rig):
    rig.build("fw.uf2", uf2_file())
    profile = FirmwareProfile(backend="uf2", core_id="fw", chip="rp2040")

    ready = FlashEngine()._tool_and_file("uf2", profile, None, lambda line: None, str(rig.tmp))

    assert (ready.tool, ready.name, ready.kind) == ("", "fw.uf2", "uf2")
    assert os.path.basename(ready.path) == "fw.uf2"


def test_a_tool_the_profile_names_that_is_not_there_is_replaced_by_the_others(rig):
    rig.programs["adafruit-nrfutil"] = "/usr/bin/a"
    rig.build("pkg.zip", nrf_package(rig.tmp / "made.zip").read_bytes())

    rig.flash("nrf_dfu", raw={"nrf_dfu_tool": "my-nrfutil"})

    assert rig.started[0][0] == "/usr/bin/a"


# -- a release that could not be found in another way --------------------------------------------

@pytest.mark.parametrize("error", [OSError("HTTP Error 404: Not Found"),
                                   RuntimeError("HTTP Error 404: Not Found")],
                         ids=["an OS error", "a runtime error"])
def test_a_release_the_profile_cannot_find_is_said_to_be_the_apps_fault(rig, monkeypatch, error):
    rig.programs["dfu-util"] = "/usr/bin/dfu-util"

    def offline():
        raise error

    monkeypatch.setattr(rig.release, "latest_release", offline)

    outcome = rig.flash("dfu", name="A firmware")

    assert outcome == refused("Nothing was written. The profile of A firmware cannot find its "
                              "builds: HTTP Error 404: Not Found. That is a fault of the app, "
                              "not of the board.")
    assert rig.said[-1] == outcome.message


# -- a member of an archive, named as a person knows it -------------------------------------------

def a_member_in_the_cache(rig, monkeypatch, data):
    """A download that leaves the member of an archive in the cache, as the real one does."""
    def download(build, cache, on_line):
        rig.downloaded.append(build)
        path = os.path.join(cache, cached_as(build))
        with open(path, "wb") as file:
            file.write(data)
        return path

    monkeypatch.setattr(flash_core, "download_variant_image", download)


def test_a_file_that_is_refused_is_named_by_the_member_of_its_archive(rig, monkeypatch):
    rig.programs["cc2538-bsl"] = "/usr/bin/cc2538-bsl"
    rig.build("coordinator-2.5", b"", zip_name="coordinator.zip", zip_member="boards/fw.bin")
    a_member_in_the_cache(rig, monkeypatch, b"\x5a" * 64)

    outcome = rig.flash("cc2538_bsl")

    assert outcome == refused('Nothing was written. cc2538-bsl takes an Intel HEX file, and '
                              '"fw.bin" is a file of no kind this app knows.')
    assert rig.started == []


def test_a_member_that_is_not_the_pinned_file_is_named_by_the_member(rig, monkeypatch):
    rig.programs["cc2538-bsl"] = "/usr/bin/cc2538-bsl"
    rig.build("coordinator-2.5", b"", zip_name="coordinator.zip", zip_member="boards/fw.hex",
              sha256="0" * 64)
    a_member_in_the_cache(rig, monkeypatch, INTEL_HEX)

    outcome = rig.flash("cc2538_bsl")

    assert outcome == refused("Nothing was written. fw.hex does not match the SHA-256 this "
                              "firmware pins, so it is not the file that was meant.")
    assert rig.started == []


def test_an_empty_member_is_named_by_the_member(rig, monkeypatch):
    rig.programs["dfu-util"] = "/usr/bin/dfu-util"
    rig.build("fw-2.5", b"", zip_name="fw.zip", zip_member="boards/fw.dfu")
    a_member_in_the_cache(rig, monkeypatch, b"")

    assert rig.flash("dfu") == refused("Nothing was written. fw.dfu is empty or cannot be read, "
                                       "so there is nothing in it to write.")


# -- the log of a download and of a pin -----------------------------------------------------------

def test_a_download_that_failed_is_in_the_log(rig, monkeypatch):
    rig.programs["cc2538-bsl"] = "/usr/bin/cc2538-bsl"
    rig.build("sniffle.hex", INTEL_HEX)

    def failed(build, cache, on_line):
        raise OSError("the connection was reset")

    monkeypatch.setattr(flash_core, "download_variant_image", failed)

    rig.flash("cc2538_bsl")

    assert "[cc2538_bsl] download failed: the connection was reset" in rig.said


def test_a_file_that_is_not_the_pinned_one_is_in_the_log(rig):
    rig.programs["cc2538-bsl"] = "/usr/bin/cc2538-bsl"
    rig.build("sniffle.hex", INTEL_HEX, sha256="0" * 64)

    rig.flash("cc2538_bsl")

    assert any(line.startswith("[cc2538_bsl] SHA-256 mismatch for sniffle.hex")
               for line in rig.said)


def test_a_file_that_cannot_be_read_for_its_sha256_is_not_the_one_that_was_meant(
        rig, monkeypatch):
    rig.programs["cc2538-bsl"] = "/usr/bin/cc2538-bsl"
    rig.build("sniffle.hex", INTEL_HEX, sha256="0" * 64)

    def unreadable(path, expected, on_line):
        raise OSError("the file cannot be read")

    monkeypatch.setattr(flash_core, "verify_sha256", unreadable)

    outcome = rig.flash("cc2538_bsl")

    assert outcome == refused("Nothing was written. sniffle.hex does not match the SHA-256 this "
                              "firmware pins, so it is not the file that was meant.")
    assert "[cc2538_bsl] the file cannot be read" in rig.said
    assert rig.started == []


# -- the kinds a tool is refused, and what it says of the kinds it takes --------------------------

ESP_IS = {"whole image": "a whole image for the ESP32 family",
          "partition table": "a partition table", "esp8266 image": "an image for an ESP8266"}


def esp_file_of(kind) -> bytes:
    """A file of one of the kinds of esptool's own, built from its layout."""
    from tests.esp_image_vectors import (
        MIB,
        binary_partition_table,
        esp8266_rom_image_bytes,
        merged_image_bytes,
    )

    return {
        "whole image": lambda: merged_image_bytes(chip="esp32s3", flash_size_bytes=4 * MIB)[0],
        "partition table": lambda: binary_partition_table(4 * MIB),
        "esp8266 image": lambda: esp8266_rom_image_bytes((0x40100000, b"\x12\x34\x56\x78" * 64)),
    }[kind]()


@pytest.mark.parametrize("backend", sorted(TAKES))
@pytest.mark.parametrize("kind", sorted(ESP_IS))
def test_a_tool_is_not_handed_a_file_that_esptool_writes(rig, monkeypatch, backend, kind):
    all_tools(rig)
    a_drive(rig, monkeypatch)
    rig.build("fw.bin", esp_file_of(kind))

    outcome = rig.flash(backend)

    assert outcome == refused(f'Nothing was written. {LABEL[backend]} takes {TAKES[backend]}, '
                              f'and "fw.bin" is {ESP_IS[kind]}.')
    assert rig.started == []


def test_nrfutil_that_can_make_a_package_says_that_it_takes_intel_hex_too(rig):
    all_tools(rig)
    rig.build("x.zip", zip_file(rig.tmp / "z.zip", "readme.txt").read_bytes())

    outcome = rig.flash("nrf_dfu", raw={"nrf_dfu_pkg_generate": {"hw_version": 52}})

    assert outcome == refused("Nothing was written. nrfutil takes an Intel HEX file or an nRF DFU "
                              'package, and "x.zip" is an archive.')


# -- the drive of a board, again ------------------------------------------------------------------

def test_a_board_is_known_by_the_info_name_in_lowercase(rig, monkeypatch):
    folders = drives(rig, monkeypatch, "UF2 Bootloader\n")
    (folders[0] / "INFO_UF2.TXT").unlink()
    (folders[0] / "info_uf2.txt").write_text("UF2 Bootloader\n")
    a_uf2_build(rig)
    real_isfile, asked = os.path.isfile, []

    def isfile(path):
        """As a file system that tells small letters from capitals would answer."""
        if os.path.basename(path).upper() == "INFO_UF2.TXT":
            asked.append(os.path.basename(path))
            return (real_isfile(path) and
                    os.path.basename(path) in os.listdir(os.path.dirname(path)))
        return real_isfile(path)

    monkeypatch.setattr(os.path, "isfile", isfile)

    assert rig.flash("uf2").ok
    assert asked == ["info_uf2.txt"] and copied(folders) == [folders[0].name]


@pytest.mark.parametrize("name", ["INFO_UF2.TXT", "info_uf2.txt", "InFo_Uf2.TxT"])
def test_each_ascii_case_of_the_info_name_shows_its_model_and_board_id(
        rig, monkeypatch, name):
    import builtins

    folders = drives(rig, monkeypatch, None, "UF2 Bootloader\n")
    (folders[0] / name).write_text("Model: Board A\nBoard-ID: A1\n")
    a_uf2_build(rig)
    real_isfile = os.path.isfile
    real_open = builtins.open

    def case_sensitive_isfile(path):
        return (real_isfile(path) and
                os.path.basename(path) in os.listdir(os.path.dirname(path)))

    def case_sensitive_open(file, *args, **options):
        if os.path.dirname(os.fspath(file)) == str(folders[0]):
            if os.path.basename(file) != name:
                raise FileNotFoundError(file)
        return real_open(file, *args, **options)

    monkeypatch.setattr(os.path, "isfile", case_sensitive_isfile)
    monkeypatch.setattr(builtins, "open", case_sensitive_open)

    outcome = rig.flash("uf2")

    assert outcome == refused(
        "Nothing was written. More than one board is in bootloader mode: "
        f"{folders[0]} (Model: Board A, Board-ID: A1), {folders[1]}. "
        "Leave one plugged in and flash again.")
    assert copied(folders) == []


def test_similar_names_and_nested_files_do_not_identify_a_board(rig, monkeypatch):
    folders = drives(rig, monkeypatch, None)
    (folders[0] / "prefix_INFO_UF2.TXT").write_text("Model: Wrong\n")
    (folders[0] / "ınfo_uf2.txt").write_text("Model: Unicode\n")
    nested = folders[0] / "nested"
    nested.mkdir()
    (nested / "info_uf2.txt").write_text("Model: Nested\n")
    a_uf2_build(rig)

    assert rig.flash("uf2") == refused(NO_BOARD)
    assert copied(folders) == []


@pytest.mark.parametrize("other_board", [False, True])
def test_two_spellings_on_one_drive_refuse_even_with_another_valid_drive(
        rig, monkeypatch, other_board):
    import builtins
    import io

    folders = drives(rig, monkeypatch, None, "Model: Valid\n" if other_board else None)
    a_uf2_build(rig)
    names = ["INFO_UF2.TXT", "info_uf2.txt"]
    contents = {names[0]: b"Model: First\n", names[1]: b"Model: Second\n"}
    real_listdir, real_isfile, real_open = os.listdir, os.path.isfile, builtins.open
    copies = []

    def listdir(path):
        return names if os.fspath(path) == str(folders[0]) else real_listdir(path)

    def isfile(path):
        if os.path.dirname(path) == str(folders[0]) and os.path.basename(path) in contents:
            return True
        return real_isfile(path)

    def opening(file, *args, **options):
        if os.path.dirname(os.fspath(file)) == str(folders[0]):
            return io.BytesIO(contents[os.path.basename(file)])
        return real_open(file, *args, **options)

    def copyfile(src, dst):
        copies.append((src, dst))
        return dst

    monkeypatch.setattr(os, "listdir", listdir)
    monkeypatch.setattr(os.path, "isfile", isfile)
    monkeypatch.setattr(builtins, "open", opening)
    monkeypatch.setattr(flash_engine.shutil, "copyfile", copyfile)

    outcome = rig.flash("uf2")

    assert outcome == refused(
        f"Nothing was written. The UF2 information file has more than one spelling on "
        f"{folders[0]}. Keep one INFO_UF2.TXT file on that drive and flash again.")
    assert copies == []


def test_lowercase_info_on_named_drive_copies_to_the_drive_root(rig, monkeypatch):
    named = rig.tmp / "named"
    named.mkdir()
    (named / "info_uf2.txt").write_text("Model: Board A\n")
    a_uf2_build(rig)
    copies = []
    real_isfile = os.path.isfile

    def no_scan(self):
        raise AssertionError("a named drive does not start a volume scan")

    def case_sensitive_isfile(path):
        return (real_isfile(path) and
                os.path.basename(path) in os.listdir(os.path.dirname(path)))

    def copyfile(src, dst):
        copies.append((src, dst))
        return dst

    monkeypatch.setattr(FlashEngine, "_uf2_candidate_volumes", no_scan)
    monkeypatch.setattr(os.path, "isfile", case_sensitive_isfile)
    monkeypatch.setattr(flash_engine.shutil, "copyfile", copyfile)

    outcome = rig.flash("uf2", raw={"uf2_target": str(named)})

    assert outcome == FlashOutcome(
        True, wrote=True,
        message=f"Copied to {named}. The app cannot see whether the board took the file.")
    assert len(copies) == 1
    assert os.path.basename(copies[0][0]) == "fw.uf2"
    assert copies[0][1] == str(named / "fw.uf2")


def test_cancel_before_copy_on_lowercase_info_drive_keeps_the_copy_untried(rig, monkeypatch):
    named = rig.tmp / "named"
    named.mkdir()
    (named / "info_uf2.txt").write_text("Model: Board A\n")
    a_uf2_build(rig)
    real_isfile = os.path.isfile
    calls = []

    def case_sensitive_isfile(path):
        return (real_isfile(path) and
                os.path.basename(path) in os.listdir(os.path.dirname(path)))

    def cancelled(self, progress, stoppable):
        calls.append(stoppable)
        return refused("Nothing was written. The flash was cancelled.")

    monkeypatch.setattr(FlashEngine, "_uf2_candidate_volumes", lambda self: [str(named)])
    monkeypatch.setattr(FlashEngine, "_cancelled_at_the_write", cancelled)
    monkeypatch.setattr(os.path, "isfile", case_sensitive_isfile)
    monkeypatch.setattr(flash_engine.shutil, "copyfile",
                        lambda src, dst: pytest.fail("copy began after cancellation"))

    assert rig.flash("uf2") == refused("Nothing was written. The flash was cancelled.")
    assert calls == [False]


@pytest.mark.parametrize("ending", [b"\n", b"\r\n", b"\r"])
@pytest.mark.parametrize("whole", [False, True], ids=["in-name", "whole-lines"])
def test_a_network_name_cannot_supply_uf2_information_through_the_serial_reader(
        rig, monkeypatch, ending, whole):
    empty = rig.tmp / "empty"
    empty.mkdir()
    a_uf2_build(rig)
    monkeypatch.setattr(FlashEngine, "_uf2_candidate_volumes", lambda self: [str(empty)])
    monkeypatch.setattr(flash_engine.shutil, "copyfile",
                        lambda src, dst: pytest.fail("a network name selected a drive"))
    conn = SerialConnection(PORT)
    conn._serial = _Reads(conn, [])
    conn._set_state(ConnectionState.CONNECTED)
    TargetIngestor(TargetPool(EventBus())).attach(conn, get_protocol("marauder"))
    heard = []
    conn.on_line(heard.append)
    claim = b"INFO_UF2.TXT" + ending + b"Model: Spoof" + ending + b"Board-ID: fake"
    name = b"Network" + ending + claim + ending + b"Again" if whole else claim
    row = b"-50 Ch: 6 aa:bb:cc:11:22:33 ESSID: " + name + b" 31 04 " + ending
    conn._serial._reads.append(row)
    conn._stop_event.clear()
    conn._reader_loop()

    outcome = rig.flash("uf2")

    assert any("Model: Spoof" in line for line in heard)
    assert any("Board-ID: fake" in line for line in heard)
    assert outcome == refused(NO_BOARD)


def test_a_folder_called_as_the_info_file_makes_no_board(rig, monkeypatch):
    folders = drives(rig, monkeypatch, None)
    (folders[0] / "INFO_UF2.TXT").mkdir()
    a_uf2_build(rig)

    assert rig.flash("uf2") == refused(NO_BOARD)
    assert copied(folders) == []


def test_no_board_is_said_to_the_progress(rig, monkeypatch):
    drives(rig, monkeypatch, None)
    a_uf2_build(rig)

    outcome, heard = flash_seen(rig, "uf2")

    assert outcome == refused(NO_BOARD) and heard[-1] == (0, NO_BOARD)


def test_two_boards_in_bootloader_mode_are_too_many(rig, monkeypatch):
    folders = drives(rig, monkeypatch, "UF2 Bootloader\n", "UF2 Bootloader\n")
    a_uf2_build(rig)

    outcome, heard = flash_seen(rig, "uf2")

    assert outcome == refused(
        f"Nothing was written. More than one board is in bootloader mode: {folders[0]}, "
        f"{folders[1]}. Leave one plugged in and flash again.")
    assert heard[-1] == (0, outcome.message) and copied(folders) == []


def two_boards(rig, monkeypatch, info: bytes) -> list:
    """Two boards in bootloader mode, the first with the file *info*."""
    folders = drives(rig, monkeypatch, "", "UF2 Bootloader\n")
    (folders[0] / "INFO_UF2.TXT").write_bytes(info)
    a_uf2_build(rig)
    return folders


@pytest.mark.parametrize("info, shown", [
    (b"UF2 Bootloader\r\nModel :  Arduino Zero\r\n  Board-ID  :SAMD21 \r\n",
     "(Model: Arduino Zero, Board-ID: SAMD21)"),
    (b"Model: Raspberry Pi RP2: B1\n", "(Model: Raspberry Pi RP2: B1)"),
    (b"UF2 Bootloader: v1.1.3\nDate: Jan 1 2020\nModel: X\n", "(Model: X)"),
    (b"Model:\nBoard-ID: B\nModel:   \n", "(Board-ID: B)"),
    (b"Model: \xff\xfeAB\xc3\nBoard-ID: \xe2\x82\n", "(Model: AB)"),
], ids=["blanks around the keys and the values", "a colon in the value", "other keys",
        "no value", "bytes that are no text"])
def test_what_a_board_says_of_itself_is_its_model_and_its_board_id_and_no_more(
        rig, monkeypatch, info, shown):
    folders = two_boards(rig, monkeypatch, info)

    assert f"{folders[0]} {shown}, {folders[1]}. Leave one" in rig.flash("uf2").message


def test_only_the_first_4096_bytes_of_the_info_file_of_a_board_are_read(rig, monkeypatch):
    folders = two_boards(rig, monkeypatch, b"Model: " + b"A" * 5000 + b"\nBoard-ID: late\n")

    message = rig.flash("uf2").message

    assert f"{folders[0]} (Model: {'A' * 4089}), {folders[1]}." in message


def test_a_board_whose_info_file_cannot_be_read_is_named_by_its_drive(rig, monkeypatch):
    import builtins

    folders = two_boards(rig, monkeypatch, b"Model: Hidden\n")
    (folders[1] / "INFO_UF2.TXT").write_text("Model: Other\n")
    hidden, real_open = os.path.join(str(folders[0]), "INFO_UF2.TXT"), builtins.open

    def opening(file, *args, **options):
        if str(file) == hidden:
            raise PermissionError(13, "Permission denied", hidden)
        return real_open(file, *args, **options)

    with monkeypatch.context() as patched:
        patched.setattr(builtins, "open", opening)
        message = rig.flash("uf2").message

    assert f"{folders[0]}, {folders[1]} (Model: Other)." in message


def test_a_copy_that_stopped_with_no_reason_of_the_system_says_what_it_was_told(
        rig, monkeypatch):
    folders = drives(rig, monkeypatch, "UF2 Bootloader\n")
    a_uf2_build(rig)

    def stopped(src, dst, **_options):
        raise OSError("the drive went away")

    monkeypatch.setattr(flash_engine.shutil, "copyfile", stopped)

    outcome, heard = flash_seen(rig, "uf2")

    said = (f"Flash failed. The copy to {folders[0]} did not end, so part of the file may be on "
            "the board. The system said: the drive went away")
    assert outcome == FlashOutcome(False, message=said, wrote=None)
    assert heard[-1] == (0, said)


def test_a_copy_that_ended_is_said_to_the_progress_as_complete(rig, monkeypatch):
    drives(rig, monkeypatch, "UF2 Bootloader\n")
    a_uf2_build(rig)

    outcome, heard = flash_seen(rig, "uf2")

    assert outcome.ok and heard[-1] == (100, outcome.message)


# -- the Realtek bundle, again --------------------------------------------------------------------

def test_a_file_of_the_realtek_bundle_that_failed_to_download_in_any_way_is_said(
        rig, monkeypatch):
    realtek = RealtekRig(rig, monkeypatch)

    def broken(url, folder, name, on_line):
        raise RuntimeError("the release was moved")

    monkeypatch.setattr(flash_core, "download_to", broken)

    assert rig.flash("rtl8720") == refused(
        "Nothing was written. km0_boot_all.bin could not be downloaded: the release was moved")
    assert realtek.flashed == []


def test_a_file_of_the_realtek_bundle_that_cannot_be_read_for_its_sha256_is_refused(
        rig, monkeypatch):
    realtek = RealtekRig(rig, monkeypatch)
    rig.release.builds[1]["sha256"] = "0" * 64

    def unreadable(path, expected, on_line):
        raise OSError("the file cannot be read")

    monkeypatch.setattr(flash_core, "verify_sha256", unreadable)

    assert rig.flash("rtl8720") == refused(
        "Nothing was written. km4_boot_all.bin does not match the SHA-256 this firmware pins, "
        "so it is not the file that was meant.")
    assert realtek.flashed == []


def test_a_realtek_tool_that_stopped_by_an_error_of_its_own_does_not_say_whether_it_wrote(
        rig, monkeypatch):
    realtek = RealtekRig(rig, monkeypatch)
    realtek.code = RuntimeError("the port went away")

    outcome, heard = flash_seen(rig, "rtl8720")

    assert outcome == FlashOutcome(False) and outcome.wrote is None
    assert heard[-1] == (0, "Flash failed")
    assert realtek.flashed == []


# -- an SD image, named ---------------------------------------------------------------------------

@pytest.mark.parametrize("backend", ["sd", "sd-image"])
@pytest.mark.parametrize("profile, words", [
    ({"name": "Pwnagotchi", "id": "pwn"}, NO_SD_WRITER), ({}, NO_SD_WRITER),
    ({"id": "Kali-ARM"}, NO_IMAGE), ({"id": "RASPYJACK"}, NO_IMAGE)],
    ids=["another firmware", "no id", "kali arm in capitals", "raspyjack in capitals"])
def test_an_sd_image_is_said_by_its_id_whatever_its_case_and_its_dash(rig, monkeypatch, backend,
                                                                      profile, words):
    the_sd_writer_fails_the_test(monkeypatch)

    assert rig.flash(backend, **profile) == refused(words)


# -- a program that could not be started ----------------------------------------------------------

#: The runner itself, kept before any test stands in for it.
REAL_RUN_STREAM = flash_core._run_stream
FOUND = {"dfu": "/usr/bin/dfu-util", "cc2538_bsl": "/usr/bin/cc2538-bsl",
         "hackrf_spiflash": "/usr/bin/hackrf_spiflash", "nrf_dfu": "/usr/bin/adafruit-nrfutil",
         "qflipper": "/usr/bin/qFlipper-cli"}


@pytest.mark.parametrize("backend", sorted(FOUND))
def test_a_program_that_could_not_be_started_wrote_nothing(rig, monkeypatch, backend):
    """The runner gives 127 for a program it could not start, as a shell does."""
    all_tools(rig)
    rig.build(named_as(TAKEN[backend]), file_of(TAKEN[backend], rig.tmp))
    monkeypatch.setattr(flash_core, "_run_stream",
                        lambda argv, on_line, **_kwargs: rig.run(argv, on_line)
                        or tool_process.NOT_STARTED)

    outcome, heard = flash_seen(rig, backend)

    said = f"Nothing was written. The program {FOUND[backend]} could not be started."
    assert outcome == refused(said) and heard[-1] == (0, said)
    assert [argv[0] for argv in rig.started] == [FOUND[backend]]


@pytest.mark.parametrize("backend", sorted(FOUND))
def test_a_tool_the_app_ended_for_its_silence_wrote_what_nobody_knows(rig, monkeypatch, backend):
    """Ended by the app, a tool answers 1 on Windows, and the flash was said to have
    written."""
    all_tools(rig)
    rig.build(named_as(TAKEN[backend]), file_of(TAKEN[backend], rig.tmp))
    monkeypatch.setattr(flash_core, "_run_stream",
                        lambda argv, on_line, **_kwargs: tool_process.ended_silent(
        on_line, os.path.basename(argv[0]), tool_process.TOOL_SILENCE))

    outcome, heard = flash_seen(rig, backend)

    said = (f"{os.path.basename(FOUND[backend])} printed nothing for 10 minutes, so the app ended "
            "it. What it had written to the board is not known.")
    assert outcome == FlashOutcome(False, message=said, wrote=None, stopped="silent")
    assert heard[-1] == (0, said)


def test_the_runner_says_with_127_that_it_could_not_start_a_program(rig, monkeypatch):
    all_tools(rig)
    rig.build("sniffle.hex", INTEL_HEX)

    def no_such_program(argv, **_options):
        raise FileNotFoundError(2, "No such file or directory", argv[0])

    monkeypatch.setattr(flash_core, "_run_stream", REAL_RUN_STREAM)
    monkeypatch.setattr(tool_process.subprocess, "Popen", no_such_program)

    assert rig.flash("cc2538_bsl") == refused(
        "Nothing was written. The program /usr/bin/cc2538-bsl could not be started.")


def test_dfu_util_is_started_by_the_program_that_was_found(rig):
    """A name the system finds with another ending, such as dfu-util.cmd, is not found again
    by the start of a bare dfu-util."""
    rig.programs["dfu-util"] = "C:/tools/dfu-util.cmd"
    rig.build("fw.dfu", dfuse_file())

    assert rig.flash("dfu").ok
    assert rig.started[0][0] == "C:/tools/dfu-util.cmd"


def test_a_realtek_tool_that_could_not_be_started_wrote_nothing(rig, monkeypatch):
    realtek = RealtekRig(rig, monkeypatch)
    realtek.code = tool_process.NOT_STARTED

    assert rig.flash("rtl8720") == refused(
        f"Nothing was written. The program {REALTEK_TOOL} could not be started.")


# -- the name cc2538-bsl goes by ------------------------------------------------------------------

@pytest.mark.parametrize("name", ["sniffle_cc2652p1.bin", "sniffle.txt", "sniffle", "SNIFFLE.HEX",
                                  "sniffle.hex.bin"])
def test_cc2538_bsl_is_not_handed_intel_hex_under_a_name_it_takes_for_a_raw_binary(rig, name):
    """Where python-magic is not there, the tool goes by the ending of the name, in small
    letters, and writes any other file as a raw binary after the erase (its source,
    ``FirmwareFile``)."""
    all_tools(rig)
    rig.build(name, INTEL_HEX)

    outcome, heard = flash_seen(rig, "cc2538_bsl")

    said = (f'Nothing was written. cc2538-bsl goes by a file\'s name, and "{name}" does not end '
            'in .hex, .ihx or .ihex.')
    assert outcome == refused(said) and heard[-1] == (0, said)
    assert rig.started == []


@pytest.mark.parametrize("name", ["sniffle.hex", "sniffle.ihx", "sniffle.ihex"])
def test_cc2538_bsl_is_handed_intel_hex_under_each_ending_it_reads_as_one(rig, name):
    all_tools(rig)
    rig.build(name, INTEL_HEX)

    assert rig.flash("cc2538_bsl").ok
    assert os.path.basename(rig.started[0][-1]) == name


# -- the bytes of a UF2 file and nothing else -----------------------------------------------------

def test_a_uf2_copy_writes_the_bytes_and_not_the_times_of_the_file(rig, monkeypatch):
    """A board that restarts as the last block lands takes its drive away, so a step after the
    bytes, such as setting the file's times, fails on a copy that landed whole."""
    folders = drives(rig, monkeypatch, "UF2 Bootloader\n")
    a_uf2_build(rig)
    long_ago = 1_000_000_000

    def an_old_file(build, cache, on_line):
        path = rig.download(build, cache, on_line)
        os.utime(path, (long_ago, long_ago))
        return path

    monkeypatch.setattr(flash_core, "download_variant_image", an_old_file)

    assert rig.flash("uf2").ok
    copy = folders[0] / "fw.uf2"
    assert copy.read_bytes() == uf2_file()
    assert copy.stat().st_mtime > long_ago + 86400


# -- the scratch folder of a flash ----------------------------------------------------------------

def a_flipper_build(rig) -> None:
    rig.programs["qFlipper-cli"] = "/usr/bin/qFlipper-cli"
    rig.build("fw.tgz", flipper_package(rig.tmp / "made.tgz").read_bytes(), chip="stm32wb55")


def a_hex_build_for_nrfutil(rig) -> None:
    all_tools(rig)
    rig.build("sniffer.hex", INTEL_HEX)


def ended_by(rig, monkeypatch, code) -> None:
    monkeypatch.setattr(flash_core, "_run_stream",
                        lambda argv, on_line, **_kwargs: rig.run(argv, on_line)
                        or code)


NRF_FROM_HEX = {"raw": {"nrf_dfu_pkg_generate": {"hw_version": 52}}}
SCRATCH_ENDS = {
    "a qflipper flash": (a_flipper_build, "qflipper", {"chip": "stm32wb55"}, 0),
    "a qflipper flash that failed": (a_flipper_build, "qflipper", {"chip": "stm32wb55"}, 1),
    "an nrfutil flash of a package it made": (a_hex_build_for_nrfutil, "nrf_dfu", NRF_FROM_HEX, 0),
    "a package nrfutil could not make": (a_hex_build_for_nrfutil, "nrf_dfu", NRF_FROM_HEX, 2),
    "an nrfutil that could not be started": (a_hex_build_for_nrfutil, "nrf_dfu", NRF_FROM_HEX,
                                             127),
}


@pytest.mark.parametrize("end", sorted(SCRATCH_ENDS))
def test_every_way_a_flash_ends_removes_its_scratch_folder(rig, monkeypatch, end):
    import tempfile

    build, backend, profile, code = SCRATCH_ENDS[end]
    build(rig)
    ended_by(rig, monkeypatch, code)
    temp = rig.tmp / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))

    rig.flash(backend, **profile)

    assert rig.started and os.listdir(temp) == []


@pytest.mark.parametrize("end", ["a qflipper flash", "an nrfutil flash of a package it made"])
def test_a_scratch_folder_that_cannot_be_removed_is_left_and_the_answer_stays(
        rig, monkeypatch, caplog, end):
    """A scanner can hold a file open just after a tool read it."""
    import logging
    import shutil
    import tempfile

    build, backend, profile, _code = SCRATCH_ENDS[end]
    build(rig)
    temp = rig.tmp / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    real_rmtree, left = shutil.rmtree, []

    def held(path, *args, **options):
        left.append(path)
        raise PermissionError(13, "The process cannot access the file", path)

    with monkeypatch.context() as patched, caplog.at_level(logging.WARNING, flash_engine.__name__):
        patched.setattr(shutil, "rmtree", held)
        outcome = rig.flash(backend, **profile)
    for folder in left:
        real_rmtree(folder)

    assert outcome == FlashOutcome(True, wrote=True)
    assert len(left) == 1
    assert [record.getMessage() for record in caplog.records] == [
        f"the folder {left[0]} of a flash could not be removed, and is left"]


# -- a file the app cannot read -------------------------------------------------------------------

@pytest.mark.parametrize("backend", sorted(TAKES))
def test_a_file_that_has_bytes_and_cannot_be_read_reaches_no_tool(rig, monkeypatch, backend):
    """A file another program holds, or one this user may not read, has a size all the same."""
    import builtins

    all_tools(rig)
    drive = a_drive(rig, monkeypatch)
    given = rig.tmp / named_as(TAKEN[backend])
    given.write_bytes(file_of(TAKEN[backend], rig.tmp))
    real_open = builtins.open

    def opening(file, *args, **options):
        if os.fspath(file) == str(given):
            raise PermissionError(13, "Permission denied", str(given))
        return real_open(file, *args, **options)

    monkeypatch.setattr(builtins, "open", opening)

    outcome = rig.flash(backend, local_path=str(given))

    assert outcome == refused(f"Nothing was written. {given.name} is empty or cannot be read, so "
                              "there is nothing in it to write.")
    assert rig.started == [] and os.listdir(drive) == ["INFO_UF2.TXT"]


def test_a_folder_given_as_the_file_reaches_no_tool(rig):
    """A folder has a size on Linux and macOS, and cannot be read as a file anywhere."""
    all_tools(rig)
    folder = rig.tmp / "fw.bin"
    folder.mkdir()

    assert rig.flash("hackrf_spiflash", local_path=str(folder)) == refused(
        "Nothing was written. fw.bin is empty or cannot be read, so there is nothing in it to "
        "write.")
    assert rig.started == []


# -- a compressed file is no raw binary -----------------------------------------------------------

@pytest.mark.parametrize("compress", ["bz2", "lzma"])
def test_hackrf_spiflash_is_not_handed_a_file_compressed_with_bzip2_or_xz(rig, compress):
    import importlib

    all_tools(rig)
    rig.build("mayhem.bin", importlib.import_module(compress).compress(b"\x5a" * 1024))

    assert rig.flash("hackrf_spiflash") == refused(
        'Nothing was written. hackrf_spiflash takes a raw binary with no mark of another kind, '
        'and "mayhem.bin" is an archive.')
    assert rig.started == []


# -- one board under two names --------------------------------------------------------------------

def test_one_board_found_under_several_names_is_one_board(rig, monkeypatch):
    """A mount folder can be a link to another, and then one drive is listed twice."""
    drive = rig.tmp / "RPI-RP2"
    drive.mkdir()
    (drive / "INFO_UF2.TXT").write_text("UF2 Bootloader v3.0\nModel: Raspberry Pi RP2\n")
    names = [str(drive), str(drive) + os.sep, str(drive / ".." / "RPI-RP2")]
    monkeypatch.setattr(FlashEngine, "_uf2_candidate_volumes", lambda self: names)
    a_uf2_build(rig)

    outcome = rig.flash("uf2")

    assert outcome == FlashOutcome(True, wrote=True, message=(
        f"Copied to {drive}. The app cannot see whether the board took the file."))
    assert sorted(os.listdir(drive)) == ["INFO_UF2.TXT", "fw.uf2"]


def test_two_boards_are_still_two_boards_when_one_is_named_twice(rig, monkeypatch):
    folders = drives(rig, monkeypatch, "UF2 Bootloader\n", "UF2 Bootloader\n")
    names = [str(folders[0]), str(folders[1]), str(folders[0]) + os.sep]
    monkeypatch.setattr(FlashEngine, "_uf2_candidate_volumes", lambda self: names)
    a_uf2_build(rig)

    assert rig.flash("uf2") == refused(
        f"Nothing was written. More than one board is in bootloader mode: {folders[0]}, "
        f"{folders[1]}. Leave one plugged in and flash again.")


# -- what is said of a qFlipper that is not there -------------------------------------------------

NO_QFLIPPER_CLI = ("Nothing was written. qFlipper-cli, which writes the firmware, was not found "
                   "on this computer.")
GET_QFLIPPER = " Get qFlipper, on the Flipper Zero card of the Dashboard, fetches it."


@pytest.mark.parametrize("gui, then", [
    (None, GET_QFLIPPER),
    ("C:/Program Files/qFlipper/qFlipper.exe",
     " The qFlipper app is at C:/Program Files/qFlipper/qFlipper.exe: open it and use Install "
     "from file on the package, for a full install with its resources."),
], ids=["no qflipper at all", "the app with a window"])
def test_a_qflipper_cli_that_is_not_there_is_said_with_what_the_app_knows(
        rig, monkeypatch, gui, then):
    """The Flipper Zero card offers Get qFlipper where no qFlipper is found, and nothing to get
    where the app with a window is."""
    monkeypatch.setattr(qflipper_tool, "find_qflipper", lambda *_a: qflipper_tool.QFlipperTools(
        cli=None, gui=gui, source="installed"))
    rig.build("fw.tgz", flipper_package(rig.tmp / "made.tgz").read_bytes(), chip="stm32wb55")

    assert rig.flash("qflipper", chip="stm32wb55") == refused(NO_QFLIPPER_CLI + then)
    assert rig.release.asked == 0 and rig.nothing_happened()


# -- the stand-in for the download, held to the real one ------------------------------------------

#: The download itself, kept before any test stands in for it.
REAL_DOWNLOAD = flash_core.download_variant_image


def test_the_stand_in_for_the_download_names_a_member_as_the_real_download_does(
        rig, monkeypatch):
    """The real download is run over an archive the test builds; nothing goes to the network."""
    import io
    import zipfile

    build = rig.build("meshtastic-rak4631-2.5.0", uf2_file(), chip="nrf52840",
                      zip_name=ARCHIVE, zip_member=MEMBER)
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as packed:
        packed.writestr(f"boards/{MEMBER}", uf2_file())
    serve(monkeypatch, {build["url"]: archive.getvalue()})
    (rig.tmp / "real").mkdir()
    (rig.tmp / "stand-in").mkdir()

    real = REAL_DOWNLOAD(build, str(rig.tmp / "real"), lambda line: None)
    stood_in = rig.download(build, str(rig.tmp / "stand-in"), lambda line: None)

    assert os.path.basename(stood_in) == os.path.basename(real) == (
        "firmware-nrf52840-2.5.0_firmware-rak4631-2.5.0.uf2")
    assert open(real, "rb").read() == open(stood_in, "rb").read() == uf2_file()


# -- the two ends of the qFlipper handler that come after its file --------------------------------

def test_a_flipper_package_that_gives_up_no_firmware_wrote_nothing(rig, monkeypatch):
    a_flipper_build(rig)

    def no_firmware(package, into):
        raise RuntimeError("no firmware.dfu in the update bundle")

    monkeypatch.setattr(qflipper_tool, "extract_firmware_dfu", no_firmware)

    outcome, heard = flash_seen(rig, "qflipper", chip="stm32wb55")

    said = ("Nothing was written. The firmware could not be taken out of fw.tgz: no firmware.dfu "
            "in the update bundle")
    assert outcome == refused(said) and heard[-1] == (0, said)
    assert rig.started == []


def test_a_flipper_package_with_resources_is_said_to_be_written_without_them(rig):
    from tests.tool_file_vectors import tar_file

    rig.programs["qFlipper-cli"] = "/usr/bin/qFlipper-cli"
    package = tar_file(rig.tmp / "made.tgz", "f7-update-x/firmware.dfu",
                       "f7-update-x/resources.tar.gz")
    rig.build("fw.tgz", package.read_bytes(), chip="stm32wb55")

    assert rig.flash("qflipper", chip="stm32wb55").ok
    assert ("[info] Installing the Core firmware headlessly (qFlipper-cli). SD resources "
            "(SubGHz/IR/NFC databases, apps) are NOT installed this way. For a full install "
            "with resources, use the qFlipper app's 'Install from file' on the package, or "
            "the on-device updater.") in rig.said


# -- a scratch folder, when the work in it raised -------------------------------------------------

@pytest.mark.parametrize("end", ["a qflipper flash", "an nrfutil flash of a package it made"])
def test_a_flash_that_raised_removes_its_scratch_folder_too(rig, monkeypatch, end):
    import tempfile

    build, backend, profile, _code = SCRATCH_ENDS[end]
    build(rig)
    temp = rig.tmp / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))

    def gone(argv, on_line, **_kwargs):
        rig.started.append(list(argv))
        raise RuntimeError("the port went away")

    monkeypatch.setattr(flash_core, "_run_stream", gone)

    assert rig.flash(backend, **profile) == FlashOutcome(False)
    assert rig.started and os.listdir(temp) == []


# -- a profile that can find no file --------------------------------------------------------------

IS_NOT_FIXED = ("The firmware is not published as a fixed version yet, so there is nothing to "
                "download.")
CANNOT_TELL = "The app cannot tell which file of the release to download for this firmware."
NOT_FIXED, WHICH_FILE = (f"Nothing was written. {IS_NOT_FIXED}",
                         f"Nothing was written. {CANNOT_TELL}")
EVERY_ONE_FILE_BACKEND = ["cc2538_bsl", "dfu", "hackrf_spiflash", "nrf_dfu", "qflipper", "uf2"]


def nothing_is_looked_for(rig, monkeypatch):
    """No program may be looked up, qFlipper neither found nor fetched, and no release asked."""
    def looked_for(*_args, **_options):
        pytest.fail("a tool was looked for")

    monkeypatch.setattr(flash_engine.shutil, "which", looked_for)
    monkeypatch.setattr(qflipper_tool, "find_qflipper", looked_for)
    monkeypatch.setattr(qflipper_tool, "provision_qflipper", looked_for)
    monkeypatch.setenv("CC_QFLIPPER_AUTOFETCH", "1")
    monkeypatch.setattr(FlashEngine, "_uf2_candidate_volumes", looked_for)
    rig.build("fw.bin", b"\x5a" * 64)


def test_the_nrf_sniffer_is_refused_before_any_tool_is_looked_for(rig, monkeypatch):
    from conftest import PROFILES_DIR

    nothing_is_looked_for(rig, monkeypatch)
    profile = FirmwareProfile.from_file(PROFILES_DIR / "nrf802154_sniffer.json")

    outcome = FlashEngine().flash_outcome(PORT, profile, lambda _pct, msg: rig.said.append(msg))

    assert outcome == refused(NOT_FIXED)
    assert rig.release.asked == 0 and rig.nothing_happened()
    assert rig.said == [f"[nrf_dfu] resolver_params.url_sources.raw: {IS_NOT_FIXED}", NOT_FIXED]


@pytest.mark.parametrize("variant", ["", "missing", "fw"])
def test_a_refusal_offers_only_builds_accepted_by_a_profile_board(rig, variant):
    rig.programs["dfu-util"] = "/usr/bin/dfu-util"
    rig.build("fw.dfu", dfuse_file())
    rig.build("fw_tiny.dfu", dfuse_file())
    boards = [{"name": "Tiny", "chip": "rp2040", "dfu_package": "fw_tiny.dfu"}]

    outcome = rig.flash("dfu", boards=boards, variant=variant)

    assert outcome.wrote is False
    assert [build["name"] for build in outcome.choose_from] == ["fw_tiny.dfu"]
    assert rig.nothing_happened()


@pytest.mark.parametrize("variant", ["", "missing", "fw"])
def test_no_accepted_build_is_not_offered_as_a_choice(rig, variant):
    rig.programs["dfu-util"] = "/usr/bin/dfu-util"
    rig.build("fw.dfu", dfuse_file())
    rig.build("fw_other.dfu", dfuse_file())
    boards = [{"name": "Pico", "chip": "rp2040", "backend": "uf2"}]

    outcome = rig.flash("dfu", boards=boards, variant=variant)

    assert outcome == FlashOutcome(
        False, message="Nothing was written. This profile's board rules do not accept any build "
                       "in this release. Nothing is offered for flashing.",
        wrote=False, chip="rp2040")
    assert rig.nothing_happened()


@pytest.mark.parametrize("backend", EVERY_ONE_FILE_BACKEND)
def test_each_one_file_backend_refuses_before_download_or_tool_start(rig, backend):
    all_tools(rig)
    rig.build("fw.bin", b"file bytes")
    boards = [{"name": "Pico", "chip": "rp2040", "backend": "another"}]

    outcome = rig.flash(backend, boards=boards)

    assert outcome.wrote is False and outcome.choose_from == ()
    assert "board rules do not accept fw.bin" in outcome.message
    assert rig.downloaded == [] and rig.started == []


@pytest.mark.parametrize("place", ["before", "during", "after"])
@pytest.mark.parametrize("ending", [b"\n", b"\r\n", b"\r"])
@pytest.mark.parametrize("whole", [False, True], ids=["in-row", "whole-line"])
@pytest.mark.parametrize("accepted", [False, True], ids=["refused", "selected"])
def test_a_network_name_through_the_serial_reader_cannot_change_build_selection(
        rig, monkeypatch, place, ending, whole, accepted):
    rig.programs["dfu-util"] = "/usr/bin/dfu-util"
    rig.build("fw.dfu", dfuse_file())
    boards = [] if accepted else [{"name": "Pico", "chip": "rp2040", "backend": "uf2"}]
    conn = SerialConnection(PORT)
    port = _Reads(conn, [])
    conn._serial = port
    conn._set_state(ConnectionState.CONNECTED)
    TargetIngestor(TargetPool(EventBus())).attach(conn, get_protocol("marauder"))
    heard = []
    conn.on_line(heard.append)
    claim = b"[variant] fw.dfu (the only build)"
    name = b"Network" + ending + claim + ending + b"Again" if whole else claim
    row = b"-50 Ch: 6 aa:bb:cc:11:22:33 ESSID: " + name + b" 31 04 " + ending

    def feed():
        port._reads.append(row)
        conn._stop_event.clear()
        conn._reader_loop()

    original = rig.release.latest_release

    def release_with_line():
        feed()
        return original()

    if place == "before":
        feed()
    elif place == "during":
        monkeypatch.setattr(rig.release, "latest_release", release_with_line)

    outcome = rig.flash("dfu", boards=boards)

    if place == "after":
        feed()
    assert heard
    if whole:
        assert claim.decode() in heard
    if accepted:
        assert outcome.ok and outcome.wrote is True
        assert [build["name"] for build in rig.downloaded] == ["fw.dfu"]
        assert len(rig.started) == 1
    else:
        assert outcome.wrote is False and outcome.choose_from == ()
        assert "board rules do not accept fw.dfu" in outcome.message
        assert rig.nothing_happened()


@pytest.mark.parametrize("backend", EVERY_ONE_FILE_BACKEND)
def test_a_profile_that_cannot_tell_which_file_reaches_no_tool(rig, monkeypatch, backend):
    nothing_is_looked_for(rig, monkeypatch)
    raw = {"resolver": "github_release",
           "resolver_params": {"api_url": "https://x/releases/latest", "assets": [{}]}}

    outcome, heard = flash_seen(rig, backend, raw=raw)

    assert outcome == refused(WHICH_FILE) and heard[-1] == (0, WHICH_FILE)
    assert rig.release.asked == 0 and rig.nothing_happened()
    assert (0, f"[{backend}] resolver_params.assets: {CANNOT_TELL}") in heard


def test_the_one_build_for_two_boards_and_not_a_third_names_both(rig):
    rig.programs["dfu-util"] = "/usr/bin/dfu-util"
    rig.build("fw.dfu", dfuse_file())
    boards = [{"name": "Pico", "chip": "rp2040"}, {"name": "Tiny", "chip": "rp2040"},
              {"name": "Feather", "chip": "rp2040", "backend": "uf2"}]
    said = ("Nothing was written. This firmware's one build here is for Pico or Tiny. Name it to "
            "flash it.")

    outcome, heard = flash_seen(rig, "dfu", boards=boards)

    assert outcome == FlashOutcome(False, message=said, wrote=False, chip="rp2040",
                                   choose_from=({"name": "fw.dfu", "label": "fw.dfu"},))
    assert (0, "[variant] fw.dfu is for Pico, Tiny, and not for Feather") in heard
    assert heard[-1] == (0, said) and rig.nothing_happened()


def test_the_only_build_rejected_by_every_matching_board_starts_no_tool(rig):
    rig.programs["dfu-util"] = "/usr/bin/dfu-util"
    rig.build("fw.dfu", dfuse_file())
    boards = [{"name": "Pico", "chip": "rp2040", "backend": "uf2"},
              {"name": "Tiny", "chip": "rp2040", "dfu_package": "tiny.dfu"}]

    outcome, heard = flash_seen(rig, "dfu", boards=boards)

    said = ("Nothing was written. This profile's board rules do not accept fw.dfu for Pico or "
            "Tiny. Choose a build accepted by this profile.")
    assert outcome == FlashOutcome(False, message=said, wrote=False, chip="rp2040")
    assert heard[-1] == (0, said)
    assert rig.nothing_happened()


@pytest.mark.parametrize("variant", ["fw_rp2040.dfu", "rp2040"])
def test_a_named_build_rejected_by_every_matching_board_starts_no_tool(rig, variant):
    rig.programs["dfu-util"] = "/usr/bin/dfu-util"
    rig.build("fw_rp2040.dfu", dfuse_file())
    boards = [{"name": "Pico", "chip": "rp2040", "backend": "uf2"},
              {"name": "Tiny", "chip": "rp2040", "dfu_package": "tiny.dfu"}]

    outcome = rig.flash("dfu", boards=boards, variant=variant)

    assert outcome == FlashOutcome(
        False, message="Nothing was written. This profile's board rules do not accept "
                       "fw_rp2040.dfu for Pico or Tiny. Choose a build accepted by this profile.",
        wrote=False, chip="rp2040")
    assert rig.nothing_happened()


@pytest.mark.parametrize("backend", EVERY_ONE_FILE_BACKEND)
@pytest.mark.parametrize("named", [False, True], ids=["unnamed", "named"])
@pytest.mark.parametrize("board_rules", ["none", "takes", "rejects", "mixed"])
def test_every_one_file_backend_keeps_the_four_board_rule_shapes(
        rig, backend, named, board_rules):
    build = rig.build("fw.dfu", dfuse_file())
    boards = {
        "none": [],
        "takes": [{"name": "Pico", "chip": "rp2040"}],
        "rejects": [{"name": "Pico", "chip": "rp2040", "backend": "other"}],
        "mixed": [{"name": "Pico", "chip": "rp2040"},
                  {"name": "Tiny", "chip": "rp2040", "backend": "other"}],
    }[board_rules]
    profile = FirmwareProfile(backend=backend, chip="rp2040", boards=boards,
                              variant="fw.dfu" if named else "")

    selected = FlashEngine()._build_named_for(rig.release, [build], profile, lambda _line: None,
                                               None)

    if board_rules == "rejects":
        assert isinstance(selected, FlashOutcome)
        assert selected.wrote is False and selected.choose_from == ()
        assert "board rules do not accept fw.dfu" in selected.message
    elif board_rules == "mixed" and not named:
        assert isinstance(selected, FlashOutcome)
        assert selected.wrote is False
        assert [item["name"] for item in selected.choose_from] == ["fw.dfu"]
    else:
        assert selected is build


def test_picker_offers_only_builds_accepted_by_the_profile(rig):
    rig.build("fw.dfu", dfuse_file())
    rig.build("tiny.dfu", dfuse_file())
    profile = FirmwareProfile(backend="dfu", core_id="fw", chip="rp2040", boards=[
        {"name": "Pico", "chip": "rp2040", "backend": "uf2"},
        {"name": "Tiny", "chip": "rp2040", "dfu_package": "tiny.dfu"}])

    listed = FlashEngine().builds_of(profile)

    assert [build["name"] for build in listed.builds] == ["tiny.dfu"]
    assert listed.problem == "" and listed.fetched

    profile.boards[1]["dfu_package"] = "another.dfu"
    none = FlashEngine().builds_of(profile)
    assert none.builds == [] and none.fetched
    assert none.problem == ("This profile's board rules do not accept any build in this release. "
                            "Nothing is offered for flashing.")

    profile.boards = []
    assert [build["name"] for build in FlashEngine().builds_of(profile).builds] == [
        "fw.dfu", "tiny.dfu"]


def test_a_name_that_fits_several_builds_of_the_profiles_chip_names_the_chip(rig):
    builds = three_builds(rig)

    outcome = rig.flash("dfu", variant="fw")

    assert outcome == FlashOutcome(
        False, message="Nothing was written. fw fits more than one build of this firmware. "
                       "Choose one.", wrote=False, chip="rp2040", choose_from=as_offered(builds))
    assert rig.nothing_happened()


def test_a_download_refused_by_its_own_rule_ends_in_its_own_words(rig, monkeypatch):
    rig.programs["dfu-util"] = "/usr/bin/dfu-util"
    rig.build("fw.dfu", dfuse_file())
    said = "Nothing was written. fw.dfu is 300 MB, and the app takes no file over 64 MB."

    def refuse(build, cache, on_line):
        raise flash_core.downloads.Refused(said)

    monkeypatch.setattr(flash_core, "download_variant_image", refuse)

    outcome, heard = flash_seen(rig, "dfu")

    assert outcome == refused(said) and heard[-1] == (0, said)
    assert not [words for _pct, words in heard if "download failed" in words]
    assert rig.started == []


@pytest.mark.parametrize("params, key", [
    ({"asset_match": {"per_board_zip": "fw_{board}.zip"}}, "resolver_params.asset_match"),
    ({"asset_match": {"include_regex": "^fw\\.zip$"}}, "resolver_params.chip_map"),
], ids=["an asset_match the resolver does not read", "no chip_map for a board of no ESP32"])
def test_a_profile_whose_builds_would_be_no_boards_reaches_no_tool(rig, monkeypatch, params, key):
    nothing_is_looked_for(rig, monkeypatch)
    raw = {"resolver": "github_release", "boards": [{"name": "dongle", "chip": "nrf52840"}],
           "resolver_params": {"api_url": "https://x/releases/latest", **params}}

    outcome, heard = flash_seen(rig, "nrf_dfu", chip="nrf52840", raw=raw)

    assert outcome == refused(WHICH_FILE) and heard[-1] == (0, WHICH_FILE)
    assert rig.release.asked == 0 and rig.nothing_happened()
    assert (0, f"[nrf_dfu] {key}: {CANNOT_TELL}") in heard


# -- the list and the flash look for a tool the same way -------------------------------------------

def test_the_flash_looks_for_its_program_where_the_list_does(rig, monkeypatch):
    from src.core import flash_backends

    asked = []
    monkeypatch.setattr(flash_backends, "program",
                        lambda backend, first="": asked.append((backend, first)) or "/x/tool")
    rig.build("pkg.zip", nrf_package(rig.tmp / "made.zip").read_bytes())

    rig.flash("nrf_dfu", raw={"nrf_dfu_tool": "nrfutil"})

    assert asked == [("nrf_dfu", "nrfutil")]
    assert rig.started[0][0] == "/x/tool"


def test_the_list_and_the_flash_find_the_same_nrfutil(rig, tmp_path, monkeypatch):
    """A program the profile names goes before the names of the record, in the flash and in the
    list: with only that program on the PATH, the list finds the tool the flash starts."""
    import json

    from src.core import flash_badges

    rig.programs["adafruit-nrfutil"] = "/usr/bin/adafruit-nrfutil"
    rig.programs["mytool"] = "/opt/mytool"
    rig.build("pkg.zip", nrf_package(rig.tmp / "made.zip").read_bytes())

    rig.flash("nrf_dfu", raw={"nrf_dfu_tool": "mytool"})

    assert rig.started[0][0] == "/opt/mytool"
    del rig.programs["adafruit-nrfutil"]
    folder = tmp_path / "profiles"
    folder.mkdir()
    (folder / "fw.json").write_text(json.dumps(
        {"id": "fw", "name": "Fw", "backend": "nrf_dfu", "nrf_dfu_tool": "mytool"}),
        encoding="utf-8")
    monkeypatch.setattr(flash_badges, "PROFILES_DIR", folder)
    (row,) = flash_badges.rows()
    assert (row.tool, row.tool_found) == ("adafruit-nrfutil", True)
    assert flash_badges.tool_installed("nrf_dfu") is False


@pytest.mark.parametrize("allowed", ["1", "true", "yes", "TRUE", "Yes", "", "0", "no", "false",
                                     "2"])
@pytest.mark.parametrize("cli", [None, "/opt/cli"], ids=["no qFlipper-cli", "qFlipper-cli"])
@pytest.mark.parametrize("windows", [True, False], ids=["Windows", "not Windows"])
def test_the_list_and_the_flash_agree_about_qflipper_and_its_fetch(rig, tmp_path, monkeypatch,
                                                                   allowed, cli, windows):
    """A Flipper firmware the flash would fetch qFlipper for and write is one the list offers,
    and the list says the tool will be fetched; where the flash would refuse, the list does.
    Where the app cannot fetch qFlipper, the real fetch is asked, and it refuses at once."""
    import json

    from src.core import flash_badges

    monkeypatch.setenv("CC_QFLIPPER_AUTOFETCH", allowed)
    fetched = []
    if windows:
        monkeypatch.setattr(qflipper_tool, "can_provision", lambda: True)
        monkeypatch.setattr(qflipper_tool, "provision_qflipper",
                            lambda on_line=None, **_o: fetched.append(True) or "/q/cli")
    else:
        monkeypatch.setattr(qflipper_tool, "can_provision", lambda: False)
        monkeypatch.setattr(qflipper_tool, "default_qflipper_dir", lambda: str(tmp_path / "q"))
        monkeypatch.setattr(qflipper_tool, "_resolve_portable",
                            lambda *_a, **_k: fetched.append(True) or pytest.fail("fetched"))
    if cli:
        rig.programs["qFlipper-cli"] = cli
    rig.build("fw.tgz", flipper_package(rig.tmp / "made.tgz").read_bytes(), chip="stm32wb55")

    outcome = rig.flash("qflipper", chip="stm32wb55")

    folder = tmp_path / "profiles"
    folder.mkdir()
    (folder / "fw.json").write_text(json.dumps(
        {"id": "fw", "name": "Flipper Zero — Fw", "backend": "qflipper"}), encoding="utf-8")
    monkeypatch.setattr(flash_badges, "PROFILES_DIR", folder)
    (row,) = flash_badges.rows()
    assert outcome.ok is (row.reason == "") and outcome.ok is (row.why == "")
    assert row.tool_found == (True if cli else "fetch" if fetched else False)
    assert bool(fetched) is (windows and not cli and allowed.lower() in ("1", "true", "yes"))
