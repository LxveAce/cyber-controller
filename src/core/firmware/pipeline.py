"""The one road for a job on a board: hold it, read it, plan, fetch, check, clear, perform,
conclude. Each step takes what only the step before it can make, so none can be left out.

What a job comes to is one of four outcomes, read in one place from the way its tool ended, and
the last event a page gets of it says no more.
"""
from __future__ import annotations

import glob
import hashlib
import logging
import ntpath
import os
import re
import shutil
import tempfile
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from importlib import metadata
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Literal, NoReturn

from src.core import (
    admission,
    backup,
    downloads,
    firmware_file,
    firmware_files,
    flash_backends,
    flash_core,
    kept_files,
    tool_process,
)
from src.core.admission import Admitted, Door, NotAdmitted, Staged
from src.core.firmware import fetch, images, toolrun
from src.core.firmware import registry as firmwares
from src.core.firmware.backend import (
    Backend,
    Commit,
    FromPackage,
    FromTool,
    Program,
    Stages,
    Verdict,
    backends,
)
from src.core.firmware.backends import esptool
from src.core.firmware.fetch import KeptFile
from src.core.firmware.images import Checked
from src.core.firmware.outcome import (
    NOT_KNOWN,
    Failed,
    Outcome,
    Performed,
    Refused,
    Unknown,
    Written,
)
from src.core.firmware.plan import (
    BoardRead,
    CopyToVolume,
    File,
    FileRef,
    Folder,
    FromBoard,
    Known,
    Plan,
    Port,
    RunTool,
    resolve,
)
from src.core.firmware.request import (
    Backup,
    Erase,
    Firmware,
    OnDrive,
    OnPort,
    OwnFile,
    Probe,
    Request,
    Restore,
)
from src.core.firmware.resolvers import Build, Release, builds, way
from src.core.firmware.schema import GithubRelease, How, Profile
from src.core.firmware.toolrun import (
    CutShort,
    Ended,
    Line,
    NotSeenGone,
    NotStarted,
    StoppedBeforeStart,
    ToolEnd,
    commit_of,
    completed,
    observed_in,
    tells_of_writes,
)
from src.core.port_arbitration import canonical_port
from src.core.storage import paths
from src.security import win_acl
from src.security.win_acl import Protection

if TYPE_CHECKING:
    from src.core.firmware.registry import Registry
    from src.core.flash_engine import FlashEngine

log = logging.getLogger(__name__)
# A path names the account, and the log can be exported.
log.addFilter(toolrun._short_paths)

JobKind = Literal["flash", "backup", "restore", "erase", "flash-file"]

_NOT_DONE: Mapping[JobKind, str] = {
    "flash": "Nothing was written.",
    "flash-file": "Nothing was written.",
    "restore": "Nothing was written.",
    "erase": "Nothing was erased.",
    "backup": "No backup was made.",
}
_FAILED: Mapping[JobKind, str] = {
    "flash": "Flash failed.",
    "flash-file": "Flash failed.",
    "restore": "Restore failed.",
    "erase": "Erase failed.",
    "backup": "Backup failed.",
}
_FIRMWARE_NOT_FINISHED = ("The tool had begun to write and was not seen to finish. The board may "
                          "hold part of the new firmware.")
_NOT_FINISHED: Mapping[JobKind, str] = {
    "flash": _FIRMWARE_NOT_FINISHED,
    "flash-file": _FIRMWARE_NOT_FINISHED,
    "restore": ("The tool had begun to write and was not seen to finish. The board may hold part "
                "of the backup."),
    "erase": ("The tool had begun to erase and was not seen to finish. Part of what was on the "
              "board may be gone."),
}
_FIRMWARE_NOT_KNOWN = ("The tool had begun to write. It ended, but something it started kept its "
                       "output open, so its result is not known. The board may hold part of the "
                       "new firmware.")
#: In place of ``_NOT_FINISHED`` where the tool ended by itself, the app ended only what the tool
#: had started, and all of it was seen gone.
_RESULT_NOT_KNOWN: Mapping[JobKind, str] = {
    "flash": _FIRMWARE_NOT_KNOWN,
    "flash-file": _FIRMWARE_NOT_KNOWN,
    "restore": ("The tool had begun to write. It ended, but something it started kept its output "
                "open, so its result is not known. The board may hold part of the backup."),
    "erase": ("The tool had begun to erase. It ended, but something it started kept its output "
              "open, so its result is not known. Part of what was on the board may be gone."),
}
_MAY_STILL_WRITE = ("The tool had begun to write. The app could not see it end, and it may still "
                    "be writing. Leave the board connected.")
#: In place of ``_NOT_FINISHED`` where the tool, or something it started, was not seen gone.
_MAY_GO_ON: Mapping[JobKind, str] = {
    "flash": _MAY_STILL_WRITE,
    "flash-file": _MAY_STILL_WRITE,
    "restore": _MAY_STILL_WRITE,
    "erase": ("The tool had begun to erase. The app could not see it end, and it may still be "
              "erasing. Leave the board connected."),
}
_FILE_CHANGED = ("A file for this write changed while the tool ran. What is on the board may not "
                 "be what the app checked.")
_FILES_NOT_CONFIRMED = "The app could not confirm that the files for this write stayed the same."

_NOT_GONE = "not gone"
_OUTPUT_HELD = "output held"
#: The words of ``flash_core`` for work that something stopped. A refusal can have another one.
_STOPPED = frozenset({"silent", "cancelled", "timed out", _OUTPUT_HELD, _NOT_GONE})


