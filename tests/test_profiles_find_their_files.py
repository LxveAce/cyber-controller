"""The profiles of the tools that are not esptool, each over its release as it was read.

The release is one of ``tests/recorded_releases.py``, served in the place of GitHub. The resolver
and the download are the real ones, into the store of the suite's throwaway home. The tools are
stood in for at ``shutil.which`` and ``flash_core._run_stream``: a stand-in prints no line and
gives 0, since no tool's lines were read. Every file is built by the test. No board, no drive and
no network.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

import conftest
import pytest
from conftest import PROFILES_DIR

from src.core import downloads, flash_core, flash_engine, profile_loader
from src.core.flash_engine import FirmwareProfile, FlashEngine, FlashOutcome
from tests.github_stand_in import serve
from tests.recorded_releases import served
from tests.tool_file_vectors import INTEL_HEX

PORT = "NO-SUCH-PORT-FOR-A-TEST"
FOUND = {"cc2538-bsl": "/usr/bin/cc2538-bsl", "hackrf_spiflash": "/usr/bin/hackrf_spiflash",
         "adafruit-nrfutil": "/usr/bin/adafruit-nrfutil"}


@pytest.fixture(autouse=True)
def an_empty_store():
    folder = Path(downloads.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder, ignore_errors=True)
    flash_core._downloaded_paths.clear()


class Tools:
    """The tools that are there, and each start of one with the bytes of each file it was
    handed, read while it runs."""

    def __init__(self, monkeypatch):
        self.started: list = []
        monkeypatch.setattr(flash_engine.shutil, "which", FOUND.get)
        monkeypatch.setattr(flash_core, "_run_stream", self.run)

    def run(self, argv, on_line, *, result=False):
        handed = {word: Path(word).read_bytes() for word in argv[1:] if os.path.isfile(word)}
        self.started.append((list(argv), handed))
        return 0


@pytest.fixture
def tools(monkeypatch):
    return Tools(monkeypatch)


def builds(monkeypatch, pid: str) -> list:
    """The builds the profile's resolver finds in its release."""
    serve(monkeypatch, served(pid, {}))
    _tag, found = flash_core.get_profile(profile_loader.core_id_for(pid)).latest_release()
    return found


def flash(pid: str, variant: str = "") -> FlashOutcome:
    profile = FirmwareProfile.from_file(PROFILES_DIR / f"{pid}.json")
    profile.variant = variant
    return FlashEngine().flash_outcome(PORT, profile, lambda _pct, _msg: None)


def choose_one_of(count: int) -> str:
    return (f"Nothing was written yet. This firmware has {count} builds. Choose the one for your "
            "board and press Flash again.")


# -- Sniffle --------------------------------------------------------------------------------------

#: The eight files of Sniffle's table, each with its chip, and not the three _1M ones.
SNIFFLE = {"sniffle_cc1352p1_cc2652p1.hex": "cc2652p1", "sniffle_cc1352p7.hex": "cc1352p7",
           "sniffle_cc1352r1.hex": "cc1352r1", "sniffle_cc1354p10.hex": "cc1354p10",
           "sniffle_cc2651p3.hex": "cc2651p3", "sniffle_cc2652r1.hex": "cc2652r1",
           "sniffle_cc2652r7.hex": "cc2652r7", "sniffle_cc2652rb.hex": "cc2652rb"}


def test_sniffle_finds_the_eight_builds_of_its_table_each_with_its_chip(monkeypatch):
    assert {build["name"]: build["chip"] for build in builds(monkeypatch, "sniffle")} == SNIFFLE


def test_sniffle_with_no_build_named_asks_for_one_of_the_eight(monkeypatch, tools):
    serve(monkeypatch, served("sniffle", {}))

    outcome = flash("sniffle")

    assert outcome.wrote is False and outcome.message == choose_one_of(8)
    assert sorted(build["name"] for build in outcome.choose_from) == sorted(SNIFFLE)
    assert tools.started == []


