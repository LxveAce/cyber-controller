"""What a request will do, worked out before anything is opened: which program runs with which
words on which files, or which file goes to which drive.

``resolve`` goes by the request and by what the caller already knows. It opens no port, file or
drive, starts nothing and asks no network, so a dry run and a run that are given the same facts
come to the same plan.
"""
from __future__ import annotations

import hashlib
import json
import ntpath
import re
from collections.abc import Mapping
from dataclasses import dataclass, fields, is_dataclass, replace
from types import MappingProxyType, ModuleType
from typing import Literal

from src.core import flash_core
from src.core.backends.sd_backend import DriveTarget
from src.core.firmware.backend import Asked, Backend, Planned, Program
from src.core.firmware.outcome import Refused
from src.core.firmware.registry import LoadError, Registry
from src.core.firmware.request import (
    Backup,
    Confirm,
    Erase,
    Firmware,
    Job,
    OnDrive,
    OnPort,
    OnUf2Volume,
    OwnFile,
    PiImage,
    Probe,
    Request,
    Restore,
    SystemImage,
    TailsImage,
    Target,
)
from src.core.firmware.schema import (
    Board,
    FlashChip,
    GithubRelease,
    How,
    Images,
    NoSource,
    Profile,
    Sha256,
    YourFile,
)
from src.core.firmware_file import AppPlace, NoPlace


@dataclass(frozen=True, slots=True)
class Build:
    """One file that can be written, as its release lists it or as it was found on this
    computer."""

    name: str
    #: Empty where its release and its profile do not tell it.
    chip: str = ""
    label: str = ""
    url: str = ""
    #: The tag it is of. A kept copy has its own, which the newest release need not have.
    release: str = ""
    #: The board it is for, by the word its name has for it.
    board: str = ""
    #: How it is flashed, where that is not its profile's way.
    backend: str = ""
    offset: int | None = None
    #: Of what lies at ``url``: the file, or the archive that ``member`` is in.
    size: int | None = None
    digest: str = ""
    updated_at: str = ""
    pin: Sha256 | None = None
    member: str = ""
    #: The files beside it in the archive that the board starts from, each with its place.
    support_members: tuple[tuple[str, int], ...] = ()
    older_builds: int = 0
    #: A sentence on what could not be checked of it. The person is asked before it is written.
    not_checked: str = ""


@dataclass(frozen=True, slots=True)
class Release:
    builds: tuple[Build, ...] = ()
    #: Whole sentences on why there is no list of builds.
    not_asked: str = ""


@dataclass(frozen=True, slots=True)
class BoardRead:
    """What a board said of itself."""

    #: Empty where it could not be read.
    chip: str
    flash_mb: int | None = None
    #: Why it could not be read, in ``flash_core``'s word, and what was said about it.
    why: str = ""
    said: str = ""
    #: What its partition table gives an app that is written alone. None: not read yet.
    place: AppPlace | NoPlace | None = None


@dataclass(frozen=True, slots=True)
class Known:
    """All that ``resolve`` goes by beside the request. The caller gathers it."""

    registry: Registry
    #: None where no board was asked.
    board: BoardRead | None = None
    release: Release | None = None
    #: The file a job names that is of no firmware's release: a system image, a backup, one of
    #: the person's own.
    file: Build | None = None
    #: The program of each backend on this computer, by the backend's name.
    programs: Mapping[str, Program] = MappingProxyType({})
    #: The drives of boards in their UF2 bootloader, each with what is shown of its board.
    volumes: Mapping[str, str] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class Expect:
    """What a file has to be before it is written."""

    #: In ``firmware_file``'s word where it has one, else as the role says.
    kind: str
    chip: str = ""
    sha256: Sha256 | None = None
    #: The flash that the named board declares.
    fits_mb: int | None = None