@dataclass(frozen=True, slots=True)
class Result:
    """How a job came out, and what is known of it beside that."""

    job: JobKind
    outcome: Outcome
    plan: Plan | None = None
    chip: str = ""
    #: Why the board could not be read, in ``flash_core``'s word for it (``Board.why``).
    not_read: str = ""
    #: The mode a firmware of parts was flashed in or refused in: "app" or "full".
    mode: str = ""
    #: The backup made before a flash, by its name in the store.
    backup_name: str = ""
    #: The backup this job made, by its name in the store.
    made: str = ""
    size: int = 0
    #: False: the size is an estimate, and the backup may be cut short. None: no backup was made.
    size_detected: bool | None = None
    sha256: str = ""
    release: str = ""
    #: When the copy that was used was kept, where it was a kept one.
    kept_copy: str = ""
    #: Why GitHub was not asked, or gave no release.
    not_asked: str = ""
    wait_until: str = ""

    def __bool__(self) -> NoReturn:
        raise TypeError("a Result has one of four outcomes and is neither true nor false")

    def as_event(self) -> dict:
        """The last event of the job. None for ``wrote`` or ``started`` says that it is not
        known whether there was a write."""
        outcome = self.outcome
        match outcome:
            case Refused(reason=message, why=why):
                wrote, stopped = False, why if why in _STOPPED else ""
            case Written(message=message):
                wrote, stopped = True, ""
            case Failed(message=message, stopped=stopped):
                wrote = True
            case Unknown(message=message, stopped=stopped):
                wrote = None
        written = isinstance(outcome, Written)
        refusal = outcome if isinstance(outcome, Refused) else Refused("", "")
        event = {
            "percent": 100 if written else 0,
            "message": message,
            "done": True,
            "success": written,
            "busy": refusal.why == "busy",
            "not_read": self.not_read,
            "chip": self.chip or refusal.chip,
            "stopped": stopped,
            "opened": refusal.opened,
            "observed": outcome.observed if isinstance(outcome, Unknown) else "",
        }
        if self.job == "backup":
            return {**event, "name": self.made, "size": self.size, "sha256": self.sha256,
                    "size_detected": self.size_detected}
        if self.job == "erase":
            return {**event, "started": wrote}
        event |= {"wrote": wrote, "verified": written and outcome.verified}
        if self.job != "flash":
            return event
        if written and not message:
            event["message"] = "Flash complete"
        if self.backup_name:
            event["backup_name"] = self.backup_name
        return {
            **event,
            "choose_from": [{"name": build.name, "label": build.label}
                            for build in refusal.choose_from],
            "mode": self.mode,
            "try_mode": refusal.try_mode,
            # A page reads them as what the board was given.
            "release": self.release if wrote else "",
            "kept_copy": self.kept_copy if wrote else "",
            "not_asked": self.not_asked,
            "wait_until": self.wait_until,
        }


def _with(first: str, then: str) -> str:
    return f"{first} {then}" if then else first


def _seen_gone(end: Ended | CutShort | NotSeenGone) -> bool:
    return isinstance(end, Ended) or isinstance(end, CutShort) and end.gone


def _stopped_by(end: Ended | CutShort | NotSeenGone) -> str:
    # A page takes any word here for a stop somebody asked for or the app decided on.
    if isinstance(end, CutShort):
        return "" if end.by == "app error" else end.by
    return _NOT_GONE if isinstance(end, NotSeenGone) else ""


def _of_a_backup(end: Ended | CutShort | NotSeenGone | Performed,
                 ended: Callable[[Ended], Verdict] | None) -> Written | Failed:
    """It only reads the board, so there is no write to ask about, and it was made or it was
    not."""
    not_done = _NOT_DONE["backup"]
    if isinstance(end, CutShort | NotSeenGone):
        stopped = _stopped_by(end)
        message = f"Cancelled. {not_done}" if stopped == "cancelled" else not_done
        if not _seen_gone(end):
            # That the app asked the tool to end, or that the tool ended, is not said beside it.
            message = f"{message} {tool_process.NOT_SEEN_GONE}"
        elif stopped == _OUTPUT_HELD:
            message = f"{message} The tool ended, but something it started kept its output open."
        elif stopped != "cancelled":
            message = f"{message} The app stopped the tool before it was done."
        return Failed(message, stopped)
    verdict = end if isinstance(end, Performed) else ended(end)
    if verdict.ok:
        return Written(verdict.verified, verdict.message)
    return Failed(_with(_FAILED["backup"], verdict.message))


def _of_a_door(job: JobKind, end: Performed) -> Outcome:
    if end.ok:
        return Written(end.verified, end.message)
    if end.began is Commit.NOT_BEGUN:
        return Refused(end.message or _NOT_DONE[job], why="", opened=end.opened)
    return Failed(end.message or _FAILED[job])


