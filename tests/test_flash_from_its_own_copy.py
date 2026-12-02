"""A flash writes a copy of its own of every file, made while nothing can replace the kept file.

The esptool path and a tool that is not esptool, with the real download functions under them.
The board, the firmware's release and the tools are stood in for, and so is GitHub
(``tests/github_stand_in.py``): no tool is started, no port is opened and nothing is fetched.
A stand-in for a tool reads the files it is handed when it is started, as esptool does: it
opens them when it reads its command line.
"""
from __future__ import annotations

import errno
import hashlib
import io
import json
import os
import queue
import shutil
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import zipfile
from pathlib import Path

import conftest
import pytest

from src.core import downloads, flash_core, flash_engine
from src.core.flash_engine import FirmwareProfile, FlashEngine, FlashOutcome
from tests.esp_image_vectors import (
    MIB,
    VectorPartition,
    binary_partition_table,
    esp_image_bytes,
    merged_image_bytes,
)
from tests.github_stand_in import serve

pytestmark = pytest.mark.usefixtures("an_esp32_on_the_port")

OLDER = b"\xe9" + b"THE OLDER RELEASE OF THE BUILD " * 40
NEWER = b"\xe9" + b"THE NEWER RELEASE OF THE BUILD " * 40
#: Files that hackrf_spiflash takes: raw binaries, with no mark of any kind.
RAW_OLDER, RAW_NEWER = b"\x5a" * 64 + b"older", b"\x5a" * 64 + b"newer"


@pytest.fixture(autouse=True)
def an_empty_store():
    folder = Path(downloads.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder)
    flash_core._downloaded_paths.clear()


@pytest.fixture(autouse=True)
def temp(monkeypatch, tmp_path) -> Path:
    """The system's temp folder, where a flash makes the folder it works in."""
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


def address(tag: str, name: str = "fw.bin") -> str:
    return f"https://github.com/someone/firmware/releases/download/{tag}/{name}"


def build(tag: str, content: bytes, name: str = "fw.bin", **more) -> dict:
    """A build as a resolver gives it, with what its release lists of its file."""
    return {"name": name, "url": address(tag, name), "chip": "esp32",
            "label": f"the build of {tag}", "size": len(content),
            "digest": "sha256:" + hashlib.sha256(content).hexdigest(), **more}


def kept(name: str = "fw.bin") -> Path:
    return Path(downloads.folder(), name)


def archive(**members: bytes) -> bytes:
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as z:
        for name, content in members.items():
            z.writestr(name, content)
    return packed.getvalue()


class Core:
    """A firmware's side of a flash through esptool: its release, and esptool, stood in for.

    *boot* names the boot files the firmware fetches from its own tree, by their places.
    ``when_started`` is done when esptool is started, before it reads its files."""

    image_model = flash_core.IMAGE_MERGED

    def __init__(self, *builds, boot: dict | None = None, code: int = 0):
        self.builds, self.boot, self.code = list(builds), boot, code
        #: Each start of esptool: the files it was handed by their places, with their bytes.
        self.handed: list[dict] = []
        self.when_started = lambda: None
        if boot is not None:
            self.image_model = flash_core.IMAGE_MULTI

    def latest_release(self):
        return ("v1", self.builds)

    def variants_for_chip(self, assets, chip):
        return list(assets)

    def support_files(self, chip, cache, on_line):
        if self.boot is None:
            return None
        return {place: flash_core.download_to(address("tree", name), cache, name, on_line)
                for place, name in self.boot.items()}

    def has_boot_chain(self, chip):
        return True

    def app_offset(self, chip):
        return "0x0" if self.boot is None else "0x10000"

    def flash_assets(self, port, chip, app_path, on_line, support=None, app_offset=None,
                     **options):
        #: The files of the start that is under way, by their places.
        self.starting = {**(support or {}), app_offset: app_path}
        self.when_started()
        self.handed.append({place: (path, Path(path).read_bytes())
                            for place, path in self.starting.items()})
        return self.code

    def written(self) -> list[dict]:
        return [{place: content for place, (_path, content) in each.items()}
                for each in self.handed]

    def paths(self) -> list[str]:
        return [path for each in self.handed for path, _content in each.values()]


class Firmwares:
    """The firmwares of a test by their ids, one engine, and what each flash said."""

    def __init__(self, monkeypatch, **cores):
        self.cores, self.engine = cores, FlashEngine()
        self.said: dict[str, list[str]] = {name: [] for name in cores}
        monkeypatch.setattr(flash_core, "PROFILES", dict(cores))
        monkeypatch.setattr(flash_core, "get_profile", cores.__getitem__)

    def flash(self, core_id: str, port: str = "", **profile) -> FlashOutcome:
        return self.engine.flash_outcome(
            port or f"PORT-OF-{core_id}", FirmwareProfile(chip="auto", core_id=core_id, **profile),
            lambda _percent, message: self.said[core_id].append(message))


# -- two flashes at once ---------------------------------------------------------------------------

def test_two_flashes_of_one_build_each_write_the_release_they_chose(monkeypatch):
    """The second flash fetches a newer release of the same build, under the same name, while
    the first one starts esptool."""
    older, newer = build("v1", OLDER), build("v2", NEWER)
    serve(monkeypatch, {older["url"]: OLDER, newer["url"]: NEWER})
    firmwares = Firmwares(monkeypatch, first=Core(older), second=Core(newer))
    outcomes = {}
    firmwares.cores["first"].when_started = lambda: outcomes.setdefault(
        "second", firmwares.flash("second"))

    outcomes["first"] = firmwares.flash("first")

    assert outcomes == {"first": FlashOutcome(True, wrote=True, chip="esp32"),
                        "second": FlashOutcome(True, wrote=True, chip="esp32")}
    assert firmwares.cores["first"].written() == [{"0x0": OLDER}]
    assert firmwares.cores["second"].written() == [{"0x0": NEWER}]
    assert "[variant] fw.bin — the build of v1 (the only build for esp32)" in (
        firmwares.said["first"]), "and each flash names the release it wrote"
    assert "[variant] fw.bin — the build of v2 (the only build for esp32)" in (
        firmwares.said["second"])
    assert kept().read_bytes() == NEWER, "the store keeps the newer one"
    assert downloads.record_of(str(kept())).address == newer["url"], "with its own record"


class Release:
    """The release of a firmware that a tool that is not esptool writes."""

    def __init__(self, *builds):
        self.builds = list(builds)

    def latest_release(self):
        return ("v1", self.builds)

    def variants_for_chip(self, assets, chip):
        return list(assets)


@pytest.fixture
def hackrf(monkeypatch):
    """hackrf_spiflash, stood in for: what it was handed, read when it starts."""
    monkeypatch.setattr(flash_engine.shutil, "which", lambda program: "/usr/bin/" + program)
    started: list[tuple[str, bytes]] = []
    tool = {"when_started": lambda: None, "started": started}

    def run(argv, on_line, **_kwargs):
        tool["when_started"]()
        started.append((argv[-1], Path(argv[-1]).read_bytes()))
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", run)
    return tool


def test_two_flashes_through_another_tool_each_write_the_release_they_chose(
        monkeypatch, hackrf):
    older, newer = build("v1", RAW_OLDER), build("v2", RAW_NEWER)
    serve(monkeypatch, {older["url"]: RAW_OLDER, newer["url"]: RAW_NEWER})
    firmwares = Firmwares(monkeypatch, first=Release(older), second=Release(newer))
    outcomes = {}

    def the_second_flash_first():
        hackrf["when_started"] = lambda: None
        outcomes["second"] = firmwares.flash("second", backend="hackrf_spiflash")

    hackrf["when_started"] = the_second_flash_first

    outcomes["first"] = firmwares.flash("first", backend="hackrf_spiflash")

    assert outcomes == {"first": FlashOutcome(True, wrote=True),
                        "second": FlashOutcome(True, wrote=True)}
    assert [content for _path, content in hackrf["started"]] == [RAW_NEWER, RAW_OLDER]
    assert kept().read_bytes() == RAW_NEWER


# -- what was checked is what is written -----------------------------------------------------------

def replaced_after_the_download(monkeypatch, other: bytes) -> None:
    """Put *other* in the place of the kept file as soon as the download has given its file."""
    real = flash_core.download_variant_image

    def then_replaced(variant, cache, on_line):
        given = real(variant, cache, on_line)
        kept().write_bytes(other)
        return given

    monkeypatch.setattr(flash_core, "download_variant_image", then_replaced)


