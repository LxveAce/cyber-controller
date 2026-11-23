"""A flash writes a copy of its own of every file, made while nothing can replace the kept file.

The esptool path and a tool that is not esptool, with the real download functions under them.
The board, the firmware's release and the tools are stood in for, and so is GitHub
(``tests/github_stand_in.py``): no tool is started, no port is opened and nothing is fetched.
A stand-in for a tool reads the files it is handed when it is started, as esptool does: it
opens them when it reads its command line.
"""
from __future__ import annotations

import hashlib
import io
import os
import shutil
import tempfile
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
        self.when_started()
        files = {**(support or {}), app_offset: app_path}
        self.handed.append({place: (path, Path(path).read_bytes())
                            for place, path in files.items()})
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

    def run(argv, on_line):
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

    def run(argv, on_line):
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


@pytest.mark.parametrize("caller", sorted(CALLERS))
def test_a_folder_that_cannot_be_removed_is_left_and_the_answer_stays(
        monkeypatch, temp, caplog, the_boards_table, caller):
    """A scanner can hold a file open just after a tool read it, and Windows does not remove a
    folder with such a file in it. The board was written all the same."""
    import logging

    flash, outcome = CALLERS[caller]
    firmwares, profile = flash(monkeypatch)
    if "backend" in profile:
        monkeypatch.setattr(flash_core, "_run_stream", lambda argv, on_line: 0)
    left = []

    def held(path, *args, **options):
        left.append(path)
        raise PermissionError(13, "The process cannot access the file because it is being used "
                                  "by another process", str(path))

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
                        lambda argv, on_line: started.append(list(argv)) or 0)

    assert firmwares.flash("first", backend="cc2538_bsl").ok
    handed = Path(started[0][-1])
    assert handed.name == kept_as and kept(kept_as).is_file()
    assert handed.parent != Path(downloads.folder()), "the copy, and not the kept file"