def _of_a_tool(job: JobKind, end: Ended | CutShort | NotSeenGone,
               ended: Callable[[Ended], Verdict] | None, stages: Mapping[str, Stages] | None,
               command: Sequence[str]) -> tuple[Outcome, str]:
    """The outcome, and what was said of the end that has no place in its words."""
    commit, observed = commit_of(end, stages, command), observed_in(end, stages, command)
    if (isinstance(end, CutShort) and end.by == _OUTPUT_HELD and end.gone
            and completed(end, stages, command)):
        return Written(False), ""
    if isinstance(end, Ended):
        verdict = ended(end)
        begun = commit is Commit.BEGUN or verdict.wrote
        if end.stopped_child:
            notice = "The app stopped a program the tool started."
            if completed(end, stages, command):
                return Written(verdict.verified, verdict.message), notice
            if begun:
                return Failed(_with(_FAILED[job], notice)), verdict.message
            return Unknown(NOT_KNOWN["child stopped", "nothing_told"]), verdict.message
        if commit is Commit.NOT_BEGUN and not begun:
            if verdict.ok:
                return Refused(_NOT_DONE[job], why=""), verdict.message
            return Refused(_with(_NOT_DONE[job], verdict.message), why=""), ""
        # A good end with none of the lines the tool prints as it writes shows no write, unless
        # the tool compared what is on the board itself.
        if verdict.ok and (begun or verdict.verified or not tells_of_writes(stages, command)):
            return Written(verdict.verified, verdict.message), ""
        if begun:
            return Failed(_with(_FAILED[job], verdict.message)), ""
        return Unknown(NOT_KNOWN["ended", observed], "", observed), verdict.message
    how, not_finished = "stopped", _NOT_FINISHED
    if not _seen_gone(end):
        how, not_finished = "not gone", _MAY_GO_ON
    elif _stopped_by(end) == _OUTPUT_HELD:
        how, not_finished = "ended", _RESULT_NOT_KNOWN
    if commit is Commit.BEGUN:
        return Failed(not_finished[job], _stopped_by(end)), ""
    return Unknown(NOT_KNOWN[how, observed], _stopped_by(end), observed), ""


def _conclude(job: JobKind, end: ToolEnd | Performed, *,
              ended: Callable[[Ended], Verdict] | None, stages: Mapping[str, Stages] | None,
              command: Sequence[str]) -> tuple[Outcome, tuple[str, ...]]:
    """What *job* comes to by the *end* of its tool, or by what a door inside the app says of its
    own write. With it come the lines for the output of the run that its words have no place for.
    It shows nobody anything, so no page can keep the outcome from its caller.

    *ended* judges a tool that ended by itself and was seen gone. *stages* holds what the lines
    of that version of the tool tell of the write that *command* starts, and None says that there
    is no table for it. None of the three has a default: a caller that forgot one would have a run
    that did nothing told as a write that was done."""
    if isinstance(end, NotStarted):
        return Refused(f"{_NOT_DONE[job]} {end.why}", why=""), ()
    if isinstance(end, StoppedBeforeStart):
        return Refused(f"Cancelled. {_NOT_DONE[job]}", why="cancelled"), ()
    if job == "backup":
        return _of_a_backup(end, ended), ()
    if isinstance(end, Performed):
        return _of_a_door(job, end), ()
    outcome, told = _of_a_tool(job, end, ended, stages, command)
    files = _FILE_CHANGED if end.changed else _FILES_NOT_CONFIRMED if end.unsure else ""
    if files and isinstance(outcome, Written):
        outcome, told, files = Failed(files), outcome.message, ""
    elif files and isinstance(outcome, Failed):
        outcome, files = replace(outcome, message=f"{outcome.message} {files}"), ""
    # What is left of it speaks of a write, which neither a refusal nor an unknown end claims.
    return outcome, tuple(line for line in (told, files) if line)


#: What a job of each kind is called. The others go to a drive or to a probe, and have no door yet.
_JOB_KINDS: Mapping[type, JobKind] = {
    Firmware: "flash", OwnFile: "flash-file", Backup: "backup", Restore: "restore",
    Erase: "erase"}
_NO_PROBE = "The app cannot start the panel probe this way yet."
_NO_DRIVE_DOOR = "The app cannot write a drive this way yet."
_NO_UF2_DOOR = "The app cannot copy a file to a UF2 drive this way yet."
_NO_LISTING = "The app cannot list the files of this firmware's latest release this way yet."
_NO_MAKER = "The app cannot make the {role} file for this flash yet."
_NO_FOLDER = ("The app found no folder that it can close to other accounts on this computer, for "
              "the files of this job.")
_NOT_THE_PLAN = "What the app would do now is not what was reviewed. Look at the plan again."
_A_PATH = "The plan names a file on this computer that the app did not check."
_NOT_A_WRITE = "The plan does not say that its tool writes the board."
_NO_VERDICT = ("The app cannot tell from how {tool} ends whether it did its work, so it was not "
               "started.")
_ANOTHER_WAY = "This build is flashed another way than its firmware. Choose the build by its name."
_NO_RECORD = ("{name} has no record of the chip it was taken from and of its SHA-256, so it cannot "
              "be held against the board.")
_RECORD_DIFFERS = ("{name} no longer matches the SHA-256 that was recorded when it was taken, so "
                   "it is not the backup it was. Take a new one.")
_CUT_SHORT = ("The size of the flash could not be read, so 4 MB were read. If the board has more, "
              "this backup is cut short.")
_MIB = 1024 * 1024
#: The role of the file that empties the data which names the slot to start.
_SLOT_DATA = "boot data"
#: What reads a backup is the plan's, and what a backup is named and recorded as is not.
_BACKUPS = frozenset({"backup", esptool._FIRST_4_MB})
#: ``flash_engine`` removes a folder of this name from the temporary folder a day after a tool that
#: was not seen gone kept it from being removed.
_FOLDER_NAME = "cc-flash-"
#: How long the program may take to say its version.
_VERSION_WAIT = 15.0


class Held:
    """The port of a job, while the job has it. ``_hold`` makes it."""

    __slots__ = ("port", "_thread", "_open", "_read", "_at_the_end")

    port: str

    def __new__(cls, *args, **kwargs):
        raise TypeError("A Held is made by _hold.")

    def read_board(self, on_line: Line) -> BoardRead:
        """What the board says of itself. The port is opened once, and each later call gives the
        first answer.

        Raises:
            RuntimeError: the work no longer holds the port, or another thread does.
            TargetChanged: the board is another one than before. Nothing was started.
        """
        if not self._is_here():
            raise RuntimeError("The board is read by the thread that holds its port.")
        if self._read is None:
            board = flash_core.read_board(self.port, on_line)
            self._read = BoardRead(board.chip or "", board.flash_mb, board.why, board.said)
        return self._read

    def _is_open(self) -> bool:
        return self._open

    def _is_here(self) -> bool:
        return self._open and self._thread == threading.get_ident()


