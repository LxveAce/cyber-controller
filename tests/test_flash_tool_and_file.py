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
