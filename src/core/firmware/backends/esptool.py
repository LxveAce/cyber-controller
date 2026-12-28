"""esptool, for the ESP32 and ESP8266 families. The app brings it."""
from __future__ import annotations

import sys
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

from src.core import firmware_file, flash_core
from src.core.firmware.backend import Asked, Backend, FromPackage, Planned, Program, bundled
from src.core.firmware.outcome import Refused
from src.core.firmware.plan import Arg, Build, Expect, File, FileRef, FromBoard, Port, RunTool
from src.core.firmware.schema import BootSet, FlashFreq, Images, NotFixed, TreeBoot


@dataclass(frozen=True, slots=True)
class Options:
    #: "full" writes the boot files and the app, "app" the app alone.
    mode: Literal["full", "app"] = "full"
    #: The flash frequency to write with, by the chip.
    freq_by_chip: Mapping[str, FlashFreq] = MappingProxyType({})


BACKEND = Backend(
    "esptool", "esptool bundled", offered=True, options=Options, find=bundled,
    version=FromPackage("esptool"))

_BAUD = 921600
_TABLE_AT, _TABLE_BYTES = 0x8000, 0xC00
_BOARDS_TABLE = "the board's partition table"
_FIRST_4_MB, _4_MB = "first 4 MB of the flash", 0x400000
_NAMES_OF_5 = {**flash_core._COMMANDS_OF_5, **flash_core._OPTIONS_OF_5,
               "default_reset": "default-reset", "hard_reset": "hard-reset"}


def installed() -> Program:
    """The esptool that this app runs, for the plan's ``programs``. Its version is read from the
    package, so nothing is started."""
    # The packaged app has no Python beside it: it runs the esptool that is inside it.
    here = ("--_run-esptool",) if getattr(sys, "frozen", False) else ("-m", "esptool")
    return Program((sys.executable, *here), "bundled", flash_core.esptool_version() or "")


def plan_flash(asked: Asked) -> Planned | Refused:
    """The write of a firmware. Without a build, only what refuses the flash whatever the build
    is."""
    job, image, build = asked.job, asked.image, asked.build
    chip, board = asked.chip, asked.board

    def refused(reason: str, why: str, try_mode: str = "") -> Refused:
        return Refused(reason, why, try_mode=try_mode, chip=chip)

    if not asked.program.start:
        return refused(flash_core.tool_not_started("esptool"), "no tool")
    unsized = board is not None and not board.flash_mb
    whole, alone = image.model == "merged-single-bin", asked.mode == "app"
    boots = whole or _has_boot_files(image, chip) or bool(build and build.support_members)
    if alone and asked.erase_first:
        return refused(
            "Nothing was written. An app alone cannot be flashed with the whole flash erased "
            "first. Ask for a full flash, or leave the erase out.", "mode",
            "full" if boots else "")
    if alone and whole:
        return refused(
            "Nothing was written. This firmware comes as one whole image, so there is no app "
            "alone to write. Flash it in full.", "mode", "full")
    # A build can bring its own, so without one this is told only where the profile has a list of
    # the chips there are boot files for.
    if not alone and chip and not boots and (build or image.support_files):
        return refused(
            f"Nothing was written. The profile has no boot files for "
            f"{flash_core.chip_label(chip)}. App only requires a board already running this "
            "firmware. For a first installation, check the board maker's documentation.",
            "no boot files", "app")
    # Before a build is looked at, since none gets a full flash past a board that tells no size.
    # With a backup first the size is decided after the build, as 4 MB are read before that stop.
    # Here nothing is read, so there is nothing to spare the person by asking for the build first.
    if unsized and not alone and not whole and not job.pre_backup:
        return refused(
            "Nothing was written. The board did not say how much flash it has, so the app cannot "
            "tell whether the partition table of a full flash fits it, and a table that reaches "
            "past the end of the flash leaves a board that does not start. Reconnect the board "
            "and try again, or flash the app alone to a board already running this firmware.",
            "no flash size", "app")
    if build is None:
        return Planned((), None)

    app = FileRef(
        firmware_file.WHOLE if whole else firmware_file.APP,
        Expect(firmware_file.WHOLE if whole else firmware_file.APP, chip, build.pin),
        _kept_as(build.url, build.member) if build.member else build.name,
        build.url, member=build.member, size=build.size, digest=build.digest)
    placed = (_where_the_board_has_it(asked, app, "full" if boots else "") if alone
              else _in_full(asked, app, whole))
    if isinstance(placed, Refused):
        return placed
    if unsized and job.pre_backup:
        # After all that refuses the flash: a person who has to change the request is told so at
        # once, and does not wait for a read of 4 MB first.
        return Planned((), refused(
            "Pre-flash backup did not pass: The size of the flash could not be read, so 4 MB were "
            "read. If the board has more, this backup is cut short. Nothing was written.",
            "no flash size"), (_backup(asked, hex(_4_MB), _FIRST_4_MB),))
    reads: list[RunTool] = []
    if job.pre_backup:
        size = hex(board.flash_mb * 1024 * 1024) if board else FromBoard("flash size")
        reads.append(_backup(asked, size, "backup"))
    if alone:
        reads.append(_start(asked, "reads board", "read_flash", hex(_TABLE_AT),
                            hex(_TABLE_BYTES), File(_BOARDS_TABLE)))
    freq = asked.options.freq_by_chip.get(chip)
    write = _start(
        asked, "writes board", "--baud", str(asked.baud or _BAUD), "--before", "default_reset",
        "--after", "hard_reset", "write_flash", "-z", "--flash_size", "detect",
        *(("--flash_freq", freq) if freq else ()),
        *(("--erase-all",) if asked.erase_first else ()),
        *(word for at, file in placed for word in (at, File(file.role))))
    return Planned(tuple(file for _at, file in placed), write, tuple(reads))