def test_a_sniffle_build_that_is_named_reaches_cc2538_bsl_with_its_file(monkeypatch, tools):
    serve(monkeypatch, served("sniffle", {"sniffle_cc1352p7.hex": INTEL_HEX}))

    outcome = flash("sniffle", "sniffle_cc1352p7.hex")

    assert outcome == FlashOutcome(True, wrote=True)
    [(argv, handed)] = tools.started
    assert argv[:5] == ["/usr/bin/cc2538-bsl", "-p", PORT, "--bootloader-sonoff-usb", "-ewv"]
    assert os.path.basename(argv[5]) == "sniffle_cc1352p7.hex"
    assert handed == {argv[5]: INTEL_HEX}


# -- CatSniffer -----------------------------------------------------------------------------------

CATSNIFFER = "sniffer_fw_Catsniffer_v3.x.hex"


def test_catsniffer_finds_the_one_sniffer_build_of_its_radio(monkeypatch):
    assert [(build["name"], build["chip"]) for build in builds(monkeypatch, "catsniffer")] == [
        (CATSNIFFER, "cc1352p7")]


def test_catsniffer_whose_boards_have_two_chips_takes_its_one_build(monkeypatch, tools):
    """Its radio and its USB bridge are two chips, so the profile names none. Its trigger is
    the bridge's, which sends cc2538-bsl no option of a trigger."""
    assert FirmwareProfile.from_file(PROFILES_DIR / "catsniffer.json").chip == "auto"
    serve(monkeypatch, served("catsniffer", {CATSNIFFER: INTEL_HEX}))

    assert flash("catsniffer") == FlashOutcome(True, wrote=True)
    [(argv, handed)] = tools.started
    assert argv[:4] == ["/usr/bin/cc2538-bsl", "-p", PORT, "-ewv"]
    assert os.path.basename(argv[4]) == CATSNIFFER and handed == {argv[4]: INTEL_HEX}


# -- Z-Stack --------------------------------------------------------------------------------------

ZSTACK = {"CC1352P2_CC2652P_launchpad_coordinator_20250321.zip": "cc2652p",
          "CC1352P2_CC2652P_other_coordinator_20250321.zip": "cc2652p",
          "CC1352P7_coordinator_20250321.zip": "cc1352p7",
          "CC2652R7_coordinator_20250321.zip": "cc2652r7",
          "CC2652RB_coordinator_20250321.zip": "cc2652rb",
          "CC2652R_coordinator_20250321.zip": "cc2652r"}
R7 = "CC2652R7_coordinator_20250321.zip"