#: What the kept file is replaced with, for each check the engine makes, and the build checked.
CHECKS = {
    "the SHA-256 the build pins": (NEWER, {"sha256": hashlib.sha256(OLDER).hexdigest()}),
    "the chip in the build's own header": (
        esp_image_bytes(kind="app", chip_id=9, flash_size_code=2), {}),
    "the flash the image needs": (merged_image_bytes(chip="esp32", flash_size_bytes=8 * MIB)[0],
                                  {}),
}


@pytest.mark.parametrize("check", sorted(CHECKS))
def test_each_check_is_made_on_the_copy_that_is_written(monkeypatch, check):
    other, pinned = CHECKS[check]
    older = build("v1", OLDER, **pinned)
    serve(monkeypatch, {older["url"]: OLDER})
    firmwares = Firmwares(monkeypatch, first=Core(older))
    replaced_after_the_download(monkeypatch, other)

    outcome = firmwares.flash("first")

    assert outcome == FlashOutcome(True, wrote=True, chip="esp32")
    assert firmwares.cores["first"].written() == [{"0x0": OLDER}]


#: What the kept file of a tool that is not esptool is replaced with, for each check.
TOOL_CHECKS = {
    "the SHA-256 the build pins": (RAW_NEWER, {"sha256": hashlib.sha256(RAW_OLDER).hexdigest()}),
    "the kind of file the tool takes": (archive(**{"fw.bin": RAW_OLDER}), {}),
}


@pytest.mark.parametrize("check", sorted(TOOL_CHECKS))
def test_each_check_of_another_tool_is_made_on_the_copy_it_is_handed(monkeypatch, hackrf, check):
    other, pinned = TOOL_CHECKS[check]
    older = build("v1", RAW_OLDER, **pinned)
    serve(monkeypatch, {older["url"]: RAW_OLDER})
    firmwares = Firmwares(monkeypatch, first=Release(older))
    replaced_after_the_download(monkeypatch, other)

    outcome = firmwares.flash("first", backend="hackrf_spiflash")

    assert outcome == FlashOutcome(True, wrote=True)
    assert [content for _path, content in hackrf["started"]] == [RAW_OLDER]


# -- every file a flash writes ---------------------------------------------------------------------

BOOT = {"0x1000": "first_esp32_bootloader.bin", "0x8000": "first_esp32_partitions.bin"}
BOOT_FILES = {name: f"THE {name} OF THE TREE".encode() * 8 for name in BOOT.values()}
APP = b"\xe9" + b"AN APP OF THE BUILD " * 40
MEMBERS = {"app.bin": APP, "boot.bin": b"A BOOTLOADER " * 30, "table.bin": b"A TABLE " * 30}


def a_member_of_an_archive(monkeypatch):
    board = archive(**{"board/app.bin": APP})
    serve(monkeypatch, {address("v1", "board.zip"): board})
    return Core(build("v1", board, "board.zip", zip_member="app.bin")), {"0x0": APP}


def boot_files_of_the_firmwares_tree(monkeypatch):
    serve(monkeypatch, {address("v1"): APP,
                        **{address("tree", name): body for name, body in BOOT_FILES.items()}})
    return Core(build("v1", APP), boot=BOOT), {
        "0x10000": APP, **{place: BOOT_FILES[name] for place, name in BOOT.items()}}


def a_boot_chain_out_of_the_builds_archive(monkeypatch):
    board = archive(**MEMBERS)
    serve(monkeypatch, {address("v1", "board.zip"): board})
    a_build = build("v1", board, "board.zip", zip_member="app.bin", support_members=[
        {"member": "boot.bin", "offset": "0x1000"}, {"member": "table.bin", "offset": "0x8000"}])
    core = Core(a_build, boot={})
    return core, {"0x10000": APP, "0x1000": MEMBERS["boot.bin"], "0x8000": MEMBERS["table.bin"]}


FILES = {
    "a member taken out of an archive": a_member_of_an_archive,
    "boot files from the firmware's tree": boot_files_of_the_firmwares_tree,
    "a boot chain taken out of the build's archive": a_boot_chain_out_of_the_builds_archive,
}


@pytest.mark.parametrize("files", sorted(FILES))
def test_every_file_a_flash_writes_is_a_copy_that_only_it_has(monkeypatch, files):
    core, expected = FILES[files](monkeypatch)
    firmwares = Firmwares(monkeypatch, first=core)

    def every_kept_file_replaced():
        for path in Path(downloads.folder()).iterdir():
            if path.suffix != ".meta":
                path.write_bytes(b"REPLACED BY ANOTHER FLASH")

    core.when_started = every_kept_file_replaced

    outcome = firmwares.flash("first")

    assert outcome.ok and outcome.wrote
    assert core.written() == [expected]
    folders = {Path(path).parent for path in core.paths()}
    assert len(folders) == 1, "one folder for the whole flash"
    assert folders != {Path(downloads.folder())}, "and it is not the store"


# -- the folder of a flash -------------------------------------------------------------------------

#: An app for a classic ESP32, which is what the board on the port is.
APP_FOR_AN_ESP32 = esp_image_bytes(kind="app", chip_id=0, flash_size_code=2) + bytes(0x800)
#: A board's table with one app and no data that says which slot is started.
FACTORY_ONLY = binary_partition_table(4 * MIB, entries=(
    VectorPartition("nvs", 1, 2, 0x9000, 0x6000),
    VectorPartition("factory", 0, 0, 0x10000, 0x200000)))


@pytest.fixture
def the_boards_table(monkeypatch):
    """esptool's read of the board's table, stood in for: it writes the table to the file it
    was told. The files it was told are kept, in order. Set ``code`` to 2 for a board whose
    table esptool cannot read."""
    table = {"read_into": [], "code": 0}

    def run(argv, on_line, **_kwargs):
        assert "read_flash" in argv, "only the board's table is read here"
        table["read_into"].append(argv[-1])
        if table["code"] == 0:
            Path(argv[-1]).write_bytes(FACTORY_ONLY)
        return table["code"]

    monkeypatch.setattr(flash_core, "_run_stream", run)
    return table


def test_the_app_of_a_build_has_one_folder_and_the_boards_table_lies_beside_its_copy(
        monkeypatch, the_boards_table):
    app = build("v1", APP_FOR_AN_ESP32)
    serve(monkeypatch, {app["url"]: APP_FOR_AN_ESP32})
    firmwares = Firmwares(monkeypatch, first=Core(app, boot={}))

    outcome = firmwares.flash("first", flash_mode="app")

    assert outcome == FlashOutcome(True, wrote=True, chip="esp32", mode="app")
    assert firmwares.cores["first"].written() == [{"0x10000": APP_FOR_AN_ESP32}]
    folder = Path(the_boards_table["read_into"][0]).parent
    assert {Path(path).parent for path in firmwares.cores["first"].paths()} == {folder}


def a_full_flash(monkeypatch, **core):
    serve(monkeypatch, {address("v1"): OLDER})
    return Firmwares(monkeypatch, first=Core(build("v1", OLDER), **core)), {}


def an_app_alone(monkeypatch, **core):
    serve(monkeypatch, {address("v1"): APP_FOR_AN_ESP32})
    firmwares = Firmwares(monkeypatch, first=Core(build("v1", APP_FOR_AN_ESP32), boot={}, **core))
    return firmwares, {"flash_mode": "app"}


#: How a flash of a build ends, and the outcome it ends with.
ENDS = {
    "a full flash that ended well": (a_full_flash, {}, 0, FlashOutcome(True, wrote=True,
                                                                      chip="esp32")),
    "a full flash whose write failed": (a_full_flash, {"code": 2}, 0, FlashOutcome(
        False, wrote=True, chip="esp32")),
    "the app of a build that ended well": (an_app_alone, {}, 0, FlashOutcome(
        True, wrote=True, chip="esp32", mode="app")),
    "the app of a build that was refused": (an_app_alone, {}, 2, FlashOutcome(
        False, wrote=False, chip="esp32", mode="app", try_mode="full", message=(
            "Nothing was written. The partition table of the board on PORT-OF-first could not "
            "be read, and an app goes to the place that table gives. Flash this firmware in full "
            "first."))),
    "the app of a build whose write failed": (an_app_alone, {"code": 2}, 0, FlashOutcome(
        False, wrote=True, chip="esp32", mode="app")),
}


