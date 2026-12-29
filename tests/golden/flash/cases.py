"""What a flash can be asked for, and what it hands its tools: the cases of the record.

This holds data and rules, and imports nothing from ``src``. What runs a case is ``record``.
"""
from __future__ import annotations

import re
from typing import NamedTuple, Sequence


class Listing(NamedTuple):
    """A release as GitHub lists it."""

    tag: str
    files: tuple[dict, ...]        # name, updated_at, browser_download_url


class Board(NamedTuple):
    chip: str                      # "" when it could not be read
    flash_mb: int | None           # None when the board did not say
    table: str = "two slots"       # what its partition table gives, one of DIMENSIONS["table"]


class Request(NamedTuple):
    job: str = "flash"             # "flash", "backup", "restore", "erase", "file", "drive"
    build: str = ""                # the build a person named, "" for none
    mode: str = "full"             # or "app"
    baud: int = 921600             # any other is one that a person saved
    erase_first: bool = False
    backup_first: bool = False
    uf2_drive: str = ""            # one of DIMENSIONS["uf2_drive"]
    file: str = ""                 # a kept file or a backup, by the name of its stand-in
    place: str | None = None       # where a file goes in the flash, or the drive of an image
    image_check: str = ""          # what differs when a local drive image is checked


class Computer(NamedTuple):
    programs: tuple[str, ...] = ()                # what a search of PATH finds
    switches: tuple[tuple[str, str], ...] = ()    # those of the five that are set
    platform: str = "Windows"                     # or "Linux", "Darwin"
    network: str = "asked"                        # or what is kept, where GitHub is out of reach
    served: str = "as listed"                     # or what is wrong with a file of the release
    package: str = "made"                         # how the computer's package step ends


class Case(NamedTuple):
    key: str
    profile: str                   # its id, or a path under tests to one made for a record
    listing: str
    board: Board
    request: Request
    computer: Computer


class Variant(NamedTuple):
    """The esptool that is installed, and whether the app runs as a packaged program."""

    major: int
    packaged: bool


#: The one variant a case is stored in. The others are made of it (``as_variant``).
STORED = Variant(4, False)
VARIANTS = tuple(Variant(major, packaged) for major in (4, 5) for packaged in (False, True))


class File(NamedTuple):
    place: str                     # "0x10000", a drive, or "" for a file with no place
    role: str                      # "app", "bootloader", "partition table", "boot data", ...
    name: str                      # the name of the file that was handed over
    source: str                    # the address it came from, or "" for one the app made
    pin: str                       # the SHA-256 the profile pins, or ""


class Start(NamedTuple):
    program: tuple[str, ...]       # ("<python>", "-m", "esptool")
    args: tuple[str, ...]          # each file as "<role>", the port as "PORTX"
    touches: str                   # "computer", "board read", "board write"
    environment: dict[str, str]    # only what the app adds or changes


class Handed(NamedTuple):
    starts: tuple[Start, ...]
    files: tuple[File, ...]        # those of the write, in order
    refused: dict | None           # message, choose_from (names), mode, try_mode, not_read
    label: str = ""                # the danger label of the firmware, "" for none


class Build(NamedTuple):
    name: str
    chip: str


#: Every chip esptool can say it found, in the order the app asks for them.
CHIPS = ("esp32c61", "esp32h21", "esp32s31", "esp32c2", "esp32c3", "esp32c5", "esp32c6",
         "esp32e22", "esp32h2", "esp32h4", "esp32p4", "esp32s2", "esp32s3", "esp8266", "esp32")
MODES = ("full", "app")
#: Too small for every stand-in partition table, which all end above 2 MB.
TOO_SMALL_MB = 2
#: What a board has where the profile's boot files name no size.
USUAL_MB = 4
SAVED_BAUD = 460800
#: No release has a build of this name.
NO_SUCH_BUILD = "no_such_build.bin"
#: After the name of a listing: the same files under a tag that came after.
LATER = " under a later tag"
#: The copy that is kept is of another release than the list that is kept.
KEPT_FROM_ANOTHER = "kept from another release"
#: What was kept by a run before has other bytes now. Every other way a file is wrong is one in
#: which it comes.
KEPT_ALTERED = "the kept copies altered"
WHOLE_FOR_AN_APP = "a whole image for an app"
LIST_ONLY = "only the list answers"
MEMBER_TWICE = "member twice"
MEMBER_MISSING = "member missing"
#: The folder in a switch's value: its program is not there, or is a Realtek tool with no loader.
GONE, NO_LOADER = "gone/", "no-loader/"
#: A person's Realtek bundle without its last file.
NOT_WHOLE = "bundle-not-whole"