@dataclass(frozen=True, slots=True)
class FileRef:
    """A file of the plan, which need not be on this computer yet."""

    #: What a ``File`` in a step calls it.
    role: str
    expect: Expect
    name: str = ""
    url: str = ""
    #: Where it is looked for next, if ``url`` does not have it.
    else_from: tuple[str, ...] = ()
    #: Its name in the archive at ``url``.
    member: str = ""
    size: int | None = None
    digest: str = ""


def kept_as(url: str, member: str) -> str:
    """The name on this computer of *member* of the archive at *url*."""
    archive = url.rpartition("/")[2].rpartition(".")[0]
    return f"{archive}_{member.rpartition('/')[2]}"


@dataclass(frozen=True, slots=True)
class Port:
    """Stands for the port of the work. A backend leaves the name out: it is not told one."""

    name: str = ""


@dataclass(frozen=True, slots=True)
class File:
    """Stands for the checked copy of the file with this role."""

    role: str
    #: What stands before the path in the same word.
    prefix: str = ""


@dataclass(frozen=True, slots=True)
class Folder:
    """Stands for a folder with the checked copies of these roles and nothing else."""

    roles: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FromBoard:
    """Stands for a value that the board gives once it is read."""

    what: Literal["app place", "slot data place", "flash size"]


Arg = str | Port | File | Folder | FromBoard


@dataclass(frozen=True, slots=True)
class RunTool:
    program: Program
    argv: tuple[Arg, ...]
    touches: Literal["computer", "reads board", "writes board"]


@dataclass(frozen=True, slots=True)
class CopyToVolume:
    file: File
    #: A backend leaves this empty, as it is not told the target.
    volume: str = ""


@dataclass(frozen=True, slots=True)
class WriteDrive:
    file: File
    #: As in ``CopyToVolume``.
    drive: DriveTarget | None = None
    read_back: bool = True


Write = RunTool | CopyToVolume | WriteDrive


@dataclass(frozen=True, slots=True)
class Declared:
    """What the named board declares of its flash chip, and what was done with it."""

    flash_chip: FlashChip
    size_bounds_image: bool
    #: What of it is sent to a tool. The size, the mode and the speed are not: the tool finds the
    #: size on the board, and the image has the two others in its header.
    sent_to_tool: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Plan:
    job: Job
    target: Target
    network: bool
    backend: str
    files: tuple[FileRef, ...]
    #: The starts that write nothing to the board, in their order, before the write.
    reads: tuple[RunTool, ...]
    #: None for a job that writes to no board and no drive. A ``Refused`` in one case only: a flash
    #: with a backup first, of a board that does not tell the size of its flash. The first 4 MB are
    #: worth having and no write may follow them. It stands in the place of the write, so that a run
    #: which does not know of it cannot take the end of the reads for a flash that was done.
    write: Write | Refused | None
    declared: Declared | None = None
    profile: str = ""
    board: str = ""
    chip: str = ""
    build: Build | None = None
    mode: Literal["", "app", "full"] = ""
    #: The profile's label. A plan shows it and refuses nothing for it.
    danger: str = ""

    def describe(self) -> dict:
        """The plan as plain values, to be shown, compared and hashed. It has no path of this
        computer but the place that the person chose to write to."""
        told = {each.name: _plain(getattr(self, each.name)) for each in fields(self)}
        # The kind tells apart two jobs that write the same file and prepare it differently.
        told["job"] = {"kind": type(self.job).__name__, **told["job"]}
        for name in ("local", "signature"):
            if told["job"].get(name):
                told["job"][name] = ntpath.basename(told["job"][name])
        told["target"] = {"kind": type(self.target).__name__, **told["target"]}
        # Asked while the work holds the port. It says nothing of what is written.
        told["target"].pop("same_board", None)
        return told

    def digest(self) -> str:
        """The SHA-256 of ``describe()``. The words of the plan's consent and its work id are not
        in it, so a second press that says yes is a yes to the same plan."""
        told = json.dumps(self.describe(), sort_keys=True, ensure_ascii=True,
                          separators=(",", ":"))
        return hashlib.sha256(told.encode("ascii")).hexdigest()