def _start(asked: Asked, touches: Literal["reads board", "writes board"], *words: Arg) -> RunTool:
    major = asked.program.version.partition(".")[0]
    if major.isdecimal() and int(major) >= 5:
        # esptool 5 warns about each old name. An older one, or one that is not known, takes them.
        words = tuple(_NAMES_OF_5.get(word, word) if isinstance(word, str) else word
                      for word in words)
    return RunTool(asked.program, ("--chip", asked.chip, "--port", Port(), *words), touches)


def _backup(asked: Asked, size: Arg, role: str) -> RunTool:
    return _start(asked, "reads board", "--baud", str(_BAUD), "read_flash", "0x0", size, File(role))


_Placed = list[tuple[Arg, FileRef]]


def _where_the_board_has_it(asked: Asked, app: FileRef, try_mode: str) -> _Placed | Refused:
    """The app at the place that the board's own table gives it, with the data emptied that says
    which slot the board starts, so that it starts this one."""
    place = asked.board.place if asked.board else None
    if isinstance(place, firmware_file.NoPlace):
        then = ("Flash this firmware in full first." if try_mode
                else "Set the board up with the firmware's own installer first.")
        return Refused(
            f"Nothing was written. An app alone would not start on the board on <port>: "
            f"{place.why}. {then}", "no place", try_mode=try_mode, chip=asked.chip)
    emptied = FileRef("boot data", Expect("boot data"), "which-slot-emptied",
                      size=firmware_file.SLOT_DATA_BYTES)
    if place is None:
        return [(FromBoard("slot data place"), emptied), (FromBoard("app place"), app)]
    at_app = [(hex(place.offset), app)]
    return at_app if place.which_slot is None else [(hex(place.which_slot), emptied), *at_app]


def _in_full(asked: Asked, app: FileRef, whole: bool) -> _Placed | Refused:
    offset = asked.image.app_offset if asked.build.offset is None else asked.build.offset
    if isinstance(offset, NotFixed):
        return Refused("Nothing was written. The place of this firmware on the board is still to "
                       "be confirmed.", "no place", chip=asked.chip)
    at = hex((0 if whole else 0x10000) if offset is None else offset)
    if whole:
        return [(at, app)]
    boots = _boot_files(asked)
    return boots if isinstance(boots, Refused) else [*boots, (at, app)]


def _has_boot_files(image: Images, chip: str) -> bool:
    support = image.support_files
    if not isinstance(support, TreeBoot):
        return support is not None
    pinned = support.by_board.sets if support.by_board else ()
    return (support.support_dir_by_chip is None or chip in support.support_dir_by_chip
            or any(boots.chip == chip for boots in pinned))