@contextmanager
def _hold(request: Request, backend: str, engine: FlashEngine) -> Iterator[Held | Refused]:
    """Hold what *request* goes to, for as long as the block lasts. It opens nothing. A tool that
    finds its board itself is held by its name, whatever the request names: the port says nothing
    of which board it writes, so two of its jobs may never run at once."""
    kind, target = _JOB_KINDS[type(request.job)], request.target
    named = target.port if isinstance(target, OnPort) else ""
    by_port = named and backends()[backend].port == "handed"
    port = named if by_port else flash_backends.held_as(backend)
    on_the_port = None
    with ExitStack() as at_the_end:
        try:
            if named and not by_port:
                # First, and with no look at the board: a hold that is taken is told before
                # anything is said of the board.
                at_the_end.enter_context(engine._port_guard(named, kind, request.work_id, None))
                on_the_port = engine._here.work
            at_the_end.enter_context(engine._port_guard(
                port, kind, request.work_id, target.same_board if named else None))
            if named and not by_port:
                at_the_end.enter_context(_one_work(engine, on_the_port, engine._here.work))
        except engine.Busy as taken:
            words = str(taken) or (
                f"Port {named} is busy with another flash, backup or erase."
                if by_port or named and on_the_port is None
                else flash_backends.another_flash(backend))
            answer = _refused(kind, words, "busy")
        except tool_process.TargetChanged as changed:
            answer = _refused(kind, _another_board(changed, named or port), "another board")
        else:
            answer = object.__new__(Held)
            answer.port, answer._thread = canonical_port(port), threading.get_ident()
            answer._open, answer._read, answer._at_the_end = True, None, at_the_end
            # The folders are put on the stack later, so they are removed before this.
            at_the_end.callback(setattr, answer, "_open", False)
        yield answer


@contextmanager
def _one_work(engine: FlashEngine, on_the_port, of_the_tool) -> Iterator[None]:
    """Have the engine find the work *of_the_tool* by the port that was named as well, for as long
    as either is held. So a stop by the port reaches the work that writes, and whoever asks for the
    port lets go of it once a tool that was not seen gone is: nobody else asks for the tool."""
    port = on_the_port.port
    with engine._lock:
        # One list, so a tool that was not seen gone keeps both.
        on_the_port.held = of_the_tool.held
        of_the_tool.ownership.push(on_the_port.ownership.pop_all())
        if on_the_port.stop.is_set():
            of_the_tool.stop.set()
        engine._busy_ports[port] = of_the_tool
    try:
        yield
    finally:
        with engine._lock:
            if not of_the_tool.held:
                engine._busy_ports[port] = on_the_port


def _refused(kind: JobKind, words: str, why: str) -> Refused:
    return Refused(f"{_NOT_DONE[kind]} {words}", why)


def _cancelled(kind: JobKind) -> Refused:
    return Refused(f"Cancelled. {_NOT_DONE[kind]}", "cancelled")


def _another_board(changed: tool_process.TargetChanged, port: str) -> str:
    return str(changed) or (
        f"The board on {port} changed or could not be confirmed, so the next tool did not start. "
        "Refresh and choose the board again.")


def run(request: Request, tell: Line, *, engine: FlashEngine,
        registry: Registry | None = None) -> Result:
    """Do *request*, and say what it came to. *tell* gets each line of the run. A step that refuses
    ends the job, and nothing after it runs."""
    job, target = request.job, request.target
    if isinstance(job, Probe) or isinstance(target, OnDrive):
        words = _NO_PROBE if isinstance(job, Probe) else _NO_DRIVE_DOOR
        return Result("flash", _refused("flash", words, "no way"))
    kind = _JOB_KINDS[type(job)]
    registry = firmwares.registry() if registry is None else registry
    how = _way_of(request, registry)
    if how is None:
        return Result(kind, resolve(request, Known(registry)))
    known_so_far: dict[str, object] = {}
    with _hold(request, how.with_, engine) as held:
        try:
            outcome = held if isinstance(held, Refused) else _steps(
                held, request, how, registry, engine, tell, known_so_far)
        except (NotAdmitted, tool_process.StaleMark) as error:
            outcome = _refused(kind, str(error), "not admitted")
        except tool_process.TargetChanged as changed:
            port = canonical_port(target.port) if isinstance(target, OnPort) else held.port
            outcome = _refused(kind, _another_board(changed, port), "another board")
        except downloads.Cancelled:
            outcome = _cancelled(kind)
    return Result(kind, outcome, **known_so_far)