def _plain(value: object) -> object:
    match value:
        case Port(name=name):
            return name or "<port>"
        case File(role=role, prefix=prefix):
            return f"{prefix}<{role}>"
        case Folder(roles=roles):
            return f"<folder of {', '.join(roles)}>"
        case FromBoard(what=what):
            return f"<{what}>"
        case Program(start=start):
            shown = [ntpath.basename(word) for word in start[:1]] + list(start[1:])
            return {"start": shown, "version": value.version}
        case Mapping():
            return {str(key): _plain(each) for key, each in value.items()}
        case tuple():
            return [_plain(each) for each in value]
    if is_dataclass(value):
        kind = {"kind": type(value).__name__} if isinstance(value, Write | Refused) else {}
        return kind | {each.name: _plain(getattr(value, each.name)) for each in fields(value)}
    if value is None or isinstance(value, (str, int, float)):
        return value
    return str(value)


#: The function of a backend's module that plans each job. A module without it cannot do the job.
_PLANNERS: Mapping[type, str] = MappingProxyType({
    Firmware: "plan_flash",
    OwnFile: "plan_file",
    Backup: "plan_backup",
    Restore: "plan_restore",
    Erase: "plan_erase",
    Probe: "plan_probe",
    PiImage: "plan_image",
    SystemImage: "plan_image",
    TailsImage: "plan_image",
})
#: The chip of a listed file that the profile's rules say nothing of.
_CHIP_UNSAID = "esp32"


