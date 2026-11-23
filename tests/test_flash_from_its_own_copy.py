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
import shutil
import tempfile
import zipfile
from pathlib import Path

import conftest
import pytest

from src.core import downloads, flash_core, flash_engine
from src.core.flash_engine import FirmwareProfile, FlashEngine, FlashOutcome
from tests.esp_image_vectors import MIB, esp_image_bytes, merged_image_bytes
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

    def __init__(self, *builds, boot: dict | None = None):
        self.builds, self.boot = list(builds), boot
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
        return 0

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