#: The variables of the environment by which a person tells the app where a tool is, or lets it
#: fetch one.
SWITCHES = ("CC_QFLIPPER_AUTOFETCH", "CC_QFLIPPER", "CC_QFLIPPER_DIR", "CYBERC_AMEBAD_TOOL",
            "RTLTOOL_HOME")
#: How a person names a build.
NONE_NAMED, WHOLE_NAME, PART_OF_A_NAME = "none named", "the whole name", "part of a name"
OF_ANOTHER_CHIP, NOT_IN_THE_RELEASE = "a build of another chip", "no build of the release"

LOCAL_IMAGES = {
    "os": ("", "wrong digest", "wrong size", "another drive", "no open callback"),
    "tails": ("", "wrong digest", "missing file", "no confirmation", "no checksum",
              "signature unavailable"),
}
IMAGE_FILES = ("arch.iso", "tails.img", "tails.iso")

#: Every input a flash reads, with every value it may take. The profile is none of them: a
#: folder says which profiles it records.
DIMENSIONS: dict[str, tuple] = {
    "image_check": tuple(dict.fromkeys(v for checks in LOCAL_IMAGES.values() for v in checks)),
    "listing": ("the release", "a later tag", "no listing"),
    "chip": (*CHIPS, ""),
    "flash_mb": (None, TOO_SMALL_MB, 4, 8, 16),
    "table": ("two slots", "one app", "slots elsewhere", "slots too small", "unreadable"),
    "job": ("flash", "backup", "restore", "erase", "file", "drive"),
    "build": (NONE_NAMED, WHOLE_NAME, PART_OF_A_NAME, OF_ANOTHER_CHIP, NOT_IN_THE_RELEASE),
    "mode": MODES,
    "baud": (921600, SAVED_BAUD),
    "erase_first": (False, True),
    "backup_first": (False, True),
    "uf2_drive": ("", "none", "two, none chosen", "the second of two", "one that is gone"),
    "file": ("", "app.bin", "whole-image.bin", "app-for-another-chip.bin", "raw.bin",
             "backup.bin", "backup-of-another-chip.bin", "firmware.hex", "firmware.uf2",
             "firmware.dfu", "dfu-package.zip", "flipper-package.tgz", "bundle", NOT_WHOLE),
    "place": (None, "0x210000", "drive one", "drive two"),
    "programs": ("", "adafruit-nrfutil", "nrfutil", "cc2538-bsl", "cc2538-bsl.py",
                 "hackrf_spiflash", "dfu-util", "qFlipper-cli", "qFlipper",
                 "upload_image_tool_windows.exe"),
    "switches": ("", *SWITCHES),
    "platform": ("Windows", "Linux", "Darwin"),
    "network": ("asked", "kept", KEPT_FROM_ANOTHER, "only the list kept", "nothing kept",
                LIST_ONLY),
    "package": ("made", "failed", "not seen gone", "ended well with no file"),
    "served": ("as listed", "the app altered", "the archive altered", "a boot file altered",
               KEPT_ALTERED, "an app for another chip", WHOLE_FOR_AN_APP, "an empty file",
               "the app emptied", MEMBER_TWICE, MEMBER_MISSING),
}
DIMENSIONS["job"] += tuple(LOCAL_IMAGES)
DIMENSIONS["file"] += IMAGE_FILES
#: Those that can be any number, place or program. The values above are the ones to have a case.
OPEN = ("flash_mb", "baud", "place", "programs")


def fits(build: str, named: str) -> bool:
    """Whether *named* stands in the name *build* as whole pieces, its letters' case ignored."""
    piece = rf"(?:^|[_.-]){re.escape(named)}(?:[_.-]|$)"
    return re.search(piece, build, re.IGNORECASE) is not None