def resolve(request: Request, known: Known) -> Plan | Refused:
    """The plan of *request* by what is *known*, or why there is none.

    A run holds the digest that was looked at to one plan, before its first step: the one its own
    read of the board gives, with the partition table not read yet. So a look from before the read
    is good for a run only where the read changes nothing in the plan. Where it does, as with a
    backup first, the run starts nothing and the person is shown the plan the board made.

    After that only the board's table changes the plan. It fills both ``FromBoard`` of the write;
    or, on a board with one app, it fills the app's and takes away the slot data's with its file;
    or it makes the answer a ``Refused``.
    """
    job, read = request.job, known.board
    chip = read.chip if read else ""
    profile = board = None
    if isinstance(job, Firmware):
        profile = known.registry.find(job.profile)
        if profile is None:
            return Refused(f"Nothing was written. No firmware here goes by {job.profile}.",
                           "no firmware")
        if isinstance(profile, LoadError):
            return Refused(f"Nothing was written. {profile.words()}", "unreadable")
        board = next((each for each in profile.boards if each.name == job.board), None)
        if job.board and board is None:
            return Refused(f"Nothing was written. {profile.name} has no board named {job.board}. "
                           "Choose one of its boards.", "no board")
        if board and board.chip and chip not in ("", board.chip):
            return Refused(
                f"Nothing was written. {board.name} has an {flash_core.chip_label(board.chip)}, "
                f"and the board that is connected is an {flash_core.chip_label(chip)}. Choose the "
                "board that is connected.", "another board", chip=chip)
        chip = chip or (board.chip if board else "") or profile.chip.replace("auto", "")
        how = profile.how_for(board)
        build = _choose(job.build, chip, profile, known.release, board)
        if isinstance(build, Build) and build.backend not in ("", how.with_):
            how = How(build.backend, _module_of(build.backend).BACKEND.options())
    else:
        name = "sd" if isinstance(request.target, OnDrive) else "esptool"
        how = How(name, _module_of(name).BACKEND.options())
        build = None if isinstance(job, (Backup, Erase)) else known.file
        if isinstance(job, PiImage):
            profile = known.registry.find(job.of)
            if isinstance(profile, LoadError):
                return Refused(f"Nothing was written. {profile.words()}", "unreadable")
            if profile is None or profile.flash.with_ != name:
                return Refused(f"Nothing was written. No SD card image here goes by {job.of}.",
                               "no firmware")
            build = _image_named(job, known.release)
        elif isinstance(job, (SystemImage, TailsImage)) and build is None:
            return Refused("Nothing was written. The image to write is not known.", "no file")

    record = _module_of(how.with_).BACKEND
    if isinstance(job, Firmware) and job.pre_backup and record.name != "esptool":
        return Refused("A pre-flash backup needs an esptool serial port. Nothing was written.",
                       "no backup")
    if read and not read.chip:
        return Refused(_not_read(request.target, read), "not read")
    mode = getattr(how.options, "mode", "")
    if isinstance(job, Firmware):
        mode = mode and (job.mode or mode)
        job = replace(job, profile=profile.id, mode=mode or None)
    asked = Asked(
        job, how.options, known.programs.get(record.name, Program()), chip, None,
        profile.images if profile else None, mode, getattr(job, "erase_first", False),
        request.baud, read)
    # Asked without the build first: what refuses the job whatever the build is told before a
    # choice that would not get past it.
    made = _made(record, asked)
    if isinstance(build, Build) and isinstance(made, Planned):
        chip = chip or build.chip
        made = _made(record, replace(asked, build=build, chip=chip))
    match made:
        case Refused(reason=reason):
            # A backend is told no port, so it leaves room for the name.
            port = getattr(request.target, "port", "")
            return replace(made, reason=reason.replace("<port>", port))
        case Planned(files=files, reads=reads, write=last):
            pass
    if isinstance(build, Refused):
        return build
    steps = []
    for step in (*reads, last):
        step = _on_target(step, request, known.volumes)
        if isinstance(step, Refused) and step is not last:
            return step
        steps.append(step)
    # Last, so that no yes is asked for a job that is refused all the same.
    if unsaid := _to_confirm(request, record, build):
        return unsaid
    declared = board.flash_chip if board else None
    size = declared.size_mb if declared else None
    return Plan(
        job=job, target=request.target, network=request.network, backend=record.name,
        files=tuple(replace(file, expect=replace(file.expect, fits_mb=size))
                    for file in files),
        reads=tuple(steps[:-1]), write=steps[-1],
        declared=Declared(declared, size is not None) if declared else None,
        profile=profile.id if profile else "", board=board.name if board else "", chip=chip,
        build=build, mode=mode, danger=profile.danger if profile else "")


def dry_run(request: Request, registry: Registry, *, board: BoardRead | None = None,
            release: Release | None = None, file: Build | None = None,
            programs: Mapping[str, Program] = MappingProxyType({}),
            volumes: Mapping[str, str] = MappingProxyType({})) -> dict:
    """What *request* would do, as plain values: the plan with its digest, or the refusal. It
    looks at nothing itself, so what is not handed to it is not known."""
    answer = resolve(request, Known(registry, board, release, file, programs, volumes))
    if isinstance(answer, Plan):
        return {"refused": False, **answer.describe(), "digest": answer.digest()}
    return {"refused": True, "reason": answer.reason, "why": answer.why,
            "ask": answer.ask.value if answer.ask else None,
            "choose_from": [{"name": each.name, "label": each.label}
                            for each in answer.choose_from],
            "try_mode": answer.try_mode, "chip": answer.chip}


def _module_of(name: str) -> ModuleType:
    """The module of the backend called *name*, as the package lists it. ``backends()`` also looks
    in the folder for one that is not listed, and a plan opens no folder. The registry was read
    through that look."""
    return next(module for module in package.BACKENDS if module.BACKEND.name == name)


def _made(record: Backend, asked: Asked) -> Planned | Refused:
    planner = getattr(_module_of(record.name), _PLANNERS[type(asked.job)], None)
    if planner is None:
        return Refused(f"Nothing was written. The app has no plan for this job with "
                       f"{record.label} yet.", "no plan", chip=asked.chip)
    return planner(asked)