@pytest.mark.parametrize("end", sorted(ENDS))
def test_every_way_a_flash_of_a_build_ends_removes_its_folder(
        monkeypatch, temp, the_boards_table, end):
    flash, core, table_code, outcome = ENDS[end]
    firmwares, profile = flash(monkeypatch, **core)
    the_boards_table["code"] = table_code

    assert firmwares.flash("first", **profile) == outcome
    assert os.listdir(temp) == []


#: A whole image for a classic ESP32 with 4 MB of flash, which is what the board on the port is.
WHOLE_IMAGE = merged_image_bytes(chip="esp32", flash_size_bytes=4 * MIB)[0]


def a_tool_that_raised(argv, on_line, **_kwargs):
    raise OSError(errno.EIO, "The request could not be performed because of an I/O device error")


#: How a flash of a file of one's own ends: the file, what esptool does, and what was written.
OWN_ENDS = {
    "refused: a file in Intel HEX": (
        "mine.hex", b":080000000102030405060708D4\r\n:00000001FF\r\n", None, False),
    "a write that failed": ("mine.bin", WHOLE_IMAGE, lambda argv, on_line, **_kwargs: 2, True),
    "a write that raised": ("mine.bin", WHOLE_IMAGE, a_tool_that_raised, None),
}


@pytest.mark.parametrize("end", sorted(OWN_ENDS))
def test_every_way_a_flash_of_a_file_of_ones_own_ends_removes_its_folder(monkeypatch, temp, end):
    from src.core import firmware_files

    name, content, esptool, wrote = OWN_ENDS[end]
    shutil.rmtree(firmware_files.folder())
    firmware_files.take(name, len(content), io.BytesIO(content).read)
    started = []
    monkeypatch.setattr(flash_core, "_run_stream", lambda argv, on_line, **_kwargs: (
        started.append(argv), esptool(argv, on_line))[1])

    outcome = FlashEngine().flash_file_outcome("PORT-OF-A-TEST", name)

    assert (outcome.ok, outcome.wrote, bool(started)) == (False, wrote, esptool is not None)
    assert os.listdir(temp) == []


def a_raw_binary_for_another_tool(monkeypatch):
    monkeypatch.setattr(flash_engine.shutil, "which", lambda program: "/usr/bin/" + program)
    serve(monkeypatch, {address("v1"): RAW_OLDER})
    return Firmwares(monkeypatch, first=Release(build("v1", RAW_OLDER))), {
        "backend": "hackrf_spiflash"}


#: Every caller of the folder of a flash that is not tested beside its own tool, and the
#: outcome of its flash.
CALLERS = {
    "a build in full": (a_full_flash, FlashOutcome(True, wrote=True, chip="esp32")),
    "the app of a build": (an_app_alone, FlashOutcome(True, wrote=True, chip="esp32",
                                                      mode="app")),
    "a tool that is not esptool": (a_raw_binary_for_another_tool, FlashOutcome(True, wrote=True)),
}


#: What Windows says when a folder cannot be removed: a file in it is open, or was removed
#: while a program still held it and is not gone yet.
NOT_REMOVED = {
    "a file in it is open": lambda: PermissionError(
        13, "The process cannot access the file because it is being used by another process"),
    "a file in it is not gone yet": lambda: OSError(errno.ENOTEMPTY,
                                                    "The directory is not empty"),
}


@pytest.mark.parametrize("why", sorted(NOT_REMOVED))
@pytest.mark.parametrize("caller", sorted(CALLERS))
def test_a_folder_that_cannot_be_removed_is_left_and_the_answer_stays(
        monkeypatch, temp, caplog, the_boards_table, caller, why):
    """A scanner can hold a file open just after a tool read it, and Windows does not remove a
    folder with such a file in it. The board was written all the same."""
    import logging

    flash, outcome = CALLERS[caller]
    firmwares, profile = flash(monkeypatch)
    if "backend" in profile:
        monkeypatch.setattr(flash_core, "_run_stream", lambda argv, on_line, **_kwargs: 0)
    left = []

    def held(path, *args, **options):
        left.append(path)
        raise NOT_REMOVED[why]()

    with caplog.at_level(logging.WARNING, flash_engine.__name__):
        monkeypatch.setattr(shutil, "rmtree", held)
        answer = firmwares.flash("first", **profile)

    assert answer == outcome
    assert len(left) == 1 and os.listdir(temp) == [os.path.basename(left[0])]
    assert [record.getMessage() for record in caplog.records] == [
        f"the folder {left[0]} of a flash could not be removed, and is left"]


# -- the name a tool goes by -----------------------------------------------------------------------

def a_hex_file(monkeypatch):
    from tests.tool_file_vectors import INTEL_HEX

    serve(monkeypatch, {address("v1", "sniffle_cc2652.hex"): INTEL_HEX})
    return build("v1", INTEL_HEX, "sniffle_cc2652.hex"), "sniffle_cc2652.hex"


def a_hex_file_in_an_archive(monkeypatch):
    from tests.tool_file_vectors import INTEL_HEX

    board = archive(**{"CC2652R/CC2652R_coordinator.hex": INTEL_HEX})
    serve(monkeypatch, {address("v1", "CC2652R_coordinator_20240710.zip"): board})
    return (build("v1", board, "CC2652R_coordinator_20240710.zip",
                  zip_member="CC2652R_coordinator.hex"),
            "CC2652R_coordinator_20240710_CC2652R_coordinator.hex")


@pytest.mark.parametrize("hex_file", [a_hex_file, a_hex_file_in_an_archive],
                         ids=["a file of the release", "a member of an archive"])
def test_a_copy_has_the_name_of_the_kept_file_for_a_tool_that_goes_by_its_ending(
        monkeypatch, hex_file):
    """cc2538-bsl reads a file as Intel HEX by the ending of its name, and else as a raw
    binary."""
    a_build, kept_as = hex_file(monkeypatch)
    firmwares = Firmwares(monkeypatch, first=Release(a_build))
    monkeypatch.setattr(flash_engine.shutil, "which", lambda program: "/usr/bin/" + program)
    started = []
    monkeypatch.setattr(flash_core, "_run_stream",
                        lambda argv, on_line, **_kwargs: started.append(list(argv)) or 0)

    assert firmwares.flash("first", backend="cc2538_bsl").ok
    handed = Path(started[0][-1])
    assert handed.name == kept_as and kept(kept_as).is_file()
    assert flash_engine._A_FLASHS_FOLDER.fullmatch(handed.parent.name), (
        "the copy, in the folder of the flash, and not the kept file")


# -- each tool that is not esptool -----------------------------------------------------------------

#: What another flash puts in the place of a kept file.
SPOILT = b"REPLACED BY ANOTHER FLASH"


def a_dfu_file(tools):
    from tests.tool_file_vectors import dfuse_file

    return "fw.dfu", dfuse_file(), {"backend": "dfu"}


def a_uf2_file(tools):
    from tests.tool_file_vectors import uf2_file

    drive = tools["tmp"] / "drive"
    drive.mkdir()
    (drive / "INFO_UF2.TXT").write_text("UF2 Bootloader v1.0\r\nModel: A board\r\n")
    tools["monkeypatch"].setattr(FlashEngine, "_uf2_candidate_volumes", lambda self: [str(drive)])
    tools["drive"] = drive
    return "fw.uf2", uf2_file(), {"backend": "uf2"}


def a_flipper_package_of_the_release(tools):
    from tests.tool_file_vectors import flipper_package

    return ("fw.tgz", flipper_package(tools["tmp"] / "fw.tgz").read_bytes(),
            {"backend": "qflipper"})


def intel_hex_for_nrfutil(tools):
    from tests.tool_file_vectors import INTEL_HEX

    return "fw.hex", INTEL_HEX, {"backend": "nrf_dfu",
                                 "raw": {"nrf_dfu_pkg_generate": {"hw_version": 52}}}


#: Each tool whose handler gives ``_tool_and_file`` the folder of the flash, and what it reads
#: and makes there.
OTHER_TOOLS = {"dfu-util": a_dfu_file, "a UF2 drive": a_uf2_file,
               "qFlipper": a_flipper_package_of_the_release,
               "nrfutil, with a package it makes": intel_hex_for_nrfutil}