def _steps(held: Held, request: Request, how: How, registry: Registry, engine: FlashEngine,
           tell: Line, known_so_far: dict[str, object]) -> Outcome:
    """The steps of ``run`` once the port is held. *known_so_far* gets the fields of its
    ``Result``, which stay where a later step raises."""
    kind = _JOB_KINDS[type(request.job)]
    record, board = backends()[how.with_], None
    if record.reads_board:
        if not isinstance(request.target, OnPort) or record.port != "handed":
            return _refused(kind, "Choose a serial port for this job.", "no port")
        board = held.read_board(tell)
        known_so_far.update(chip=board.chip, not_read=board.why)
        if tool_process.stop_asked():
            return _cancelled(kind)
    known = _gathered(request, how, record, registry, board, engine)
    if isinstance(known, Refused):
        return known
    if known.release:
        known_so_far["not_asked"] = known.release.not_asked
    plan = resolve(request, known)
    if isinstance(plan, Refused):
        return plan
    known_so_far.update(plan=plan, chip=plan.chip, mode=plan.mode,
                        release=plan.build.release if plan.build else "")
    if request.reviewed is not None and plan.digest() != request.reviewed:
        return _refused(kind, _NOT_THE_PLAN, "another plan")
    if isinstance(plan.write, CopyToVolume):
        return _refused(kind, _NO_UF2_DOOR, "no way")
    if plan.backend != record.name:
        return _refused(kind, _ANOTHER_WAY, "another way")
    if _names_a_path(plan, known.programs[record.name]):
        return _refused(kind, _A_PATH, "not checked")
    if kind != "backup" and not isinstance(plan.write, Refused) and not _writes(plan):
        return _refused(kind, _NOT_A_WRITE, "not a write")
    if record.ended is None:
        return _refused(kind, _NO_VERDICT.format(tool=record.tool or record.label), "no verdict")

    checked = _checked_files(held, request, plan, record, tell)
    if isinstance(checked, Refused):
        return checked
    known_so_far["kept_copy"] = next((
        proof.file.kept_on for proof in checked.values()
        if proof.file.from_kept and proof.file.release == known_so_far["release"]), "")
    # Before the pass: a value that the board gives stands in the arguments of the write, and work
    # that only reads a board can be stopped without a word on a write.
    plan = _read_first(held, request, plan, known, checked, record, engine, tell, known_so_far)
    if not isinstance(plan, Plan):
        return plan
    known_so_far["plan"] = plan
    if isinstance(plan.write, Refused):
        return plan.write
    # The version is asked of the tool itself, and no tool starts for a write that gets no pass.
    if refusal := _unfit(held, plan, checked):
        return refusal
    version = _version_of(record, plan.write.program, tell)
    cleared = _clear(held, plan, checked, engine)
    if isinstance(cleared, Refused):
        return cleared
    admitted, command = cleared
    end = _perform(held, plan, admitted, record, tell)
    outcome, lines = _conclude(kind, end, ended=record.ended, stages=record.stages.get(version),
                               command=command)
    for line in lines:
        toolrun._tell(tell, tool_process.RunnerNotice(line))
    return outcome


def _way_of(request: Request, registry: Registry) -> How | None:
    """How ``resolve`` goes about *request*, which is asked before a board is read: a job with no
    port is held by the name of its tool. None where the firmware is not known."""
    job = request.job
    if not isinstance(job, Firmware):
        return How("esptool", backends()["esptool"].options())
    profile = registry.find(job.profile)
    if not isinstance(profile, Profile):
        return None
    name, chip = way(profile, job.build)
    board = next((each for each in profile.boards if each.name == job.board), None)
    if name != profile.flash.with_ and (board is None or board.chip in (None, chip)):
        return How(name, backends()[name].options())
    return profile.how_for(board)


def _gathered(request: Request, how: How, record: Backend, registry: Registry,
              board: BoardRead | None, engine: FlashEngine) -> Known | Refused:
    """What the plan goes by. Nothing is fetched and no program is started for it."""
    release = file = None
    if isinstance(request.job, Firmware):
        profile = registry.find(request.job.profile)
        release = builds(profile)
        if isinstance(profile.source, GithubRelease) and not release.not_asked:
            release = Release(not_asked=_NO_LISTING)
    elif isinstance(request.job, OwnFile | Restore):
        file = _own_file(request.job)
        if isinstance(file, Refused):
            return file
    # The record of esptool finds no program: the app brings it, and its module says how it runs.
    program = (esptool.installed() if record is esptool.BACKEND
               else record.find(how.options) if record.find else Program())
    volumes = {row["drive"]: row["label"] for row in engine.uf2_drives()
               } if record.name == "uf2" else {}
    return Known(registry, board, release, file, {record.name: program}, volumes)


def _own_file(job: OwnFile | Restore) -> Build | Refused:
    if isinstance(job, OwnFile):
        what = firmware_files.what_is(job.name)
        if what is None:
            return Refused(f"Nothing was written. There is no firmware file called {job.name}.",
                           "no file")
        return Build(job.name, what.chip, job.name, pin=job.sha256)
    path = backup.path_of(job.name)
    if path is None:
        return Refused(f"Nothing was written. There is no backup called {job.name}.", "no file")
    kept = backup.record_of(path)
    if not kept.get("sha256") or not kept.get("chip"):
        return _refused("restore", _NO_RECORD.format(name=job.name), "no record")
    if kept["sha256"] != job.sha256:
        return _refused("restore", _RECORD_DIFFERS.format(name=job.name), "changed")
    return Build(job.name, kept["chip"], job.name, pin=job.sha256)


def _names_a_path(plan: Plan, program: Program) -> bool:
    """Whether a start of *plan* has a file of this computer among its words, or is of another
    program than the one that was found. A command with the name of a file that lies where the app
    was started is refused too: nothing tells the two apart."""
    steps = [step for step in (*plan.reads, plan.write) if isinstance(step, RunTool)]
    if any(step.program != program for step in steps):
        return True
    words = {word.prefix if isinstance(word, File) else word for step in steps
             for word in step.argv if isinstance(word, str | File)}
    return any(_is_a_path(part, whole=part == word) for word in words for part in _parts(word))


def _parts(word: str) -> Iterator[str]:
    """Each piece of *word* that a tool could take for the name of a file, *word* itself with them.
    What sets a value apart differs by the tool and can stand in a name too, so every piece between
    two such signs is one, the longer ones with the signs in them."""
    signs = [found.start() for found in re.finditer(r"[^\w./\\~-]", word)]
    starts = {0, *(at + 1 for at in signs)}
    if word[:1] in ("-", "/") and word[1:2] != "-":
        # -fname, and -xfname where x is an option of its own.
        starts.update(range(2, len(word)))
    return (word[start:end] for start in sorted(starts) for end in (*signs, len(word))
            if start < end)


