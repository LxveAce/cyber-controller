"""What a job on a board comes to: one of four outcomes, read in one place from the way its tool
ended, and the last event a page gets of it.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal, NoReturn

from src.core import tool_process
from src.core.firmware.backend import Commit, Stages, Verdict
from src.core.firmware.outcome import (
    NOT_KNOWN,
    Failed,
    Outcome,
    Performed,
    Refused,
    Unknown,
    Written,
)
from src.core.firmware.toolrun import (
    CutShort,
    Ended,
    NotSeenGone,
    NotStarted,
    StoppedBeforeStart,
    ToolEnd,
    commit_of,
    completed,
    observed_in,
    tells_of_writes,
)

if TYPE_CHECKING:
    from src.core.firmware.plan import Plan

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