@pytest.mark.parametrize("tool", sorted(OTHER_TOOLS))
def test_each_other_tool_works_from_the_flashs_own_copy_in_its_folder(
        monkeypatch, tmp_path, temp, tool):
    """Every kept file is replaced as soon as the download has given its file. What a tool
    reads is the copy, and what it makes lies beside the copy, in the folder of the flash."""
    from src.core import qflipper_tool

    tools = {"tmp": tmp_path, "monkeypatch": monkeypatch}
    name, content, profile = OTHER_TOOLS[tool](tools)
    serve(monkeypatch, {address("v1", name): content})
    firmwares = Firmwares(monkeypatch, first=Release(build("v1", content, name)))
    monkeypatch.setattr(flash_engine.shutil, "which", lambda program: "/usr/bin/" + program)
    monkeypatch.setattr(qflipper_tool, "find_qflipper", lambda *a, **k: qflipper_tool.QFlipperTools(
        cli="/usr/bin/qFlipper-cli", gui=None, source="PATH"))
    real_download, real_copy, files = flash_core.download_variant_image, shutil.copyfile, {}

    def then_spoilt(variant, cache, on_line):
        given = real_download(variant, cache, on_line)
        for path in Path(downloads.folder()).iterdir():
            if path.suffix != ".meta":
                path.write_bytes(SPOILT)
        return given

    def run(argv, on_line, **_kwargs):
        if "genpkg" in argv:
            Path(argv[-1]).write_bytes(b"A PACKAGE NRFUTIL MADE")
        files.update({word: Path(word).read_bytes() for word in argv if os.path.isfile(word)})
        return 0

    def copying(source, target, *args, **options):
        if Path(target).parent == tools.get("drive"):
            files[os.fspath(source)] = Path(source).read_bytes()
        return real_copy(source, target, *args, **options)

    monkeypatch.setattr(flash_core, "download_variant_image", then_spoilt)
    monkeypatch.setattr(flash_core, "_run_stream", run)
    monkeypatch.setattr(shutil, "copyfile", copying)

    outcome = firmwares.flash("first", **profile)

    assert outcome.ok and outcome.wrote, firmwares.said["first"]
    folders = {Path(path).parent for path in files}
    assert len(folders) == 1, files
    folder, = folders
    assert folder.parent == temp and flash_engine._A_FLASHS_FOLDER.fullmatch(folder.name)
    assert SPOILT not in files.values()
    if name in (Path(path).name for path in files):
        assert files[str(folder / name)] == content, "the tool read the flash's own copy"
    assert os.listdir(temp) == []


# -- what cannot be copied -------------------------------------------------------------------------

def not_copied(name: str, reason: str) -> str:
    return (f"Nothing was written. {name} could not be copied for this flash. The system said: "
            f"{reason}.")


def gone(monkeypatch, path: str) -> str:
    os.remove(path)
    return os.strerror(errno.ENOENT)


def not_readable(monkeypatch, path: str) -> str:
    """The file is there, and the system does not let it be read: another program holds it, or
    this account may not read it."""
    import builtins

    real_open = builtins.open

    def opening(file, *args, **options):
        if os.fspath(file) == path:
            raise PermissionError(errno.EACCES, "Permission denied", path)
        return real_open(file, *args, **options)

    monkeypatch.setattr(builtins, "open", opening)
    return "Permission denied"


def no_room(monkeypatch, path: str) -> str:
    real_copy = shutil.copyfile

    def copying(source, target, *args, **options):
        if os.fspath(source) == path:
            raise OSError(errno.ENOSPC, "There is not enough space on the disk", target)
        return real_copy(source, target, *args, **options)

    monkeypatch.setattr(shutil, "copyfile", copying)
    return "There is not enough space on the disk"


FAULTS = {"a kept file that is gone": gone, "a kept file that cannot be read": not_readable,
          "a disk with no room for the copy": no_room}


def met_once_it_is_kept(monkeypatch, name: str, fault) -> list:
    """Do *fault* to the kept file called *name* as soon as the store has kept it, and give the
    list the system's reason is put in."""
    real_keep, reason = downloads.keep, []

    def keeping(source, path, *args, **options):
        record = real_keep(source, path, *args, **options)
        if os.path.basename(path) == name:
            reason.append(fault(monkeypatch, path))
        return record

    monkeypatch.setattr(downloads, "keep", keeping)
    return reason


def the_build_for_esptool(monkeypatch):
    firmwares, _profile = a_full_flash(monkeypatch)
    return firmwares, {}, "fw.bin"


def a_boot_file_of_the_tree(monkeypatch):
    core, _expected = boot_files_of_the_firmwares_tree(monkeypatch)
    return Firmwares(monkeypatch, first=core), {}, "first_esp32_bootloader.bin"


def a_boot_file_out_of_the_archive(monkeypatch):
    core, _expected = a_boot_chain_out_of_the_builds_archive(monkeypatch)
    return Firmwares(monkeypatch, first=core), {}, "board_boot.bin"


def the_file_of_another_tool(monkeypatch):
    firmwares, profile = a_raw_binary_for_another_tool(monkeypatch)
    return firmwares, profile, "fw.bin"


#: Each file of a flash that is copied, with the chip its refusal names.
COPIED = {
    "the build for esptool": (the_build_for_esptool, "esp32"),
    "a boot file of the firmware's tree": (a_boot_file_of_the_tree, "esp32"),
    "a boot file out of the build's archive": (a_boot_file_out_of_the_archive, "esp32"),
    "the file of a tool that is not esptool": (the_file_of_another_tool, ""),
}


@pytest.mark.parametrize("fault", sorted(FAULTS))
@pytest.mark.parametrize("copied", sorted(COPIED))
def test_a_file_that_cannot_be_copied_is_refused_with_the_systems_reason(
        monkeypatch, copied, fault):
    flash, chip = COPIED[copied]
    firmwares, profile, name = flash(monkeypatch)
    started = []
    monkeypatch.setattr(flash_core, "_run_stream",
                        lambda argv, on_line, **_kwargs: started.append(argv))
    reason = met_once_it_is_kept(monkeypatch, name, FAULTS[fault])

    outcome = firmwares.flash("first", **profile)

    words = not_copied(name, reason[0])
    assert outcome == FlashOutcome(False, message=words, wrote=False, chip=chip)
    assert firmwares.said["first"][-1] == words and firmwares.said["first"].count(words) == 1
    assert started == [] and getattr(firmwares.cores["first"], "handed", []) == [], (
        "no tool was started")


@pytest.mark.parametrize("fault", ["a kept file that cannot be read",
                                   "a disk with no room for the copy"])
def test_a_file_of_ones_own_that_cannot_be_copied_is_refused_with_the_systems_reason(
        monkeypatch, fault):
    from src.core import firmware_files

    shutil.rmtree(firmware_files.folder())
    path = firmware_files.path_of(firmware_files.take("mine.bin", len(APP_FOR_AN_ESP32),
                                                      io.BytesIO(APP_FOR_AN_ESP32).read))
    reason = FAULTS[fault](monkeypatch, path)
    started = []
    monkeypatch.setattr(flash_core, "_run_stream",
                        lambda argv, on_line, **_kwargs: started.append(argv))

    outcome = FlashEngine().flash_file_outcome("PORT-OF-A-TEST", "mine.bin")

    assert outcome == FlashOutcome(False, message=not_copied("mine.bin", reason), wrote=False)
    assert started == []


def a_file_of_ones_own(monkeypatch) -> tuple:
    from src.core import firmware_files

    shutil.rmtree(firmware_files.folder())
    firmware_files.take("mine.bin", len(APP_FOR_AN_ESP32), io.BytesIO(APP_FOR_AN_ESP32).read)
    said = []
    return said, lambda: FlashEngine().flash_file_outcome(
        "PORT-OF-A-TEST", "mine.bin", lambda _percent, message: said.append(message))


def a_flash_from_the_list(flash):
    def flashing(monkeypatch) -> tuple:
        firmwares, profile = flash(monkeypatch)
        return firmwares.said["first"], lambda: firmwares.flash("first", **profile)

    return flashing


#: A flash of each kind that works in a folder of its own.
EACH_FLASH = {
    "a build through esptool": a_flash_from_the_list(a_full_flash),
    "a build through a tool that is not esptool": a_flash_from_the_list(
        a_raw_binary_for_another_tool),
    "a file of one's own": a_file_of_ones_own,
}