def _to_confirm(request: Request, record: Backend, build: Build | None) -> Refused | None:
    """The first danger of the request that the person has not said yes to. Each can be: the same
    request with the word goes on."""
    job, port = request.job, getattr(request.target, "port", "")
    asks: dict[Confirm, str] = {}
    match job:
        case Firmware() if not record.offered:
            how = record.tool or "a copy to a UF2 drive"
            asks[Confirm.UNPROVEN_TOOL] = (
                f"No board has shown this firmware flashed with {how} yet, so the workspace does "
                "not offer it. The app can get its file and the command ready.")
        case OwnFile(name=name, place=int(place)):
            asks[Confirm.WRITES_AT_A_PLACE] = (
                f"This writes {name} to the board on {port} as it is, from {hex(place)} on.")
        case Restore(name=name):
            asks[Confirm.ERASES_BOARD] = (
                f"This writes {name} over everything that is on the board on {port}.")
        case Erase():
            asks[Confirm.ERASES_BOARD] = (
                f"This erases everything that is on the board on {port}. It cannot be taken "
                "back.")
        case Probe():
            asks[Confirm.REPLACES_FIRMWARE] = (
                "Detection overwrites the board's current firmware with a panel probe. After "
                "detection, flash working firmware again.")
        case PiImage() | SystemImage() | TailsImage():
            asks[Confirm.ERASES_DRIVE] = "This overwrites the entire selected drive."
    # Outside the cases, so that no job can write an unchecked file without the question.
    if build and build.not_checked:
        asks[Confirm.UNVERIFIED_IMAGE] = build.not_checked
    return next((
        Refused(words, "not shown" if word is Confirm.UNPROVEN_TOOL else "not confirmed", ask=word)
        for word, words in asks.items() if word not in request.consent), None)