def archive_of(members: dict) -> bytes:
    import io
    import zipfile

    made = io.BytesIO()
    with zipfile.ZipFile(made, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return made.getvalue()


def test_z_stack_finds_the_six_coordinator_zips_each_with_its_chip_by_its_name(monkeypatch):
    found = builds(monkeypatch, "zstack_coordinator")

    assert {build["name"]: build["chip"] for build in found} == ZSTACK
    assert {build["zip_member_ending"] for build in found} == {".hex"}


def test_a_z_stack_build_reaches_cc2538_bsl_with_the_one_hex_of_its_zip(monkeypatch, tools):
    zipped = archive_of({"CC2652R7_coordinator_20250321.hex": INTEL_HEX, "readme.txt": b"x"})
    serve(monkeypatch, served("zstack_coordinator", {R7: zipped}))

    outcome = flash("zstack_coordinator", R7)

    assert outcome == FlashOutcome(True, wrote=True)
    [(argv, handed)] = tools.started
    assert argv[:5] == ["/usr/bin/cc2538-bsl", "-p", PORT, "--bootloader-sonoff-usb", "-ewv"]
    assert os.path.basename(argv[5]) == (
        "CC2652R7_coordinator_20250321_CC2652R7_coordinator_20250321.hex")
    assert handed == {argv[5]: INTEL_HEX}


R = "CC2652R_coordinator_20250321.zip"
#: A second Intel HEX file, so that two builds' files can be told apart.
OTHER_HEX = b":0400000001020304F2\r\n:00000001FF\r\n"


def test_z_stack_named_by_a_chip_hands_cc2538_bsl_the_hex_of_that_chip(monkeypatch, tools):
    """The release lists the R7 zip before the R zip, and "CC2652R" begins both names."""
    serve(monkeypatch, served("zstack_coordinator", {R7: archive_of({"r7.hex": INTEL_HEX}),
                                                     R: archive_of({"r.hex": OTHER_HEX})}))

    assert flash("zstack_coordinator", "CC2652R") == FlashOutcome(True, wrote=True)
    [(argv, handed)] = tools.started
    assert os.path.basename(argv[5]) == "CC2652R_coordinator_20250321_r.hex"
    assert handed == {argv[5]: OTHER_HEX}


@pytest.mark.parametrize("asked, fits", [
    ("cc2652p", ["CC1352P2_CC2652P_launchpad_coordinator_20250321.zip",
                 "CC1352P2_CC2652P_other_coordinator_20250321.zip"]),
    ("CC1352P2_CC2652P", ["CC1352P2_CC2652P_launchpad_coordinator_20250321.zip",
                          "CC1352P2_CC2652P_other_coordinator_20250321.zip"]),
    ("coordinator_20250321", list(ZSTACK)),
], ids=["a chip of two", "the start of two names", "a piece of every name"])
def test_a_name_that_fits_several_z_stack_builds_is_refused_with_them(
        monkeypatch, tools, asked, fits):
    serve(monkeypatch, served("zstack_coordinator", {}))

    outcome = flash("zstack_coordinator", asked)

    assert outcome == FlashOutcome(
        False, message=f"Nothing was written. {asked} fits more than one build of this "
                       "firmware. Choose one.",
        wrote=False, choose_from=tuple({"name": name, "label": name} for name in fits))
    assert tools.started == []


@pytest.mark.parametrize("members, said", [
    ({"readme.txt": b"x", "coordinator.HEX": INTEL_HEX, "hex/": b""},
     f"Nothing was written. {R7} holds no file that ends in .hex."),
    ({"a.hex": INTEL_HEX, "boards/b.hex": INTEL_HEX},
     f"Nothing was written. {R7} holds 2 files that end in .hex, and the app takes one."),
    ({"a.hex": INTEL_HEX, "b.hex": INTEL_HEX, "c.hex": INTEL_HEX},
     f"Nothing was written. {R7} holds 3 files that end in .hex, and the app takes one."),
], ids=["none", "two", "three"])
def test_a_z_stack_zip_without_one_hex_is_refused_before_cc2538_bsl(
        monkeypatch, tools, members, said):
    serve(monkeypatch, served("zstack_coordinator", {R7: archive_of(members)}))

    assert flash("zstack_coordinator", R7) == FlashOutcome(False, message=said, wrote=False)
    assert tools.started == []


def test_the_member_found_by_its_ending_is_kept_under_its_own_name_and_used_again(monkeypatch):
    zipped = archive_of({"boards/CC2652R7.hex": INTEL_HEX})
    build = {"name": R7, "url": "https://github.com/o/r/releases/download/v1/" + R7,
             "zip_member_ending": ".hex"}
    serve(monkeypatch, {build["url"]: zipped})
    said: list = []

    first = flash_core.download_variant_image(build, flash_core.cache_dir(), said.append)
    again = flash_core.download_variant_image(build, flash_core.cache_dir(), said.append)

    assert first == again
    assert os.path.basename(first) == "CC2652R7_coordinator_20250321_CC2652R7.hex"
    assert Path(first).read_bytes() == INTEL_HEX
    assert sum(line.startswith("[extract] CC2652R7.hex") for line in said) == 1
    assert any(line.startswith("[cache] reusing CC2652R7_coordinator") for line in said)


# -- Mayhem ---------------------------------------------------------------------------------------

MAYHEM = "FIRMWARE_mayhem_v2.4.0.zip"
#: The member of Mayhem's archive for each board's word, as the profile names it, and bytes of
#: no mark, as a raw binary has none.
MAYHEM_MEMBERS = {"hackrf": "firmware/firmware_hackrf.bin",
                  "portarf": "firmware/firmware_portarf.bin",
                  "hpro": "firmware/firmware_hpro.bin"}
MAYHEM_BYTES = {word: b"\x5a" * 1024 + word.encode() for word in MAYHEM_MEMBERS}


def mayhem_archive() -> bytes:
    return archive_of({**{MAYHEM_MEMBERS[word]: MAYHEM_BYTES[word] for word in MAYHEM_MEMBERS},
                       "firmware/hackrf_usb.dfu": b"\x5a" * 64})


def test_mayhem_finds_a_build_for_each_board_in_its_one_archive(monkeypatch):
    import hashlib

    zipped = mayhem_archive()
    serve(monkeypatch, served("mayhem", {MAYHEM: zipped}))
    _tag, found = flash_core.get_profile("mayhem").latest_release()

    assert [(build["name"], build["zip_name"], build["zip_member"]) for build in found] == [
        (f"FIRMWARE_mayhem_v2.4.0-{word}", MAYHEM, member)
        for word, member in MAYHEM_MEMBERS.items()]
    for build in found:
        assert build["chip"] == "lpc43xx" and build["label"] == build["name"]
        assert build["url"] == ("https://github.com/portapack-mayhem/mayhem-firmware/releases/"
                                f"download/v2.4.0/{MAYHEM}")
        assert (build["size"], build["digest"], build["updated_at"]) == (
            len(zipped), "sha256:" + hashlib.sha256(zipped).hexdigest(), "2026-03-24T09:54:49Z")


def test_mayhem_with_no_build_named_asks_for_one_of_the_three(monkeypatch, tools):
    serve(monkeypatch, served("mayhem", {}))

    outcome = flash("mayhem")

    assert outcome.wrote is False and outcome.message == (
        "Nothing was written yet. This firmware has 3 builds for LPC43XX. Choose the one for "
        "your board and press Flash again.")
    assert [build["name"] for build in outcome.choose_from] == [
        f"FIRMWARE_mayhem_v2.4.0-{word}" for word in MAYHEM_MEMBERS]
    assert tools.started == []


def test_a_file_that_is_no_zip_stays_one_build_beside_an_archive_with_a_build_for_each_board(
        monkeypatch):
    from tests.github_stand_in import asset

    profile = {"id": "fw", "resolver": "github_release", "resolver_params": {
        "api_url": "https://api.github.com/repos/someone/firmware/releases/latest",
        "asset_match": {"include_suffixes": [".bin", ".zip"]},
        "chip_map": {"strategy": "fixed", "chip": "lpc43xx"},
        "emit": {"zip_member_map": {"one": "boards/one.bin", "two": "boards/two.bin"}}}}
    released = [asset("fw.bin", b"\x5a" * 64), asset("fw.zip", b"PK")]
    monkeypatch.setattr(flash_core, "_github_latest", lambda api_url: ("v1", released))

    _tag, found = flash_core._resolve_github(profile)

    assert [(build["name"], build.get("zip_name"), build.get("zip_member")) for build in found] == [
        ("fw.bin", None, None), ("fw-one", "fw.zip", "boards/one.bin"),
        ("fw-two", "fw.zip", "boards/two.bin")]


@pytest.mark.parametrize("word", list(MAYHEM_MEMBERS))
def test_each_mayhem_build_reaches_hackrf_spiflash_with_its_own_member(monkeypatch, tools, word):
    serve(monkeypatch, served("mayhem", {MAYHEM: mayhem_archive()}))

    outcome = flash("mayhem", word)

    assert outcome == FlashOutcome(True, wrote=True)
    [(argv, handed)] = tools.started
    assert argv[:3] == ["/usr/bin/hackrf_spiflash", "-R", "-w"]
    assert os.path.basename(argv[3]) == f"FIRMWARE_mayhem_v2.4.0_firmware_{word}.bin"
    assert handed == {argv[3]: MAYHEM_BYTES[word]}


# -- WHAD ButteRFly and RNode on the nRF52840 ------------------------------------------------------

RNODE_NRF = ("rnode_firmware_heltec_t114.zip", "rnode_firmware_rak4631.zip",
             "rnode_firmware_techo.zip")


def nrfutil_was_handed(tools, package: bytes) -> None:
    [(argv, handed)] = tools.started
    assert argv[:4] == ["/usr/bin/adafruit-nrfutil", "dfu", "serial", "-pkg"]
    assert argv[5:] == ["-p", PORT, "-b", "115200", "-fc", "0"]
    assert handed == {argv[4]: package}


def test_whad_butterfly_finds_its_package_for_the_nordic_dongle_alone(monkeypatch):
    found = builds(monkeypatch, "whad_butterfly")

    assert [(build["name"], build["chip"]) for build in found] == [
        ("butterfly-fwupgrade.zip", "nrf52840")]


@pytest.mark.parametrize("asked", ["butterfly-fwupgrade.zip", "fwupgrade"])
def test_whad_butterfly_named_hands_nrfutil_its_package(monkeypatch, tools, tmp_path, asked):
    from tests.tool_file_vectors import nrf_package

    package = nrf_package(tmp_path / "made.zip").read_bytes()
    serve(monkeypatch, served("whad_butterfly", {"butterfly-fwupgrade.zip": package}))

    assert flash("whad_butterfly", asked) == FlashOutcome(True, wrote=True)
    nrfutil_was_handed(tools, package)


def test_whad_butterfly_with_no_build_named_is_not_handed_to_the_mdk_dongle(monkeypatch, tools):
    """Its one build is the Nordic dongle's package. The MDK dongle, also nRF52840, takes
    another file with another tool."""
    serve(monkeypatch, served("whad_butterfly", {}))

    outcome = flash("whad_butterfly")

    assert outcome == FlashOutcome(
        False, message="Nothing was written. This firmware's one build here is for Nordic "
                       "nRF52840 Dongle (PCA10059). Name it to flash it.",
        wrote=False, chip="nrf52840",
        choose_from=({"name": "butterfly-fwupgrade.zip", "label": "butterfly-fwupgrade.zip"},))
    assert tools.started == []


def test_a_board_of_the_chip_with_another_file_or_another_tool_is_not_the_builds():
    profile = FirmwareProfile(backend="nrf_dfu", boards=[
        {"name": "names it", "chip": "nrf52840", "dfu_package": "fw.zip"},
        {"name": "names nothing", "chip": "nrf52840"},
        {"name": "another file", "chip": "nrf52840", "dfu_package": "other.zip"},
        {"name": "another uf2 file", "chip": "nrf52840", "uf2_asset": "fw.uf2"},
        {"name": "another tool", "chip": "nrf52840", "backend": "uf2"},
        {"name": "the same tool", "chip": "nrf52840", "backend": "nrf_dfu"},
        {"name": "another chip", "chip": "rp2040", "backend": "uf2"}])

    assert flash_engine._boards_of({"name": "fw.zip", "chip": "nrf52840"}, profile) == (
        ["names it", "names nothing", "the same tool"],
        ["another file", "another uf2 file", "another tool"])


def test_rnode_on_the_nrf52840_finds_the_three_packages_its_boards_name(monkeypatch):
    found = builds(monkeypatch, "rnode_nrf")

    assert sorted((build["name"], build["chip"]) for build in found) == [
        (name, "nrf52840") for name in RNODE_NRF]


def test_rnode_on_the_nrf52840_with_no_build_named_asks_for_one_of_the_three(monkeypatch, tools):
    serve(monkeypatch, served("rnode_nrf", {}))

    outcome = flash("rnode_nrf")

    assert outcome.wrote is False and outcome.message == (
        "Nothing was written yet. This firmware has 3 builds for NRF52840. Choose the one for "
        "your board and press Flash again.")
    assert sorted(build["name"] for build in outcome.choose_from) == list(RNODE_NRF)
    assert tools.started == []


def test_a_named_rnode_package_is_handed_to_nrfutil(monkeypatch, tools, tmp_path):
    from tests.tool_file_vectors import nrf_package

    package = nrf_package(tmp_path / "made.zip").read_bytes()
    serve(monkeypatch, served("rnode_nrf", {"rnode_firmware_rak4631.zip": package}))

    assert flash("rnode_nrf", "rak4631") == FlashOutcome(True, wrote=True)
    nrfutil_was_handed(tools, package)
    assert os.path.basename(tools.started[0][0][4]) == "rnode_firmware_rak4631.zip"


def test_the_z_stack_dongle_is_named_as_the_tool_that_flashes_it_names_it():
    """cc2538-bsl's README calls the CC2652P dongle "SONOFF Zigbee 3.0 USB Dongle Plus" and
    its model "ZBDongle-P"."""
    profile = profile_loader.load_rich(PROFILES_DIR / "zstack_coordinator.json")
    named = "SONOFF Zigbee 3.0 USB Dongle Plus (ZBDongle-P, CC2652P)"
    readme = (Path(conftest.__file__).resolve().parent.parent / "README.md").read_text("utf-8")

    assert profile["boards"][0]["name"] == named
    assert "ZBDongle-P" in profile["description"] and "ZBDongle-P" in readme
    for text in ((PROFILES_DIR / "zstack_coordinator.json").read_text("utf-8"), readme,
                 Path(flash_core.__file__).read_text("utf-8")):
        assert "ZBDongle-E" not in text


# -- each board of the six, with no build named ----------------------------------------------------

THE_SIX = ("sniffle", "zstack_coordinator", "catsniffer", "mayhem", "whad_butterfly", "rnode_nrf")


def every_file_of(pid: str) -> dict:
    """A file for each build of *pid*'s release that a board can be handed. Each Z-Stack zip
    holds one .hex named after the zip."""
    if pid == "sniffle":
        return dict.fromkeys(SNIFFLE, INTEL_HEX)
    if pid == "zstack_coordinator":
        return {name: archive_of({name.replace(".zip", ".hex"): INTEL_HEX}) for name in ZSTACK}
    if pid == "catsniffer":
        return {CATSNIFFER: INTEL_HEX}
    return {}


def refused_with(message: str, chip: str, *names) -> FlashOutcome:
    return FlashOutcome(False, message=message, wrote=False, chip=chip,
                        choose_from=tuple({"name": name, "label": name} for name in names))


ZBDONGLE_P = refused_with(
    "Nothing was written yet. This firmware has 2 builds for CC2652P. Choose the one for your "
    "board and press Flash again.", "",
    "CC1352P2_CC2652P_launchpad_coordinator_20250321.zip",
    "CC1352P2_CC2652P_other_coordinator_20250321.zip")
MAYHEM_BOARD = refused_with(
    "Nothing was written yet. This firmware has 3 builds for LPC43XX. Choose the one for your "
    "board and press Flash again.", "",
    *(f"FIRMWARE_mayhem_v2.4.0-{word}" for word in MAYHEM_MEMBERS))
BUTTERFLY_BOARD = refused_with(
    "Nothing was written. This firmware's one build here is for Nordic nRF52840 Dongle "
    "(PCA10059). Name it to flash it.", "nrf52840", "butterfly-fwupgrade.zip")
RNODE_BOARD = refused_with(
    "Nothing was written yet. This firmware has 3 builds for NRF52840. Choose the one for your "
    "board and press Flash again.", "", *RNODE_NRF)

#: Each board each of the six names, with the file it is handed when no build is named, or
#: the refusal it gets.
EACH_BOARD = [
    ("sniffle", "SONOFF CC2652P USB Dongle Plus (primary)", "sniffle_cc1352p1_cc2652p1.hex"),
    ("sniffle", "CatSniffer V3", "sniffle_cc1352p7.hex"),
    ("zstack_coordinator", "SONOFF Zigbee 3.0 USB Dongle Plus (ZBDongle-P, CC2652P)", ZBDONGLE_P),
    ("zstack_coordinator", "CC2652R7 dongle",
     "CC2652R7_coordinator_20250321_CC2652R7_coordinator_20250321.hex"),
    ("zstack_coordinator", "CC2652RB",
     "CC2652RB_coordinator_20250321_CC2652RB_coordinator_20250321.hex"),
    ("zstack_coordinator", "SLZB / ZigStar CC2652P", ZBDONGLE_P),
    ("catsniffer", "CatSniffer V3 (CC1352P7 radio)", CATSNIFFER),
    ("catsniffer", "CatSniffer V3 (RP2040 USB bridge)", FlashOutcome(
        False, message="Nothing was written. The latest release of this firmware has no build "
                       "for RP2040.", wrote=False)),
    ("mayhem", "HackRF One + PortaPack H1/H2/H4M", MAYHEM_BOARD),
    ("mayhem", "PortaRF", MAYHEM_BOARD),
    ("mayhem", "HackRF Pro (PRALINE) [experimental]", MAYHEM_BOARD),
    ("whad_butterfly", "Nordic nRF52840 Dongle (PCA10059)", BUTTERFLY_BOARD),
    ("whad_butterfly", "Makerdiary nRF52840 MDK USB Dongle", BUTTERFLY_BOARD),
    ("rnode_nrf", "RAK4631 (WisBlock, SX1262)", RNODE_BOARD),
    ("rnode_nrf", "LilyGo T-Echo", RNODE_BOARD),
    ("rnode_nrf", "Heltec Mesh Node T114", RNODE_BOARD),
]


def test_every_board_of_the_six_is_in_the_table_of_what_it_is_handed():
    named = {(pid, board["name"]) for pid in THE_SIX
             for board in profile_loader.load_rich(PROFILES_DIR / f"{pid}.json")["boards"]}

    assert named == {(pid, board) for pid, board, _ in EACH_BOARD}


@pytest.mark.parametrize("pid, board, handed", EACH_BOARD,
                         ids=[f"{pid}: {board}" for pid, board, _ in EACH_BOARD])
def test_a_board_with_no_build_named_is_handed_its_own_file_or_refused(
        monkeypatch, tools, pid, board, handed):
    """The board's chip, as its profile names it, is the chip of the flash."""
    profile = FirmwareProfile.from_file(PROFILES_DIR / f"{pid}.json")
    [profile.chip] = [named["chip"] for named in profile.boards if named["name"] == board]
    serve(monkeypatch, served(pid, every_file_of(pid)))

    outcome = FlashEngine().flash_outcome(PORT, profile, lambda _pct, _msg: None)

    if isinstance(handed, FlashOutcome):
        assert outcome == handed and tools.started == []
        return
    assert outcome == FlashOutcome(True, wrote=True)
    [(argv, files)] = tools.started
    assert [os.path.basename(path) for path in files] == [handed]
    assert list(files.values()) == [INTEL_HEX]


@pytest.mark.parametrize("pid", THE_SIX)
def test_no_build_of_the_six_is_given_the_chip_the_resolver_gives_by_default(monkeypatch, pid):
    """A file no rule of a chip_map names is an ESP32's to the resolver, and none of these is."""
    serve(monkeypatch, served(pid, {MAYHEM: mayhem_archive()} if pid == "mayhem" else {}))
    _tag, found = flash_core.get_profile(profile_loader.core_id_for(pid)).latest_release()

    assert found and not [build["name"] for build in found if build["chip"].startswith("esp")]


# -- files that look like the ones a profile takes -------------------------------------------------

def with_look_alikes(pid: str, names) -> dict:
    """*pid*'s release, with files of the *names* listed after its own."""
    import json

    from tests.github_stand_in import asset
    from tests.recorded_releases import RELEASES

    release = RELEASES[pid]
    answers = served(pid, {})
    answer = json.loads(answers[release.api_url])
    answer["assets"] += [asset(name, b"x", repo=release.repo, tag=release.tag) for name in names]
    answers[release.api_url] = json.dumps(answer).encode()
    return answers


def look_alikes(names) -> list:
    """For each of *names*: its checksum file, and a name that ends in it."""
    return [made for name in names for made in (f"{name}.sha256", f"x_{name}")]


@pytest.mark.parametrize("pid, wanted, more", [
    ("zstack_coordinator", ZSTACK, ["CC2652R7_router_20250321.zip",
                                    "CC2652R7_coordinator_latest.zip",
                                    "CC2652R7_coordinator_20250321.hex"]),
    ("sniffle", SNIFFLE, ["sniffle_cc1352p7.bin"]),
    ("catsniffer", [CATSNIFFER], ["sniffer_fw_Catsniffer_v3.x_p1.hex"]),
    ("whad_butterfly", ["butterfly-fwupgrade.zip"], ["butterfly-fwupgrade.uf2"]),
    ("rnode_nrf", RNODE_NRF, ["rnode_firmware_t3s3.zip", "rnode_firmware_rak4631.bin"]),
], ids=["zstack_coordinator", "sniffle", "catsniffer", "whad_butterfly", "rnode_nrf"])
def test_files_that_look_like_the_builds_of_a_profile_are_not_taken(monkeypatch, pid, wanted,
                                                                       more):
    serve(monkeypatch, with_look_alikes(pid, look_alikes(wanted) + more))

    _tag, found = flash_core.get_profile(profile_loader.core_id_for(pid)).latest_release()

    assert sorted(build["name"] for build in found) == sorted(wanted)


# -- a member taken by its ending ------------------------------------------------------------------

@pytest.mark.parametrize("member", ["../../evil.hex", "..\\evil.hex", "C:evil.hex",
                                    "/root/evil.hex", "boards/../../evil.hex"])
def test_a_member_found_by_its_ending_is_kept_in_the_store_under_a_plain_name(
        monkeypatch, tmp_path, member):
    build = {"name": R7, "url": "https://github.com/o/r/releases/download/v1/" + R7,
             "zip_member_ending": ".hex"}
    serve(monkeypatch, {build["url"]: archive_of({member: INTEL_HEX})})
    store = Path(flash_core.cache_dir()).resolve()

    path = Path(flash_core.download_variant_image(build, str(store), lambda _line: None))

    assert path.parent == store and path.name == "CC2652R7_coordinator_20250321_evil.hex"
    assert path.read_bytes() == INTEL_HEX
    assert not [found for found in store.parent.parent.rglob("evil.hex")]


def test_a_member_named_whole_is_taken_before_one_named_by_its_ending(monkeypatch):
    build = {"name": R7, "url": "https://github.com/o/r/releases/download/v1/" + R7,
             "zip_member": "boards/a.hex", "zip_member_ending": ".hex"}
    serve(monkeypatch, {build["url"]: archive_of({"boards/a.hex": INTEL_HEX,
                                                  "b.hex": OTHER_HEX})})

    path = flash_core.download_variant_image(build, flash_core.cache_dir(), lambda _line: None)

    assert os.path.basename(path) == "CC2652R7_coordinator_20250321_a.hex"
    assert Path(path).read_bytes() == INTEL_HEX