@pytest.mark.parametrize("flash", sorted(EACH_FLASH))
def test_a_folder_that_cannot_be_made_is_refused_with_the_systems_reason(
        monkeypatch, temp, flash):
    """A full disk, or a temp folder this account may not write to."""
    said, flashing = EACH_FLASH[flash](monkeypatch)
    started = []
    monkeypatch.setattr(flash_core, "_run_stream",
                        lambda argv, on_line, **_kwargs: started.append(argv))
    monkeypatch.setattr(flash_core, "read_board", lambda port, on_line: pytest.fail("read"))

    def no_room(suffix=None, prefix=None, dir=None):
        raise OSError(errno.ENOSPC, "There is not enough space on the disk",
                      os.path.join(temp, f"{prefix}a1b2c3d4"))

    monkeypatch.setattr(tempfile, "mkdtemp", no_room)

    outcome = flashing()

    words = ("Nothing was written. The app could not make a folder for this flash in the temp "
             "folder. The system said: There is not enough space on the disk.")
    assert outcome == FlashOutcome(False, message=words, wrote=False)
    assert said[-1] == words and said.count(words) == 1
    assert started == [] and os.listdir(temp) == []


@pytest.mark.parametrize("flash", sorted(EACH_FLASH))
def test_every_flash_makes_its_folder_under_a_name_of_the_list(monkeypatch, temp, flash):
    """A flash that begins a day later removes only folders of those names."""
    _said, flashing = EACH_FLASH[flash](monkeypatch)
    monkeypatch.setattr(flash_core, "_run_stream", lambda argv, on_line, **_kwargs: 0)
    real, made = tempfile.mkdtemp, []

    def making(suffix=None, prefix=None, dir=None):
        made.append(real(suffix, prefix, dir))
        return made[-1]

    monkeypatch.setattr(tempfile, "mkdtemp", making)

    flashing()

    assert made and all(flash_engine._A_FLASHS_FOLDER.fullmatch(Path(folder).name)
                        for folder in made), made


# -- a refused download, through the tools that are not esptool ------------------------------------

#: What the store refuses before it asks for anything: a file called by the name of a device.
A_DEVICE = "Nothing was written. 'COM3.bin' is not a name the app keeps a file under."


def test_a_refused_download_through_another_tool_is_said_in_its_own_words_once(monkeypatch):
    monkeypatch.setattr(flash_engine.shutil, "which", lambda program: "/usr/bin/" + program)
    serve(monkeypatch, {})
    firmwares = Firmwares(monkeypatch, first=Release(build("v1", RAW_OLDER, "COM3.bin")))

    outcome = firmwares.flash("first", backend="hackrf_spiflash")

    assert outcome == FlashOutcome(False, message=A_DEVICE, wrote=False)
    assert firmwares.said["first"].count(A_DEVICE) == 1


def test_a_refused_download_of_the_realtek_bundle_is_said_in_its_own_words_once(monkeypatch):
    from src.core.backends import rtl8720_backend

    monkeypatch.setattr(rtl8720_backend, "find_ambd_tool", lambda *_a: "/opt/ImageTool")
    monkeypatch.setattr(rtl8720_backend, "flash_ambd",
                        lambda *_a, **_o: pytest.fail("the tool was started"))
    firmwares = Firmwares(monkeypatch, first=Release(
        {"name": "km0_boot_all.bin", "url": address("v1", "km0_boot_all.bin")},
        {"name": "COM3.bin", "url": address("v1", "COM3.bin")}))
    serve(monkeypatch, {address("v1", "km0_boot_all.bin"): b"KM0" * 100})

    outcome = firmwares.flash("first", backend="rtl8720")

    assert outcome == FlashOutcome(False, message=A_DEVICE, wrote=False)
    assert firmwares.said["first"].count(A_DEVICE) == 1


#: A part of a build's archive that a flash may leave out: the board starts without it.
SPIFFS = b"A CONSOLE IMAGE " * 30


def a_boot_chain_with_a_part_that_may_be_left_out(monkeypatch, *, in_the_archive: bool):
    members = dict(MEMBERS, **({"spiffs.bin": SPIFFS} if in_the_archive else {}))
    board = archive(**members)
    serve(monkeypatch, {address("v1", "board.zip"): board})
    core = Core(build("v1", board, "board.zip", zip_member="app.bin", support_members=[
        {"member": "boot.bin", "offset": "0x1000"}, {"member": "table.bin", "offset": "0x8000"},
        {"member": "spiffs.bin", "offset": "0x300000", "optional": True}]), boot={})
    return Firmwares(monkeypatch, first=core)


def test_a_part_that_may_be_left_out_and_is_not_in_the_archive_is_passed_over(monkeypatch):
    firmwares = a_boot_chain_with_a_part_that_may_be_left_out(monkeypatch, in_the_archive=False)

    assert firmwares.flash("first") == FlashOutcome(True, wrote=True, chip="esp32", mode="full")
    assert firmwares.cores["first"].written() == [{
        "0x10000": APP, "0x1000": MEMBERS["boot.bin"], "0x8000": MEMBERS["table.bin"]}]
    assert "[info] optional member spiffs.bin not in the zip; skipping" in firmwares.said["first"]


def test_a_part_that_may_be_left_out_and_cannot_be_copied_is_refused_in_its_own_words(
        monkeypatch):
    firmwares = a_boot_chain_with_a_part_that_may_be_left_out(monkeypatch, in_the_archive=True)
    reason = met_once_it_is_kept(monkeypatch, "board_spiffs.bin", gone)

    outcome = firmwares.flash("first")

    words = not_copied("board_spiffs.bin", reason[0])
    assert outcome == FlashOutcome(False, message=words, wrote=False, chip="esp32")
    assert firmwares.cores["first"].handed == [], "nothing was written"
    assert not any("skipping" in line for line in firmwares.said["first"])


def test_a_part_that_may_be_left_out_and_cannot_be_taken_out_ends_the_flash(monkeypatch):
    """It is in the archive, so the flash does not go on without it."""
    firmwares = a_boot_chain_with_a_part_that_may_be_left_out(monkeypatch, in_the_archive=True)
    real = flash_core.download_and_extract

    def taking_out(url, cache, asset_name, member, on_line):
        if member == "spiffs.bin":
            raise OSError(errno.EIO, "The request could not be performed because of an I/O "
                                     "device error")
        return real(url, cache, asset_name, member, on_line)

    monkeypatch.setattr(flash_core, "download_and_extract", taking_out)

    outcome = firmwares.flash("first")

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32")
    assert firmwares.cores["first"].handed == []
    assert any(line.startswith("[error] could not extract the boot chain from the board zip")
               for line in firmwares.said["first"])


#: Where a firmware keeps its boot files, on each branch of its tree.
TREE = {"raw_base": "https://raw.githubusercontent.com/someone/firmware/{branch}/boot",
        "branches": ["main", "master"]}


def from_the_tree() -> str:
    return flash_core._fetch_tree(TREE, "bootloader.bin", downloads.folder(),
                                  "fw_esp32_bootloader.bin", lambda line: None)


def test_a_branch_that_does_not_have_the_file_is_passed_over(monkeypatch):
    github = serve(monkeypatch, {flash_core._tree_url(TREE, "master", "bootloader.bin"): APP})

    assert Path(from_the_tree()).read_bytes() == APP
    assert github.asked == [flash_core._tree_url(TREE, branch, "bootloader.bin")
                            for branch in ("main", "master")]


#: What the first branch meets that is not a file it does not have, and what is raised for it.
NOT_ABSENT = {
    "a download that is refused": (b"\0" * 4096, downloads.Refused,
                                   "the app takes a download of 0 MB at most"),
    "a network that does not answer": (urllib.error.URLError("the network is down"),
                                       urllib.error.URLError, "the network is down"),
    "an answer of an error that is not 404": (
        urllib.error.HTTPError(TREE["raw_base"], 403, "Forbidden", None, None),
        urllib.error.HTTPError, "HTTP Error 403: Forbidden"),
}


@pytest.mark.parametrize("met", sorted(NOT_ABSENT))
def test_what_a_branch_meets_that_is_not_an_absent_file_is_what_is_said(monkeypatch, met):
    """The next branch can hold another file of the same name, and it is not asked."""
    answer, raised, said = NOT_ABSENT[met]
    monkeypatch.setattr(downloads, "MOST_FILE_BYTES", len(APP))
    github = serve(monkeypatch, {flash_core._tree_url(TREE, "main", "bootloader.bin"): answer,
                                 flash_core._tree_url(TREE, "master", "bootloader.bin"): APP})

    with pytest.raises(raised, match=said):
        from_the_tree()

    assert github.asked == [flash_core._tree_url(TREE, "main", "bootloader.bin")]