def values_of(case: Case, builds: Sequence[Build]) -> dict[str, tuple]:
    """What *case* holds for each dimension, in a release that has *builds*: one value, or each
    program that is found and each switch that is set."""
    named, chip = case.request.build.strip().lower(), case.board.chip
    matches = [build for build in builds if build.name.lower() == named]
    if not named:
        way = NONE_NAMED
    elif matches:
        way = WHOLE_NAME if not chip or any(b.chip == chip for b in matches) else OF_ANOTHER_CHIP
    else:
        way = (PART_OF_A_NAME if any(fits(build.name, named) for build in builds)
               else NOT_IN_THE_RELEASE)
    listing = "the release" if case.listing else "no listing"
    one = {"listing": "a later tag" if case.listing.endswith(LATER) else listing,
           **case.board._asdict(), **case.request._asdict(), "build": way,
           "platform": case.computer.platform, "network": case.computer.network,
           "served": case.computer.served, "package": case.computer.package}
    return {**{name: (value,) for name, value in one.items()},
            "programs": case.computer.programs or ("",),
            "switches": tuple(name for name, _value in case.computer.switches) or ("",)}


def not_declared(case: Case) -> list[str]:
    """What *case* holds that ``DIMENSIONS`` does not declare. A value nothing knows would be
    run as another one."""
    asked = case.request
    if asked.image_check not in LOCAL_IMAGES.get(asked.job, ("",)):
        return [f"{asked.job} has no image check {asked.image_check!r}"]
    if asked.job in LOCAL_IMAGES and (asked.file not in IMAGE_FILES or not asked.place):
        return [f"{asked.job} needs a local drive image and a drive"]
    return [f"{name} can not be {value!r}" for name, values in values_of(case, ()).items()
            for value in values if name not in OPEN and value not in DIMENSIONS[name]]


def key_of(profile: str, listing: str, board: Board, request: Request,
           computer: Computer) -> str:
    """The name of a case, which reads as a path: the board, the mode or the job, and the build,
    then each other input that is not what it is by itself."""
    asked, usual, here = request, Request(), Computer()
    parts = [profile.rpartition("/")[2].removesuffix(".json"), board.chip or "chip not read"]
    if board.chip:
        parts.append(f"{board.flash_mb}MB" if board.flash_mb else "size not read")
    parts.append(asked.mode if asked.job == "flash" else asked.job)
    if asked.job == "flash" and not asked.file or asked.build:
        parts.append(asked.build or "no build named")
    if asked.file:
        parts.append(asked.file)
    if asked.place is not None:
        parts.append(f"at {asked.place}")
    if asked.image_check:
        parts.append(asked.image_check)
    if board.table != "two slots":
        parts.append(f"table {board.table}")
    if asked.erase_first:
        parts.append("erase first")
    if asked.baud != usual.baud:
        parts.append(f"{asked.baud} baud")
    if asked.backup_first:
        parts.append("backup first")
    if asked.uf2_drive:
        parts.append(f"drive {asked.uf2_drive}")
    parts += computer.programs
    parts += [f"{name}={value}" for name, value in computer.switches]
    if computer.platform != here.platform:
        parts.append(computer.platform)
    if computer.network != here.network:
        parts.append(computer.network)
    if computer.served != here.served:
        parts.append(computer.served)
    if computer.package != here.package:
        parts.append(computer.package)
    if listing.endswith(LATER):
        parts.append(LATER.strip())
    return "/".join(parts)


def case_of(profile: str, listing: str, board: Board, request: Request = Request(),
            computer: Computer = Computer()) -> Case:
    return Case(key_of(profile, listing, board, request, computer), profile, listing, board,
                request, computer)


def _boot_sets(profile: dict) -> list[dict]:
    return ((profile.get("support_files") or {}).get("by_board") or {}).get("sets") or []


def _part_that_fits_two(builds: Sequence[Build]) -> Build | None:
    """The first part of a build's name, by the names' order, that more than one build of its
    chip has, with that chip. A part is what is left of a name without its ending and the words
    every build has at its two ends, a release's date and version among them."""
    def words(name: str) -> list[str]:
        return re.split(r"[_.-]", name.lower())

    shared = set.intersection(*(set(words(build.name)) for build in builds)) if builds else set()
    names = {build.name.lower() for build in builds}
    for build in sorted(builds):
        stem = build.name.rpartition(".")[0] or build.name
        kept = [found for found in re.finditer(r"[^_.-]+", stem)
                if found[0].lower() not in shared and not re.fullmatch(r"\d{8}", found[0])]
        part = stem[kept[0].start():kept[-1].end()] if kept else ""
        if part and part.lower() not in names and part.lower() != build.chip and sum(
                other.chip == build.chip and fits(other.name, part) for other in builds) > 1:
            return Build(part, build.chip)
    return None