def _is_a_path(part: str, *, whole: bool) -> bool:
    if os.path.isabs(part) or os.path.isfile(part):
        return True
    # A folder holds files that nobody checked. A bare word is a command first: folders are called
    # "firmware" or "flash" where people start the app.
    if os.path.isdir(part) and (not whole or "/" in part or "\\" in part):
        return True
    # Some tools for Windows look up the names that such a pattern stands for themselves.
    return glob.has_magic(part) and any(map(os.path.exists, glob.iglob(part)))


def _writes(plan: Plan) -> bool:
    return isinstance(plan.write, RunTool) and plan.write.touches == "writes board"


def _checked_files(held: Held, request: Request, plan: Plan, record: Backend, tell: Line,
                   ) -> dict[str, Checked] | Refused:
    """Have each file of *plan* here, and hold it to the plan and to the board."""
    kind = _JOB_KINDS[type(plan.job)]
    checked: dict[str, Checked] = {}
    if not plan.files:
        return checked
    folder = _closed_folder(held)
    if folder is None:
        return _refused(kind, _NO_FOLDER, "no folder")
    for ref in plan.files:
        if ref.role in checked:
            raise ValueError(f"two files of the plan have the role {ref.role}")
        proof = _file_of(ref, request, plan, folder.path, tell)
        if isinstance(proof, KeptFile):
            proof = images.check(proof, ref.expect, takes=record.takes)
        if isinstance(proof, Checked) and held._read is not None:
            proof = images.against_board(proof, held._read)
        if isinstance(proof, Refused):
            return replace(proof, reason=f"{_NOT_DONE[kind]} {proof.reason}")
        checked[ref.role] = proof
    return checked


def _file_of(ref: FileRef, request: Request, plan: Plan, folder: str,
             tell: Line) -> KeptFile | Refused:
    job, build = request.job, plan.build
    if not ref.url:
        if isinstance(job, OwnFile | Restore) and ref.name == job.name:
            store = "firmware-files" if isinstance(job, OwnFile) else "backups"
            return fetch.staged(job.name, job.sha256, store=store, role=ref.role)
        return Refused(_NO_MAKER.format(role=ref.role), "no file")
    # What is said of the build is not true of a boot file that comes from another place.
    said = downloads.Said(updated_at=build.updated_at, chip=build.chip, label=build.label,
                          firmware=plan.profile, release=build.release, build=build.name,
                          ) if build and build.url == ref.url else downloads.Said()
    with downloads.for_work(SimpleNamespace(is_set=tool_process.stop_asked)):
        return fetch.obtain(ref, purpose=fetch.Purpose.FIRMWARE, into=folder,
                            network=request.network, said=said, on_line=tell)


def _read_first(held: Held, request: Request, plan: Plan, known: Known,
                checked: Mapping[str, Checked], record: Backend, engine: FlashEngine, tell: Line,
                known_so_far: dict[str, object]) -> Plan | Outcome:
    """Run the starts of *plan* that write nothing, and give the plan that they leave: the board's
    own table fills the places of the write. A job that is a backup is done with them, so its
    outcome comes back in the place of a plan."""
    kind, table = _JOB_KINDS[type(plan.job)], None
    made: Outcome = Refused(_NOT_DONE["backup"], "")
    for step in plan.reads:
        if left := engine._left_on_the_port():
            return _refused(kind, left, "port held")
        if tool_process.stop_asked():
            return _cancelled(kind)
        output = next((word.role for word in step.argv
                       if isinstance(word, File) and word.role not in checked), "")
        if output in _BACKUPS:
            made = _back_up(held, step, output, plan, record, tell, known_so_far)
            if kind != "backup" and not isinstance(made, Written):
                words, why = ((made.reason, made.why) if isinstance(made, Refused)
                              else (made.message, made.stopped))
                return Refused(f"Pre-flash backup did not pass: {words} {_NOT_DONE[kind]}",
                               why or "no backup")
            continue
        where = {role: proof.file.path for role, proof in checked.items()}
        if output:
            folder = _closed_folder(held)
            if folder is None:
                return _refused(kind, _NO_FOLDER, "no folder")
            where[output] = os.path.join(folder.path, "read")
        end = _start(step, held.port, where, record, tell)
        if isinstance(end, Refused):
            return replace(end, reason=f"{_NOT_DONE[kind]} {end.reason}")
        if refusal := _not_read_well(kind, end, record):
            return refusal
        if output == esptool._BOARDS_TABLE:
            try:
                table = Path(where[output]).read_bytes()
            except OSError:
                log.warning("the partition table of a board could not be read back", exc_info=True)
                return _refused(kind, "The board's partition table could not be read.",
                                "not read")
    if kind == "backup":
        return made
    if table is None or known.board is None:
        return plan
    size = known.board.flash_mb
    place = firmware_file.app_place(table, size * _MIB if size else None)
    again = resolve(request, replace(known, board=replace(known.board, place=place)))
    if isinstance(again, Plan) and again != _filled(plan, place):
        return _refused(kind, _NOT_THE_PLAN, "another plan")
    return again