def _choose(asked_for: str, chip: str, profile: Profile, release: Release | None,
            named_board: Board | None) -> Build | Refused:
    """The build of *release* for a board with *chip*: the one that is asked for, or the only one
    there is. With no chip the board was not read, and every build is one it could be. A named
    board that takes a file of its own is offered no other. Where no board is named and none can
    be read, a build that is not for every board of its chip has to be asked for."""
    if isinstance(profile.source, (YourFile, NoSource)):
        # ``OwnFile`` carries a person's own file to esptool, and no job carries one to another tool.
        return Refused(
            "Choose a firmware file first." if profile.flash.with_ == "esptool"
            else "Nothing was written. The app has no release to download this firmware from, and "
                 "no file was given.", "no file", chip=chip)
    if release is None or release.not_asked:
        why = release.not_asked if release else "The builds of its release are not known."
        return Refused(f"Nothing was written. {why}", "no release", chip=chip)
    builds = _with_a_chip(release.builds, profile)
    if named_board and named_board.takes:
        # A listing can give each of its files the chip of the firmware's first board.
        builds = tuple(replace(build, chip=named_board.chip or build.chip) for build in builds
                       if re.fullmatch(named_board.takes, build.name))
        if not builds:
            return Refused("Nothing was written. The latest release of this firmware has no file "
                           f"for {named_board.name}.", "no build", chip=chip)
    here = _for_chip(builds, chip, profile.images)
    if not here:
        source_only = (not builds and isinstance(profile.source, GithubRelease)
                       and profile.source.on_error == "source_only_empty")
        return Refused(
            "This release has no firmware files, only source." if source_only
            else f"Nothing was written. This firmware has no build for an "
                 f"{flash_core.chip_label(chip)}, which is what this board is." if chip
            else "Nothing was written. The latest release of this firmware has no build.",
            "source only" if source_only else "no build", chip=chip)

    by_board = named_board is None and not _asks_the_board(profile)

    def boards(build: Build) -> tuple[list[str], list[str]]:
        return _boards_of(build, profile) if by_board else ([], [])

    def taken_by_none(build: Build) -> Refused:
        return Refused(f"Nothing was written. This profile's board rules do not accept "
                       f"{build.name} for {' or '.join(boards(build)[1])}. Choose a build "
                       "accepted by this profile.", "no build", chip=chip)

    def choose(words: str, among: tuple[Build, ...]) -> Refused:
        return Refused(words, "choose a build", chip=chip,
                       choose_from=tuple(build for build in among if build in offered))

    offered = tuple(build for build in here if boards(build)[0] or not boards(build)[1])
    if not offered:
        return taken_by_none(here[0]) if len(here) == 1 else Refused(
            "Nothing was written. This profile's board rules do not accept any build in this "
            "release. Nothing is offered for flashing.", "no build", chip=chip)
    board = flash_core.chip_label(chip)
    if not asked_for:
        if len(offered) == 1:
            takes, others = boards(offered[0])
            if not others:
                return offered[0]
            return choose(f"Nothing was written. This firmware's one build here is for "
                          f"{' or '.join(takes)}. Name it to flash it.", offered)
        return choose(f"Nothing was written yet. This firmware has {len(offered)} builds"
                      + (f" for an {board}" if chip else "")
                      + ". Choose the one for your board and press Flash again.", offered)
    named = _named(builds, asked_for)
    fits = tuple(build for build in named if build in here)
    if len(fits) == 1 and len({build.chip for build in named}) == 1:
        return fits[0] if fits[0] in offered else taken_by_none(fits[0])
    if fits and not any(build in offered for build in fits):
        return choose("Nothing was written. This profile's board rules do not accept any build "
                      f"that {asked_for} fits. Choose a build accepted by this profile.", offered)
    if fits:
        return choose(f"Nothing was written. {asked_for} fits more than one build of this "
                      "firmware. Choose one.", fits)
    if named:
        return choose(f"Nothing was written. {asked_for} is not a build for an {board}, which is "
                      "what this board is. Choose a build for it and press Flash again.", here)
    return choose(f"Nothing was written. {asked_for} is not in the latest release of this "
                  "firmware. Choose one of its builds" + (f" for an {board}" if chip else "")
                  + " and press Flash again.", here)


def _asks_the_board(profile: Profile) -> bool:
    """Whether the tool of *profile* can ask a board what it is. esptool alone can."""
    return profile.flash.with_ == "esptool"


def _boards_of(build: Build, profile: Profile) -> tuple[list[str], list[str]]:
    """The names of *profile*'s boards of *build*'s chip that take it, and of those that take
    another file or are flashed another way."""
    takes: list[str] = []
    others: list[str] = []
    for board in profile.boards:
        if board.chip == build.chip:
            its = (profile.how_for(board).with_ == profile.flash.with_
                   and (not board.takes or re.fullmatch(board.takes, build.name)))
            (takes if its else others).append(board.name)
    return takes, others


def _with_a_chip(builds: tuple[Build, ...], profile: Profile) -> tuple[Build, ...]:
    if not _asks_the_board(profile) or not isinstance(profile.source, GithubRelease):
        return builds
    rules = profile.source.chip_map
    unsaid = rules.default if rules and rules.default else _CHIP_UNSAID
    return tuple(build if build.chip else replace(build, chip=unsaid) for build in builds)


def _for_chip(builds: tuple[Build, ...], chip: str, images: Images | None) -> tuple[Build, ...]:
    """The builds that a board with *chip* can be offered. A profile may let any build of its
    release go with any chip, and still none that is known to be for another."""
    same = tuple(build for build in builds if build.chip == chip)
    rule = images.variants_for_chip if images else "all"
    if not chip:
        return builds
    if rule == "by_chip" or same and rule == "by_chip_else_all":
        return same
    return tuple(build for build in builds
                 if build.chip == chip or build.chip not in flash_core.CHIP_IDS)