#: The files of an AmebaD bundle, which Realtek's tool reads by these names from the folder it
#: is handed (``rtl8720_backend.flash_ambd``).
REALTEK_BUNDLE = {name: f"THE {name} OF THE BUNDLE ".encode() * 8 for name in (
    "km0_boot_all.bin", "km4_boot_all.bin", "km0_km4_image2.bin",
    "imgtool_flashloader_amebad.bin")}


def test_the_realtek_tool_is_handed_a_folder_of_the_flashs_own_copies(monkeypatch, temp):
    """Each kept file is replaced as soon as its download has given its file. The pin of each
    is held against the copy, and the tool reads the copies."""
    from src.core.backends import rtl8720_backend

    serve(monkeypatch, {address("v1", name): body for name, body in REALTEK_BUNDLE.items()})
    firmwares = Firmwares(monkeypatch, first=Release(*(
        {"name": name, "url": address("v1", name), "sha256": hashlib.sha256(body).hexdigest()}
        for name, body in REALTEK_BUNDLE.items())))
    real_download, kept_in, handed = flash_core.download_to, [], []

    def then_replaced(url, cache, name, on_line):
        given = real_download(url, cache, name, on_line)
        Path(cache, name).write_bytes(b"REPLACED BY ANOTHER FLASH")
        kept_in.append(cache)
        return given

    def tool(port, bundle_dir, **options):
        handed.append((bundle_dir, {name: Path(bundle_dir, name).read_bytes()
                                    for name in os.listdir(bundle_dir)}))
        return rtl8720_backend.RunResult(0, True, 300)

    monkeypatch.setattr(flash_core, "download_to", then_replaced)
    monkeypatch.setattr(rtl8720_backend, "find_ambd_tool", lambda *_a: "/opt/ImageTool")
    monkeypatch.setattr(rtl8720_backend, "flash_ambd", tool)

    outcome = firmwares.flash("first", backend="rtl8720")

    assert outcome == FlashOutcome(True, wrote=True)
    (folder, files), = handed
    assert files == REALTEK_BUNDLE, "the copies, and nothing else"
    assert Path(folder).parent == temp and Path(folder) != Path(kept_in[0])
    assert flash_engine._A_FLASHS_FOLDER.fullmatch(Path(folder).name)
    assert os.listdir(temp) == [], "and the folder is gone once the flash has ended"


# -- a newer file that takes the kept one's place --------------------------------------------------

def same(one, other) -> bool:
    return os.path.normcase(os.path.abspath(one)) == os.path.normcase(os.path.abspath(other))


def test_a_tool_finds_its_copy_while_a_newer_file_takes_the_kept_ones_place(monkeypatch):
    """The store moves the older file aside before it puts the newer one in its place, so for
    a moment the kept name names no file. The test makes that moment fall when esptool opens
    what it was handed."""
    older, newer = build("v1", OLDER), build("v2", NEWER)
    serve(monkeypatch, {older["url"]: OLDER, newer["url"]: NEWER})
    firmwares = Firmwares(monkeypatch, first=Core(older))
    core, real_replace, found = firmwares.cores["first"], os.replace, []

    def replace(source, target):
        real_replace(source, target)
        if same(source, kept()):
            handed = Path(core.starting["0x0"])
            found.append(handed.read_bytes() if handed.is_file() else None)

    def a_newer_file_is_kept():
        with monkeypatch.context() as moment:
            moment.setattr(os, "replace", replace)
            flash_core.download_to(downloads.Address.of(newer), downloads.folder(), "fw.bin",
                                   lambda line: None)

    core.when_started = a_newer_file_is_kept

    outcome = firmwares.flash("first")

    assert found == [OLDER], "while the older file was aside, the tool's copy was whole"
    assert outcome.ok and core.written() == [{"0x0": OLDER}]
    assert kept().read_bytes() == NEWER


@pytest.mark.parametrize("asks_for", ["the newer one", "the older one"])
def test_a_flash_that_begins_while_a_newer_file_takes_the_kept_ones_place_gets_one_whole(
        monkeypatch, asks_for):
    """The newer file is put in place by another thread, which the test holds at the moment
    the older file is aside. The flash asks for the file then, and waits for the store."""
    older, newer = build("v1", OLDER), build("v2", NEWER)
    serve(monkeypatch, {older["url"]: OLDER, newer["url"]: NEWER})
    flash_core.download_to(downloads.Address.of(older), downloads.folder(), "fw.bin",
                           lambda line: None)
    asked = newer if asks_for == "the newer one" else older
    firmwares = Firmwares(monkeypatch, first=Core(asked))
    aside, go, flash_asks = threading.Event(), threading.Event(), threading.Event()
    real_replace, real_lock, outcome = os.replace, flash_core._path_lock, []

    def replace(source, target):
        real_replace(source, target)
        if threading.current_thread() is keeping and same(source, kept()):
            aside.set()
            go.wait(60)

    waited = []

    class Asked:
        """The store's lock of a path. The flash asks for it while the newer file is kept, and
        notes whether it had to wait for it."""

        def __init__(self, lock):
            self.lock = lock

        def __enter__(self):
            if threading.current_thread() is not flashing:
                return self.lock.__enter__()
            free = self.lock.acquire(blocking=False)
            waited.append(not free)
            flash_asks.set()
            return free or self.lock.acquire()

        def __exit__(self, *failure):
            return self.lock.__exit__(*failure)

    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(flash_core, "_path_lock", lambda path: Asked(real_lock(path)))
    keeping = threading.Thread(target=lambda: flash_core.download_to(
        downloads.Address.of(newer), downloads.folder(), "fw.bin", lambda line: None))
    flashing = threading.Thread(target=lambda: outcome.append(firmwares.flash("first")))

    keeping.start()
    try:
        assert aside.wait(60), "the newer file did not reach the moment the older one is aside"
        flashing.start()
        assert flash_asks.wait(60), "the flash did not ask for the file"
        assert waited == [True], "the flash waited for the store while the older file was aside"
    finally:
        go.set()
        keeping.join(60)
        if flashing.ident:
            flashing.join(60)

    content = OLDER if asked is older else NEWER
    assert outcome[0].ok and firmwares.cores["first"].written() == [{"0x0": content}]
    record = downloads.record_of(str(kept()))
    assert (record.address, record.sha256) == (asked["url"], hashlib.sha256(content).hexdigest())


# -- the copy is made under the store's lock -------------------------------------------------------

def a_file_of_the_release(monkeypatch):
    """A build that is a file of its release, a newer release of it, and the download of the
    newer one under the same name."""
    older, newer = build("v1", OLDER), build("v2", NEWER)
    serve(monkeypatch, {older["url"]: OLDER, newer["url"]: NEWER})
    return Core(older), newer, "fw.bin", lambda: flash_core.download_to(
        downloads.Address.of(newer), downloads.folder(), "fw.bin", lambda line: None)


def a_member_of_the_builds_archive(monkeypatch):
    older_zip, newer_zip = archive(**{"board/app.bin": OLDER}), archive(**{"board/app.bin": NEWER})
    older = build("v1", older_zip, "board.zip", zip_member="app.bin")
    newer = build("v2", newer_zip, "board.zip", zip_member="app.bin")
    serve(monkeypatch, {older["url"]: older_zip, newer["url"]: newer_zip})
    return Core(older), newer, "board_app.bin", lambda: flash_core.download_and_extract(
        downloads.Address.of(newer), downloads.folder(), "board.zip", "app.bin", lambda line: None)


KEPT_AS = {"a file of the release": a_file_of_the_release,
           "a member of the build's archive": a_member_of_the_builds_archive}


def as_the_lock_is_let_go(monkeypatch, keep_the_newer) -> dict:
    """Keep the newer file, on a thread of its own, right after the flash lets go of the
    store's locks, and before the download the flash asked for returns. A member of an archive
    is held by the archive's lock and its own, and the newer file is kept once both are let go."""
    real_lock, seen, held = flash_core._path_lock, {}, []

    class LetGo:
        def __init__(self, lock):
            self.lock = lock

        def __enter__(self):
            if threading.current_thread() is threading.main_thread():
                held.append(self)
            return self.lock.__enter__()

        def __exit__(self, *failure):
            self.lock.__exit__(*failure)
            if threading.current_thread() is not threading.main_thread():
                return
            held.remove(self)
            if not held and not seen:
                keeper = threading.Thread(target=keep_the_newer)
                keeper.start()
                keeper.join(60)
                seen["kept"] = not keeper.is_alive()

    monkeypatch.setattr(flash_core, "_path_lock", lambda path: LetGo(real_lock(path)))
    return seen