def _filled(plan: Plan, place: firmware_file.AppPlace | firmware_file.NoPlace) -> Plan:
    """*plan* with what the board's table may change in it, and nothing else: the two places of the
    write, or on a board with one app the slot data taken out with its file."""
    if not isinstance(plan.write, RunTool) or not isinstance(place, firmware_file.AppPlace):
        return plan
    argv, words, one_app = [], list(plan.write.argv), False
    while words:
        word = words.pop(0)
        if word == FromBoard("app place"):
            word = hex(place.offset)
        elif word == FromBoard("slot data place"):
            if place.which_slot is not None:
                word = hex(place.which_slot)
            elif words[:1] == [File(_SLOT_DATA)]:
                # Only with its file. Any other word after it was reviewed for itself.
                del words[0]
                one_app = True
                continue
        argv.append(word)
    write = replace(plan.write, argv=tuple(argv))
    singles, folders = _files_of(write)
    used = singles.union(*(folder.roles for folder in folders))
    files = tuple(ref for ref in plan.files
                  if not one_app or ref.role != _SLOT_DATA or ref.role in used)
    return replace(plan, files=files, write=write)


def _not_read_well(kind: JobKind, end: ToolEnd, record: Backend) -> Refused | None:
    """Why the job goes no further after a start that writes nothing. None: it does."""
    match end:
        case NotStarted(why=why):
            return _refused(kind, why, "")
        case StoppedBeforeStart() | CutShort(by="cancelled", gone=True):
            return _cancelled(kind)
        case Ended():
            verdict = record.ended(end)
            words = verdict.message or "The tool failed at a step before the write."
            return None if verdict.ok else _refused(kind, words, "")
    stopped = _stopped_by(end)
    words = (tool_process.NOT_SEEN_GONE if not _seen_gone(end)
             else "The app stopped the tool at a step before the write.")
    return _refused(kind, words, stopped)


def _back_up(held: Held, step: RunTool, role: str, plan: Plan, record: Backend, tell: Line,
             known_so_far: dict[str, object]) -> Outcome:
    """Read the board's flash into the store of backups, under a name of its own."""
    board, job = held._read, plan.job
    detected = board is not None and bool(board.flash_mb)
    size = board.flash_mb * _MIB if detected else esptool._4_MB
    suffix = "" if isinstance(job, Backup) else "before flash"
    try:
        path = backup.new_path(plan.chip, suffix)
    except OSError as error:
        log.warning("the store of backups could not be written to", exc_info=True)
        return Failed("No backup was made. The store of backups could not be written to, so the "
                      f"board's flash was not read. The system said: {error.strerror}.")
    made = False
    try:
        end = _start(step, held.port, {role: path}, record, tell)
        if isinstance(end, Refused):
            return end
        outcome, _lines = _conclude("backup", end, ended=record.ended, stages=None, command=())
        if not isinstance(outcome, Written):
            return outcome
        got = os.path.getsize(path) if os.path.isfile(path) else 0
        if got != size:
            return Failed(f"Backup failed. The file came out {got} bytes long, and {size} were "
                          "asked for. It was removed.")
        kept_files.secure_file(path)
        try:
            digest = backup.write_meta(
                path, chip=plan.chip, port=held.port, flash_size=hex(size),
                size_detected=detected,
                label=job.label if isinstance(job, Backup) else suffix)
        except OSError as error:
            log.warning("the record of a backup could not be written", exc_info=True)
            return Failed("Backup failed. The record of the backup could not be written, so the "
                          f"backup was removed. The system said: {error.strerror}.")
        made = True
    finally:
        backup.let_go(path, made=made)
    name = os.path.basename(path)
    if isinstance(job, Backup):
        known_so_far.update(made=name, size=size, sha256=digest, size_detected=detected)
        return outcome if detected else Written(outcome.verified, _CUT_SHORT)
    known_so_far["backup_name"] = name
    return outcome


def _start(step: RunTool, port: str, where: Mapping[str | Folder, str], record: Backend,
           tell: Line) -> ToolEnd | Refused:
    """Run a start of the plan that writes nothing to the board."""
    argv = _argv(step, port, where)
    if isinstance(argv, Refused):
        return argv
    # A step that says it writes the board has no Touch, and the ValueError is a fault of its plan.
    return toolrun.run_tool(tool_process.Command(argv, tool_process.Touch(step.touches)), tell,
                            **_run_as(record, argv))


def _argv(step: RunTool, port: str,
          where: Mapping[str | Folder, str]) -> tuple[str, ...] | Refused:
    """The words that start *step*, with what each stand-in in them stands for."""
    words = list(step.program.start)
    for word in step.argv:
        match word:
            case Port():
                words.append(port)
            case File(role=role, prefix=prefix) if role in where:
                words.append(prefix + where[role])
            case Folder() if word in where:
                words.append(where[word])
            case File(role=role):
                return Refused(f"The app has not checked the {role} file.", "not checked")
            case Folder(roles=roles):
                return Refused(f"The app has not checked these files: {', '.join(roles)}.",
                               "not checked")
            case FromBoard(what=what):
                return Refused(f"The board has not told the {what}.", "not read")
            case _:
                words.append(word)
    return tuple(words)


def _run_as(record: Backend, argv: Sequence[str]) -> dict:
    return {"name": record.tool or record.name, "env": flash_core._tool_environment(),
            "silence": (tool_process.ESPTOOL_SILENCE if flash_core._runs_esptool(argv)
                        else tool_process.TOOL_SILENCE)}