def _named(builds: tuple[Build, ...], asked_for: str) -> tuple[Build, ...]:
    """The builds that go by *asked_for*, in any case: the one whose whole name it is, or those
    of the chip it is, or those in whose name it stands between ``_``, ``-`` and ``.``.

    The name of a chip is no part of a name: "esp32" stands in the name of an ESP32-S3's build.
    """
    word = asked_for.lower()
    whole = tuple(build for build in builds if build.name.lower() == word)
    of_chip = tuple(build for build in builds if build.chip.lower() == word)
    if whole or of_chip or word in flash_core.CHIP_IDS:
        return whole or of_chip
    piece = re.compile(rf"(?:^|[_.-]){re.escape(word)}(?:[_.-]|$)")
    return tuple(build for build in builds if piece.search(build.name.lower()))


def _image_named(job: PiImage, release: Release | None) -> Build | Refused:
    images = release.builds if release else ()
    found = next((image for image in images if image.name == job.name), None)
    return found or Refused(f"Nothing was written. {job.name} is not among the images of this "
                            "release. Choose one of them.", "choose a build", choose_from=images)


def _not_read(target: Target, board: BoardRead) -> str:
    port, said = getattr(target, "port", ""), board.said
    first = "Nothing was written."
    if board.why == flash_core.CANCELLED and not said:
        return f"Cancelled. {first}"
    if board.why in (flash_core.ENDED, flash_core.CANCELLED):
        return f"{said} {first} {flash_core.PRESS_RESET}"
    words, before = {
        flash_core.NO_PORT: (
            f"The port {port} could not be opened, so the board was not asked. Another program "
            "may have it open, or the board is no longer plugged in.", "The system said"),
        flash_core.NO_TOOL: (
            "esptool could not be started, so the board was not asked.", "It said"),
        flash_core.UNKNOWN_CHIP: (
            "The board answered, and its chip is not one this esptool knows.", "esptool said"),
        flash_core.NOT_READ: ("esptool could not read the board.", "It said"),
    }.get(board.why, (
        "The board did not answer, so its chip is not known. Hold BOOT while you press Flash, and "
        "check the cable and the port.", ""))
    return f"{first} {words}" + (f" {before}: {said}" if said and before else "")


def _on_target(step: Write | Refused | None, request: Request, volumes: Mapping[str, str],
               ) -> Write | Refused | None:
    """*step*, which a backend plans without a target, on the target of *request*. A ``Refused``
    that the backend planned comes back as it is."""
    target = request.target
    match step:
        case RunTool(argv=argv) if Port() in argv:
            if not isinstance(target, OnPort):
                return Refused("Nothing was written. Choose a serial port for this job.",
                               "no port")
            return replace(step, argv=tuple(
                Port(target.port) if word == Port() else word for word in argv))
        case WriteDrive():
            return replace(step, drive=target.drive, read_back=request.job.read_back)
        case CopyToVolume():
            chosen = target.volume if isinstance(target, OnUf2Volume) else None
            if chosen and chosen not in volumes:
                return Refused(
                    "Nothing was written. The selected UF2 drive is no longer an identified "
                    "bootloader drive. Refresh the drive list and choose again.", "no board")
            if not volumes:
                return Refused(
                    "Nothing was written. No board in bootloader mode was found. Put the board in "
                    "bootloader mode, so that it shows up as a drive, and flash again.",
                    "no board")
            if not chosen and len(volumes) > 1:
                boards = ", ".join(shown or drive for drive, shown in volumes.items())
                return Refused(
                    f"Nothing was written. More than one board is in bootloader mode: {boards}. "
                    "Leave one plugged in and flash again.", "choose a drive")
            return replace(step, volume=chosen or next(iter(volumes)))
    return step


# Not in a function, since the first plan would then open the files of the modules. Not at the top,
# since a module of the package takes its records from this one.
from src.core.firmware import backends as package  # noqa: E402