def esptool_cases(profile: dict, listing_name: str, builds: Sequence[Build]) -> list[Case]:
    """The cases of a profile that esptool flashes, where its release has *builds*. What a
    profile has nothing for gives no case. A build for a chip esptool does not know is flashed
    another way, and has none here."""
    builds = sorted(build for build in builds if build.chip in CHIPS)
    sets = _boot_sets(profile)
    sizes = (None, TOO_SMALL_MB,
             *(sorted({int(one["flash_size"].upper().removesuffix("MB")) for one in sets})
               or [USUAL_MB]))
    largest = sizes[-1]
    chips = [chip for chip in CHIPS if any(build.chip == chip for build in builds)]
    without = next((chip for chip in CHIPS if chip not in chips), None)
    cases: list[Case] = []

    def add(chip: str, flash_mb: int | None, *, listing: str = listing_name,
            table: str = "two slots", network: str = "asked", served: str = "as listed",
            **asked) -> None:
        cases.append(case_of(profile["id"], listing, Board(chip, flash_mb, table),
                             Request(**asked), Computer(network=network, served=served)))

    for mode in MODES:
        for size in sizes:
            for name, chip in builds:
                add(chip, size, build=name, mode=mode)
            for chip in chips:
                add(chip, size, mode=mode)
                add(chip, size, build=NO_SUCH_BUILD, mode=mode)
                other = next((build.name for build in builds if build.chip != chip), None)
                if other:
                    add(chip, size, build=other, mode=mode)
            if without:
                add(without, size, mode=mode)
                if builds:
                    add(without, size, build=builds[0].name, mode=mode)
        for name, chip in builds:
            add(chip, largest, build=name, mode=mode, network="kept")
        add("", None, mode=mode)
    if not builds:
        return cases

    name, chip = builds[0]
    for mode in MODES:
        add(chip, largest, build=name, mode=mode, erase_first=True)
        add(chip, largest, build=name, mode=mode, baud=SAVED_BAUD)
    for size in (largest, None):
        add(chip, size, build=name, backup_first=True)
    for network in ("only the list kept", "nothing kept"):
        add(chip, largest, build=name, network=network)
    for table in ("one app", "unreadable", "slots elsewhere", "slots too small"):
        add(chip, largest, build=name, mode="app", table=table)
    part = _part_that_fits_two(builds)
    if part:
        add(part.chip, largest, build=part.name)
    pinned = [next(build for build in builds if build.chip == chip)
              for chip in chips if any(one["chip"] == chip for one in sets)]
    for name, chip in pinned:
        add(chip, largest, listing=listing_name + LATER, build=name)
        add(chip, largest, network=KEPT_FROM_ANOTHER, build=name)
    if pinned:
        name, chip = pinned[0]
        for served in ("the app altered", "the archive altered", "a boot file altered",
                       KEPT_ALTERED, "an app for another chip", "an empty file", WHOLE_FOR_AN_APP):
            add(chip, largest, build=name, served=served)
        add(chip, largest, build=name, served=KEPT_ALTERED, network="kept")
        add(chip, largest, build=name, served=WHOLE_FOR_AN_APP, mode="app")
    return cases


#: What esptool 5 calls the words this app hands an esptool 4.
_IN_5 = {"flash_id": "flash-id", "read_flash": "read-flash", "erase_flash": "erase-flash",
         "write_flash": "write-flash", "--flash_size": "--flash-size",
         "--flash_freq": "--flash-freq", "--flash_mode": "--flash-mode",
         "default_reset": "default-reset", "hard_reset": "hard-reset"}
ESPTOOL = ("<python>", "-m", "esptool")
#: The packaged app has no Python beside it, and runs the esptool that is in it itself.
PACKAGED_ESPTOOL = ("<app>", "--_run-esptool")


def as_variant(stored: Handed, variant: Variant) -> Handed:
    """What the case *stored* holds is handed over as in *variant*. No tool but esptool has
    other words for another version, or another program in the packaged app."""
    def start(one: Start) -> Start:
        if one.program != ESPTOOL:
            return one
        if variant.major >= 5:
            one = one._replace(args=tuple(_IN_5.get(word, word) for word in one.args))
        return one._replace(program=PACKAGED_ESPTOOL) if variant.packaged else one

    return stored._replace(starts=tuple(map(start, stored.starts)))