def _version_of(record: Backend, program: Program, tell: Line) -> str:
    """The version of the tool that is about to run, or "" where it is not known. No table of
    another version is taken in its place."""
    match record.version:
        case FromPackage(package=package):
            try:
                return metadata.version(package)
            except metadata.PackageNotFoundError:
                return ""
        case FromTool(forms=forms, pattern=pattern) if program.start:
            called = ntpath.basename(program.start[0]).lower().removesuffix(".exe")
            for words in forms.get(called, ()):
                argv = (*program.start, *words)
                end = toolrun.run_tool(
                    tool_process.Command(argv, tool_process.Touch.COMPUTER), tell,
                    **_run_as(record, argv) | {"silence": _VERSION_WAIT}, whole=_VERSION_WAIT)
                found = (re.search(pattern, "\n".join(end.said))
                         if isinstance(end, Ended) and end.code == 0 else None)
                if found:
                    return found.group(1)
    return ""


def _files_of(write: RunTool) -> tuple[set[str], list[Folder]]:
    return ({word.role for word in write.argv if isinstance(word, File)},
            [word for word in write.argv if isinstance(word, Folder)])


def _unfit(held: Held, plan: Plan, checked: Mapping[str, Checked]) -> Refused | None:
    """Why the write of *plan* gets no pass, as far as that shows before a file is copied."""
    kind, write = _JOB_KINDS[type(plan.job)], plan.write
    if not held._is_here():
        return _refused(kind, "The write was asked for by work that does not hold the port.",
                        "not held")
    if not _writes(plan):
        return _refused(kind, _NOT_A_WRITE, "not a write")
    singles, folders = _files_of(write)
    for role in sorted(singles.union(*(folder.roles for folder in folders))):
        proof = checked.get(role)
        if not isinstance(proof, Checked):
            return _refused(kind, f"The app has not checked the {role} file.", "not checked")
        if proof.board is not held._read:
            return _refused(kind, f"The {role} file was not checked against this board.",
                            "not checked")
    if any(isinstance(word, FromBoard) for word in write.argv):
        # ``_argv`` words it.
        refusal = _argv(write, held.port, dict.fromkeys((*singles, *folders), ""))
        return replace(refusal, reason=f"{_NOT_DONE[kind]} {refusal.reason}")
    return None


def _clear(held: Held, plan: Plan, checked: Mapping[str, Checked],
           engine: FlashEngine) -> tuple[Admitted, tuple[str, ...]] | Refused:
    """The pass for the write of *plan*, and the words that start its tool. Each file of the write
    is copied into a folder of its own, and the tool is handed the copy that was held to what was
    checked. The mark is asked for last, in one step with a look at whether the work was asked to
    stop."""
    kind, write = _JOB_KINDS[type(plan.job)], plan.write
    if refusal := _unfit(held, plan, checked):
        return refusal
    singles, folders = _files_of(write)

    folder, staged = None, {}
    where: dict[str | Folder, str] = {}
    if singles or folders:
        folder = _closed_folder(held)
        if folder is None:
            return _refused(kind, _NO_FOLDER, "no folder")
        places = [(role, folder.path, role) for role in sorted(singles)]
        for number, each in enumerate(dict.fromkeys(folders), 1):
            where[each] = os.path.join(folder.path, f"files {number}")
            os.mkdir(where[each], 0o700)
            places += [(role, where[each], f"{role} in folder {number}") for role in each.roles]
        for role, place, known_as in places:
            file = checked[role].file
            path = os.path.join(place, file.name)
            try:
                digest = _copy(file.path, path)
            except OSError:
                log.warning("the %s file of a write could not be copied", role, exc_info=True)
                return _refused(kind, f"The app could not copy the {role} file for this write.",
                                "not copied")
            if digest != file.sha256:
                return _refused(kind, f"The {role} file changed after it was checked.", "changed")
            staged[known_as] = Staged(path, digest)
            if place == folder.path:
                where[role] = path
    command = _argv(write, held.port, where)
    if left := engine._left_on_the_port():
        return _refused(kind, left, "port held")
    mark = engine._writing()
    if mark is None:
        return _cancelled(kind)
    return admission._admit(door=Door.TOOL, target=held.port, live=held._is_open, mark=mark,
                            argv=command, files=staged, folder=folder), command


def _copy(source: str, to: str) -> str:
    """Copy *source* to the new file *to*, and give the digest of the bytes that were written."""
    digest = hashlib.sha256()
    with open(source, "rb") as file, open(to, "xb") as out:
        while piece := file.read(_MIB):
            digest.update(piece)
            out.write(piece)
    return digest.hexdigest()


def _perform(held: Held, plan: Plan, admitted: Admitted, record: Backend, tell: Line) -> ToolEnd:
    return toolrun.run_write(admitted, held.port, tell,
                             **_run_as(record, plan.write.program.start))


def _closed_folder(held: Held) -> Protection | None:
    """A new folder that only this user can enter, for as long as *held* lasts. The app's own folder
    is the second choice: a computer whose temporary folder cannot be closed can still flash."""
    for place in (tempfile.gettempdir, paths.root):
        try:
            above = Path(place())
            above.mkdir(mode=0o700, parents=True, exist_ok=True)
            made = tempfile.mkdtemp(prefix=_FOLDER_NAME, dir=above)
            held._at_the_end.callback(_remove, made)
            folder = win_acl.secure_dir(made)
            if _is_closed(folder):
                return folder
        except (OSError, paths.HomeUnknown, paths.RootRefused, paths.RootOutside):
            log.warning("a folder for the files of a job could not be made", exc_info=True)
    return None


def _is_closed(folder: Protection) -> bool:
    """As ``run_write`` will ask it of the folder it is handed."""
    if os.name == "nt":
        return folder.applied
    found = os.lstat(folder.path)
    return toolrun._closed_to_others(found.st_mode, found.st_uid, os.geteuid())


def _remove(folder: str) -> None:
    try:
        shutil.rmtree(folder)
    except OSError:
        # A tool that was not seen gone may still read what lies in it.
        log.warning("a folder of a job could not be removed, and is left", exc_info=True)