def while_the_copy_is_made(monkeypatch, keep_the_newer) -> dict:
    """Start keeping the newer file, on a thread of its own, when the flash begins to copy the
    kept one, and go on with the copy once that thread waits for the store's lock or is done.
    It is waited for when the flash has ended."""
    real_lock, real_copy, seen = flash_core._path_lock, flash_core.copy_into, {}
    said: queue.Queue = queue.Queue()

    class Asked:
        def __init__(self, lock):
            self.lock = lock

        def __enter__(self):
            if threading.current_thread() is threading.main_thread():
                return self.lock.__enter__()
            if not self.lock.acquire(blocking=False):
                said.put("waits")
                self.lock.acquire()
            return True

        def __exit__(self, *failure):
            return self.lock.__exit__(*failure)

    def keeping():
        keep_the_newer()
        said.put("done")

    def copying(path, folder):
        if not seen:
            seen["keeper"] = threading.Thread(target=keeping)
            seen["keeper"].start()
            seen["while the copy was made"] = said.get(timeout=60)
        return real_copy(path, folder)

    monkeypatch.setattr(flash_core, "_path_lock", lambda path: Asked(real_lock(path)))
    monkeypatch.setattr(flash_core, "copy_into", copying)
    return seen


MOMENTS = {"as the lock is let go": as_the_lock_is_let_go,
           "while the copy is made": while_the_copy_is_made}


@pytest.mark.parametrize("moment", sorted(MOMENTS))
@pytest.mark.parametrize("kept_as", sorted(KEPT_AS))
def test_a_newer_file_kept_at_a_moment_after_the_download_is_not_what_the_flash_writes(
        monkeypatch, kept_as, moment):
    """The download a flash asks for gives a copy, made while the store's lock is held. A
    newer file kept under the same name once the lock is let go, or while the copy is made,
    is not in that copy."""
    core, newer, name, keep_the_newer = KEPT_AS[kept_as](monkeypatch)
    firmwares = Firmwares(monkeypatch, first=core)
    seen = MOMENTS[moment](monkeypatch, keep_the_newer)

    outcome = firmwares.flash("first")
    if "keeper" in seen:
        seen["keeper"].join(60)

    assert outcome == FlashOutcome(True, wrote=True, chip="esp32")
    assert core.written() == [{"0x0": OLDER}], "the flash wrote the release it chose"
    assert seen.get("kept", True) and seen.get("while the copy was made", "waits") == "waits", (
        "the newer file was kept at that moment, or waited for the store while it was copied")
    assert kept(name).read_bytes() == NEWER
    assert downloads.record_of(str(kept(name))).address.startswith(address("v2", ""))


def test_a_flash_takes_copies_on_its_own_thread_and_no_other(monkeypatch, tmp_path):
    """While one flash takes copies, a download on another thread is handed the kept file,
    and puts nothing in that flash's folder."""
    serve(monkeypatch, {address("v1"): OLDER})
    folder = tmp_path / "the folder of a flash"
    folder.mkdir()
    inside, ended = threading.Event(), threading.Event()

    def a_flash_that_takes_copies():
        with flash_core.copies_into(str(folder)):
            inside.set()
            ended.wait(60)

    flash = threading.Thread(target=a_flash_that_takes_copies)
    flash.start()
    try:
        assert inside.wait(60), "the flash did not begin"
        given = flash_core.download_to(downloads.Address.of(build("v1", OLDER)),
                                       downloads.folder(), "fw.bin", lambda line: None)
    finally:
        ended.set()
        flash.join(60)

    assert same(given, kept()) and os.listdir(folder) == []


def test_two_flashes_on_two_threads_each_take_their_own_copies(monkeypatch):
    """Each flash is held on its way into its download until the other one is in its own:
    the first goes on once the second has begun to take copies, and the second once the first
    has ended. The second fetches a newer release of the same build."""
    older, newer = build("v1", OLDER), build("v2", NEWER)
    serve(monkeypatch, {older["url"]: OLDER, newer["url"]: NEWER})
    firmwares = Firmwares(monkeypatch, first=Core(older), second=Core(newer))
    first_in, second_in, first_ended = threading.Event(), threading.Event(), threading.Event()
    real_lock, outcomes, held = flash_core._path_lock, {}, {}

    def path_lock(path):
        hold = held.pop(threading.current_thread().name, None)
        if hold:
            hold()
        return real_lock(path)

    def flashing(name, then=None):
        outcomes[name] = firmwares.flash(name)
        if then:
            then.set()

    held["first"] = lambda: (first_in.set(), second_in.wait(60))
    held["second"] = lambda: (second_in.set(), first_ended.wait(60))
    monkeypatch.setattr(flash_core, "_path_lock", path_lock)
    first = threading.Thread(target=flashing, args=("first", first_ended), name="first")
    second = threading.Thread(target=flashing, args=("second",), name="second")

    first.start()
    try:
        assert first_in.wait(60), "the first flash did not reach its download"
        second.start()
    finally:
        first.join(60)
        if second.ident:
            second.join(60)

    assert outcomes == {"first": FlashOutcome(True, wrote=True, chip="esp32"),
                        "second": FlashOutcome(True, wrote=True, chip="esp32")}
    assert firmwares.cores["first"].written() == [{"0x0": OLDER}]
    assert firmwares.cores["second"].written() == [{"0x0": NEWER}]
    folders = [Path(firmwares.cores[name].paths()[0]).parent for name in ("first", "second")]
    assert folders[0] != folders[1] and Path(downloads.folder()) not in folders, (
        "each flash wrote a copy in a folder of its own")


# -- the folders flashes left ----------------------------------------------------------------------

A_DAY = 24 * 60 * 60
#: The folders the app makes for its flashes, as ``tempfile`` names them: the name, then eight
#: signs of ``abcdefghijklmnopqrstuvwxyz0123456789_`` (``tempfile._RandomNameSequence``).
FLASHES = ("cc-flash-a1b2c3d4", "cc-file-zz_09xyz", "cc-flipper-fw-00000000",
           "cc_nrf_dfu_k3_m4n5p", "suicide_stage_ab12cd34")


def left(temp: Path, name: str, age: float) -> Path:
    """A folder in the temp folder, last changed *age* seconds ago, with a copy of a firmware
    in it."""
    folder = temp / name
    folder.mkdir()
    (folder / "mine.bin").write_bytes(b"A COPY OF A FIRMWARE OF THE PERSON'S OWN")
    then = time.time() - age
    os.utime(folder, (then, then))
    return folder


def a_flash_of_a_build(monkeypatch) -> FlashOutcome:
    firmwares, _profile = a_full_flash(monkeypatch)
    return firmwares.flash("first")


def a_flash_of_a_file_of_ones_own(monkeypatch) -> FlashOutcome:
    from src.core import firmware_files

    shutil.rmtree(firmware_files.folder())
    whole = merged_image_bytes(chip="esp32", flash_size_bytes=4 * MIB)[0]
    firmware_files.take("mine.bin", len(whole), io.BytesIO(whole).read)
    monkeypatch.setattr(flash_core, "_run_stream", lambda argv, on_line, **_kwargs: 0)
    return FlashEngine().flash_file_outcome("PORT-OF-A-TEST", "mine.bin")


BEGINS = {"a flash of a build": a_flash_of_a_build,
          "a flash of a file of one's own": a_flash_of_a_file_of_ones_own}


@pytest.mark.parametrize("begins", sorted(BEGINS))
def test_folders_that_flashes_left_more_than_a_day_ago_are_removed_when_a_flash_begins(
        monkeypatch, temp, begins):
    old = [left(temp, name, 2 * A_DAY) for name in FLASHES]
    just_older = left(temp, "cc-flash-justold1", A_DAY + 60)
    just_younger = left(temp, "cc-flash-justyung", A_DAY - 60)
    of_an_hour = left(temp, "cc-file-anhour00", 3600)
    others = [left(temp, name, 2 * A_DAY) for name in (
        "cc-flash-", "cc-flash-a1b2c3d", "cc-flash-a1b2c3d4e", "cc-flash-QWERTYUI",
        "cc-file-my.notes", "my-cc-flash-a1b2c3d4", "cc-app-a1b2c3d4", "anything-else")]
    a_file = temp / "cc-flash-afile123"
    a_file.write_bytes(b"A FILE, NOT A FOLDER")
    os.utime(a_file, (time.time() - 2 * A_DAY,) * 2)

    assert BEGINS[begins](monkeypatch).ok

    assert [folder for folder in (*old, just_older) if folder.exists()] == []
    assert just_younger.exists() and of_an_hour.exists(), "a folder of a day or less stays"
    assert all(folder.exists() for folder in others), "and so does one of any other name"
    assert a_file.exists()
    assert sorted(os.listdir(temp)) == sorted(
        path.name for path in (just_younger, of_an_hour, *others, a_file))