def _boot_files(asked: Asked) -> _Placed | Refused:
    """What the board starts from, each file at its place: those the build brings, those pinned
    for its board, or those of the firmware's repository for its chip."""
    build, chip, support = asked.build, asked.chip, asked.image.support_files

    def refused(words: str) -> Refused:
        return Refused(f"Nothing was written. {words}", "no boot files", try_mode="app",
                       chip=chip)

    if build.support_members:
        return [(hex(at), FileRef(
            _role_of(member), Expect(_role_of(member), chip), _kept_as(build.url, member),
            build.url, member=member, size=build.size, digest=build.digest))
            for member, at in build.support_members]
    if not isinstance(support, TreeBoot):
        return refused("The boot files of this firmware cannot be planned yet.")
    pinned = support.by_board
    boots = next((each for each in pinned.sets
                  if build.board in each.boards and each.chip == chip), None) if pinned else None
    if boots:
        return _pinned_for(build, asked, boots)
    folder = "" if support.support_dir_by_chip is None else support.support_dir_by_chip.get(chip)
    if folder is None:
        return refused(
            f"The boot files for {flash_core.chip_label(chip)} are pinned for each board, and "
            "this build names none of the boards. Choose the build for this board, or flash the "
            "app alone to a board already running this firmware.")
    parts = [
        ("bootloader", support.bootloader_path, f"{chip}_bootloader.bin",
         int(flash_core._bootloader_offset(chip), 16)),
        ("partition table", support.partitions_path, f"{chip}_partitions.bin",
         support.partitions_offset)]
    if support.include_boot_app0 and support.boot_app0_path:
        if support.boot_app0_offset is None:
            return refused(
                "This firmware has a boot data file, and its profile does not say where on the "
                "board that file goes. Flash the app alone to a board already running this "
                "firmware.")
        parts.append(("boot data", support.boot_app0_path, "boot_app0.bin",
                      support.boot_app0_offset))
    placed: _Placed = []
    for role, path, name, at in parts:
        first, *others = (
            f"{support.raw_base.format(branch=branch).rstrip('/')}/"
            f"{path.format(dir=folder).lstrip('/')}" for branch in support.branches)
        placed.append((hex(at), FileRef(
            role, Expect(role, chip), f"{asked.job.profile}_{name}", first,
            tuple(others))))
    return placed


def _pinned_for(build: Build, asked: Asked, boots: BootSet) -> _Placed | Refused:
    pinned, needs = asked.image.support_files.by_board, boots.flash_chip.size_mb
    has = asked.board.flash_mb if asked.board else None
    if build.release != pinned.release:
        of = f"is of {build.release}" if build.release else "is of a release the app does not know"
        return Refused(
            f"Nothing was written. The boot files the app pins for {build.board} are those of "
            f"{pinned.release}, and this build {of}. A partition layout of one release is not "
            "written with the app of another. Flash the app alone to a board already running "
            "this firmware.", "another release", chip=asked.chip)
    if has and has < needs:
        return Refused(
            f"Nothing was written. The boot files of {build.board} are made for {needs}MB of "
            f"flash, and this board has {has}MB, so it would not start. Choose the build for this "
            "board, or flash the app alone to a board already running this firmware.",
            "too small", chip=asked.chip)
    archive = pinned.archive
    placed: _Placed = []
    for file in boots.files:
        role = _role_of(file.part)
        member = pinned.member.format(board=build.board, part=file.part)
        placed.append((hex(file.offset), FileRef(
            role, Expect(role, asked.chip, file.sha256), _kept_as(archive.url, member),
            archive.url, member=member, size=archive.size, digest=archive.digest)))
    return placed


def _role_of(name: str) -> str:
    """What a boot file is, by its name."""
    name = name.lower()
    if "bootloader" in name:
        return "bootloader"
    if "partition" in name:
        return "partition table"
    if any(part in name for part in ("boot_app0", "ota-data", "ota_data")):
        return "boot data"
    return name


def _kept_as(url: str, member: str) -> str:
    """The name on this computer of *member* of the archive at *url*."""
    archive = url.rpartition("/")[2].rpartition(".")[0]
    return f"{archive}_{member.rpartition('/')[2]}"