def test_a_folder_of_a_flash_that_is_a_day_old_to_the_second_stays(monkeypatch, temp):
    """The clock stands still for the flash, so that the folder is a day old and not more."""
    now = float(int(time.time()))
    monkeypatch.setattr(time, "time", lambda: now)
    of_a_day = left(temp, "cc-flash-oneday00", A_DAY)
    a_second_more = left(temp, "cc-flash-oneday01", A_DAY + 1)

    assert a_flash_of_a_build(monkeypatch).ok

    assert of_a_day.exists() and not a_second_more.exists()


def test_a_folder_a_flash_left_that_cannot_be_removed_changes_nothing(monkeypatch, temp):
    held, *removed = [left(temp, name, 2 * A_DAY) for name in FLASHES]
    real_rmtree, tried = shutil.rmtree, []

    def removing(path, *args, **options):
        if Path(path) == held:
            tried.append(path)
            raise PermissionError(13, "The process cannot access the file because it is being "
                                      "used by another process", str(path))
        return real_rmtree(path, *args, **options)

    monkeypatch.setattr(shutil, "rmtree", removing)
    firmwares, _profile = a_full_flash(monkeypatch)

    outcome = firmwares.flash("first")

    assert outcome == FlashOutcome(True, wrote=True, chip="esp32")
    assert tried and held.exists() and not any(folder.exists() for folder in removed)
    assert not any(held.name in message for message in firmwares.said["first"]), (
        "nothing of it is said to the person")


def a_dead_mans_switch_bundle(monkeypatch, tmp_path) -> tuple:
    """The flash of a Dead Man's Switch bundle, which copies each image into a folder of its
    own and checks it there. esptool is stood in for."""
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "app.bin").write_bytes(APP)
    (bundle / "bundle.json").write_text(json.dumps({
        "schema": "suicide-marauder/bundle@1", "chip": "esp32", "files": [
            {"file": "app.bin", "offset_hex": "0x10000",
             "sha256": hashlib.sha256(APP).hexdigest()}]}), encoding="utf-8")
    started = []
    monkeypatch.setattr(flash_core, "_run_stream",
                        lambda argv, on_line, **_kwargs: started.append(list(argv)) or 0)
    return (lambda: flash_core.flash_suicide("PORT-OF-A-TEST", "esp32", str(bundle),
                                             lambda line: None),
            lambda: started[0][-1], flash_core.__name__)


def a_flipper_package(monkeypatch, tmp_path) -> tuple:
    """The flash of a Flipper package by qflipper_tool, which takes the firmware out of the
    package into a folder of its own. qFlipper-cli is stood in for."""
    from src.core import qflipper_tool

    package = tmp_path / "f7-update.tgz"
    with tarfile.open(package, "w:gz") as tar:
        info = tarfile.TarInfo("f7-update/firmware.dfu")
        info.size = len(b"DFU OF A TEST")
        tar.addfile(info, io.BytesIO(b"DFU OF A TEST"))
    monkeypatch.setattr(qflipper_tool, "find_qflipper", lambda *a, **k: qflipper_tool.QFlipperTools(
        cli="qFlipper-cli", gui=None, source="provisioned"))
    started = []
    return (lambda: qflipper_tool.flash_bundle(
                str(package), lambda line: None,
                runner=lambda argv, on_line, **_kwargs: started.append(list(argv)) or 0),
            lambda: started[0][4], qflipper_tool.__name__)


#: The flashes that make a folder of their own outside the engine, which cannot reach them.
OUTSIDE = {"a Dead Man's Switch bundle": a_dead_mans_switch_bundle,
           "a Flipper package by qflipper_tool": a_flipper_package}


@pytest.mark.parametrize("flash", sorted(OUTSIDE))
def test_a_flash_outside_the_engine_makes_its_folder_under_a_name_of_the_list(
        monkeypatch, tmp_path, temp, flash):
    flashing, handed, _logger = OUTSIDE[flash](monkeypatch, tmp_path)

    assert flashing() == 0
    folder = Path(handed()).parent
    assert folder.parent == temp and flash_engine._A_FLASHS_FOLDER.fullmatch(folder.name), (
        "a folder of it that is left is removed a day later")
    assert os.listdir(temp) == []


@pytest.mark.parametrize("flash", sorted(OUTSIDE))
def test_a_folder_of_a_flash_outside_the_engine_that_cannot_be_removed_is_logged(
        monkeypatch, tmp_path, temp, caplog, flash):
    import logging

    flashing, _handed, logger = OUTSIDE[flash](monkeypatch, tmp_path)
    real_rmtree, left = shutil.rmtree, []

    def held(path, *args, ignore_errors=False, **options):
        if Path(path).parent != temp:
            return real_rmtree(path, *args, ignore_errors=ignore_errors, **options)
        left.append(str(path))
        if not ignore_errors:
            raise PermissionError(13, "The process cannot access the file because it is being "
                                      "used by another process", str(path))

    monkeypatch.setattr(shutil, "rmtree", held)
    with caplog.at_level(logging.WARNING, logger):
        assert flashing() == 0

    assert len(left) == 1 and os.listdir(temp) == [os.path.basename(left[0])]
    assert [record.getMessage() for record in caplog.records] == [
        f"the folder {left[0]} of a flash could not be removed, and is left"]


def test_a_left_folder_that_is_gone_when_its_turn_comes_is_passed_over(monkeypatch, temp):
    """Two flashes that begin together both find the folders earlier flashes left, and one
    removes a folder before the other comes to it. Whichever folder the other comes to first
    is gone, and it removes the rest."""
    old = [left(temp, name, 2 * A_DAY) for name in FLASHES]
    real_rmtree, gone_already = shutil.rmtree, []

    def removing(path, *args, **options):
        if Path(path).parent == temp and not gone_already:
            gone_already.append(path)
            real_rmtree(path, *args, **options)
            raise FileNotFoundError(errno.ENOENT, "The system cannot find the path specified",
                                    str(path))
        return real_rmtree(path, *args, **options)

    monkeypatch.setattr(shutil, "rmtree", removing)
    firmwares, _profile = a_full_flash(monkeypatch)

    assert firmwares.flash("first") == FlashOutcome(True, wrote=True, chip="esp32")
    assert gone_already and [folder for folder in old if folder.exists()] == []


def test_a_link_with_the_name_of_a_flashs_folder_is_not_followed(monkeypatch, tmp_path, temp):
    """A link or a junction in the temp folder can have the name of a flash's folder and
    point at a folder of the person's own. Nothing in that folder is removed. The flash's
    clock is two days on: Windows gives a junction the time it was made, which cannot be set
    on the junction itself."""
    mine = tmp_path / "a folder of the person's own"
    mine.mkdir()
    (mine / "notes.txt").write_bytes(b"the person's own notes")
    link = temp / "cc-flash-l1nk0000"
    try:
        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str(mine), str(link))
        else:
            os.symlink(mine, link, target_is_directory=True)
    except OSError:
        pytest.skip("this account may not make a link")
    later = time.time() + 2 * A_DAY
    monkeypatch.setattr(time, "time", lambda: later)
    firmwares, _profile = a_full_flash(monkeypatch)

    assert firmwares.flash("first") == FlashOutcome(True, wrote=True, chip="esp32")
    assert (mine / "notes.txt").read_bytes() == b"the person's own notes"


#: Why the temp folder cannot be listed: this account may not, or it is gone.
NOT_LISTED = {"may not": lambda path: PermissionError(13, "Access is denied", path),
              "is gone": lambda path: FileNotFoundError(
                  errno.ENOENT, "The system cannot find the path specified", path)}


@pytest.mark.parametrize("why", sorted(NOT_LISTED))
def test_a_temp_folder_that_cannot_be_listed_changes_nothing(monkeypatch, temp, why):
    real_scandir = os.scandir

    def listing(path="."):
        if Path(path) == temp:
            raise NOT_LISTED[why](str(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", listing)
    firmwares, _profile = a_full_flash(monkeypatch)

    assert firmwares.flash("first") == FlashOutcome(True, wrote=True, chip="esp32")
