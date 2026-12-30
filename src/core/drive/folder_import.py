"""Move a recording into the survey only after its folder and a private copy agree."""

import errno
import logging
import secrets
import shutil
import sqlite3
import time
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from dataclasses import astuple, dataclass, field, replace
from pathlib import Path
from threading import Lock, get_ident
from typing import Literal
from weakref import WeakKeyDictionary

from src.core.field import streams
from src.core.field.drive import DriveSession
from src.core.field.survey_keep import (
    CHECKS,
    CheckResult,
    Difference,
    FileStamp,
    KeepError,
    PartNote,
    Staged,
    Verified,
    admit_from,
    adopt,
    keep_lines,
    mark,
    receipt,
    receipt_ids,
    refuse,
)
from src.core.field.surveydb import Survey, SurveyReadOnly, open_survey

from . import legacy_folder as old
from .checks import (
    Comparison,
    alerts,
    boards,
    bytes,
    evidence,
    exports,
    finished,
    manifest,
    map,
    pages,
    parts,
    pending,
    recovery,
    report,
    untouched,
)
from .recorder import DriveRecorder
from .store import SessionStore, _session_id

MODULES = {
    "untouched": untouched, "bytes": bytes, "parts": parts, "manifest": manifest,
    "pages": pages, "exports": exports, "finished_files": finished, "report": report,
    "map": map, streams.ALERTS.name: alerts, "evidence": evidence, "boards": boards,
    "recovery": recovery,
}
Waiting = Literal["recording", "space", "busy"]
_WAITING = {
    "recording": "This drive is still recording or importing. It can move after that ends.",
    "space": "Not enough room to move this drive.",
    "busy": "Another drive is being moved.",
}
_SAY = {
    "waiting": "This drive has not moved yet.",
    "admitted": "This drive has moved. Its old folder is unchanged.",
    "changed": "This drive has moved. Its old folder is missing or has changed since.",
    "returned": "This drive was sent back to its folder.",
    "retired": "This drive was removed.",
}


@dataclass(frozen=True)
class Refused:
    session_id: str
    differences: tuple[Difference, ...]
    files: tuple[FileStamp, ...] = field(repr=False)
    notes: tuple[PartNote, ...] = ()


@dataclass(frozen=True)
class FolderState:
    session_id: str
    path: Path
    state: Literal["waiting", "admitted", "refused", "unreadable",
                   "changed", "returned", "retired"]
    say: str


class ImportWaiting(Exception):
    def __init__(self, reason: Waiting) -> None:
        self.reason = reason
        super().__init__(reason)


class _NotPrivate(PermissionError):
    pass


def _compare(pair):
    staged = pair.staged
    before = mark(staged)
    results = {}
    used = set()
    for name in (*CHECKS[1:], "untouched"):
        module = MODULES.get(name)
        if module is None:
            result = pending(name)
        else:
            if module in used:
                raise ValueError("each comparison needs its own module")
            used.add(module)
            result = module.check(pair)
        if (type(result) is not CheckResult or type(result.differences) is not tuple
                or any(type(d) is not Difference or d.check != name for d in result.differences)
                or type(result.notes) is not tuple or (name != "parts" and result.notes)
                or any(type(note) is not PartNote for note in result.notes)):
            raise ValueError("invalid drive comparison")
        results[name] = result
    differences = tuple(d for name in CHECKS for d in results[name].differences)
    if differences:
        return Refused(staged.session, differences, staged.files, results["parts"].notes)
    return Verified._after_compare(staged, before, results)


def _writable(survey, private):
    if survey.opened.read_only:
        raise SurveyReadOnly(survey.opened.read_only)
    if private and not survey.opened.private:
        raise _NotPrivate("Cannot keep the drive private.")


def _identity(path):
    untouched.no_links(path)
    stat = path.stat()
    return stat.st_dev, stat.st_ino


def _spelled(path):
    with old._reading("session folder"):
        names = [entry.name for entry in path.iterdir()]
    if any(name != name.casefold() and old._role(name.casefold()) for name in names):
        raise old.FolderUnreadable("unexpected spelling of a recording file")


def _importing(session):
    return session.origin == "import" and session.state in ("waiting", "running", "stopping")


def _same_files(path, files):
    try:
        untouched.no_links(path)
        entries = old._files(path)
        return (entries.keys() == {stamp.name for stamp in files}
                and all(untouched._matches(stamp, entries[stamp.name].lstat()) for stamp in files))
    except (OSError, old.FolderUnreadable):
        return False


def _why_unreadable(reason):
    return f"This drive stays in its folder: {reason}."


def _why_refused(differences):
    found = [one for one in differences if one.file != "pending"]
    first = (found or differences)[0]
    check = first.check.replace("_", " ")
    if not found:
        return f"The {check} check is not ready. The drive stays in its folder."
    where = "the folder" if first.file == "folder" else first.file.replace("-", " ")
    line = f", line {first.line}" if first.line else ""
    more = len(differences) - 1
    others = f" There {'is' if more == 1 else 'are'} {more} more." if more else ""
    return (f"The {check} check found a difference in {where}{line}.{others}"
            " The drive stays in its folder.")


@contextmanager
def _plain_errors():
    try:
        yield
    except _NotPrivate:
        raise
    except OSError as exc:
        if exc.errno == errno.ENOSPC or getattr(
                exc.__cause__, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL:
            raise ImportWaiting("space") from None
        raise OSError("Could not read or write the drive.") from None


class _Turn:
    """Which attempt has a survey now. Two importers of it could each undo what the other kept."""

    def __init__(self):
        self.lock = Lock()
        self.attempt = None


_turns = WeakKeyDictionary()
_turns_lock = Lock()
# All that an open survey can leave in its folder.
_SCRATCH = ("survey.db", "survey.db-wal", "survey.db-shm", "survey.db-journal", "owner.lock")


class FolderImporter:
    def __init__(self, survey: Survey, store: SessionStore) -> None:
        if _identity(store.root) != _identity(survey.folder):
            raise ValueError("the drive stores must share a folder")
        self.survey = survey
        self.store = store
        self._staging = survey.folder.absolute() / "survey" / "staging"
        with _turns_lock:
            self._turn = _turns.setdefault(survey, _Turn())
        self._clear()

    def _clear(self):
        self._owner = self._scratch = self._pair = self._verified = None
        self._made, self._opened = [], False

    @contextmanager
    def _exclusive(self):
        if not self._turn.lock.acquire(False):
            raise ImportWaiting("busy")
        try:
            if self._turn.attempt not in (None, (self, get_ident())):
                raise ImportWaiting("busy")
            with _plain_errors():
                yield
        finally:
            self._turn.lock.release()

    @contextmanager
    def _attempt(self):
        """Hold the survey's turn from the first look until the outcome is kept."""
        with self._exclusive():
            if self._pair or self._turn.attempt:
                raise ImportWaiting("busy")
            self._turn.attempt = self, get_ident()
        try:
            yield
        finally:
            self._turn.attempt = None

    def _has_drive(self, session_id):
        try:
            self.survey.revision(session_id)
        except FileNotFoundError:
            return False
        return True

    def _claimed(self, session_id):
        # Only taking the claim tells of a recording. A fault while it is held does not.
        claim = ExitStack()
        try:
            claim.enter_context(self.store.claim(session_id))
        except ValueError as exc:
            if exc.args == ("This drive is already in use.",):
                raise ImportWaiting("recording") from None
            raise old.FolderUnreadable("invalid recording lock") from None
        return claim

    def _eligible(self, session_id):
        untouched.no_links(self.store.root)
        try:
            path = self.store.folder(session_id)
        except ValueError:
            raise old.FolderUnreadable("invalid session folder") from None
        if not path.is_dir() or not any(p.name == session_id for p in path.parent.iterdir()):
            raise old.FolderUnreadable("missing session folder")
        prior = receipt(self.survey, session_id)
        if prior and prior.state != "refused":
            raise old.FolderUnreadable("this folder has already moved")
        if self._has_drive(session_id):
            raise old.FolderUnreadable("this drive already exists")
        if DriveRecorder.active(self.store, session_id) is not None:
            raise ImportWaiting("recording")
        with self._claimed(session_id):
            pass
        _spelled(path)
        return path

    def folders(self) -> list[FolderState]:
        return [state for _, state in self._listed()]

    def _listed(self):
        with _plain_errors():
            sessions = self.store.root / "sessions"
            untouched.no_links(sessions)
            names = set(receipt_ids(self.survey))
            if sessions.is_dir():
                names.update(entry.name for entry in sessions.iterdir() if entry.is_symlink()
                             or entry.is_junction() or entry.is_dir())
            return [self._look(name, sessions / name) for name in sorted(names)]

    @_plain_errors()
    def _look(self, name, path):
        def listed(state, say=None, started=0.0):
            return started, FolderState(name, path, state, say or _SAY[state])

        try:
            _session_id(name)
        except ValueError:
            return listed("unreadable", _why_unreadable("invalid session folder"))
        kept, homed = receipt(self.survey, name), self._has_drive(name)
        if homed:
            # The drive may have moved between the two reads.
            kept = receipt(self.survey, name)
        if kept and kept.state != "refused":
            if homed != (kept.state == "admitted"):
                raise OSError("a receipt does not match its drive")
            changed = homed and not _same_files(path, kept.files)
            return listed("changed" if changed else kept.state)
        if homed:
            return listed("unreadable", _why_unreadable("this drive already exists"))
        if not kept and DriveRecorder.active(self.store, name) is not None:
            return listed("waiting", _WAITING["recording"])
        try:
            session = self._manifest(path)
        except old.FolderUnreadable as exc:
            return listed("unreadable", _why_unreadable(exc.reason))
        if kept:
            return listed("refused", _why_refused(kept.differences))
        if _importing(session):
            return listed("waiting", _WAITING["recording"])
        return listed("waiting", started=session.started_at)

    def _manifest(self, path):
        entries = old._files(path)
        _spelled(path)
        if "session.json" not in entries:
            raise old.FolderUnreadable("session.json is missing or unreadable")
        with old._reading("session.json"):
            try:
                return self.store.load(path.name)
            except (ValueError, RecursionError):
                raise old.FolderUnreadable("invalid session.json") from None

    def _open(self, files):
        _writable(self.survey, any(f.name == "evidence.jsonl" and f.size for f in files))
        root = self._staging
        untouched.no_links(root)
        if shutil.disk_usage(root.parent).free < 2 * sum(f.size for f in files) + 32 * 1024**2:
            raise ImportWaiting("space")
        root.mkdir(mode=0o700, exist_ok=True)
        parent = _identity(root)
        child = root / secrets.token_hex(16)
        child.mkdir(mode=0o700)
        self._owner = child, parent, _identity(child)
        self._made.append((child, _identity(child)))
        inner = child / "survey"
        inner.mkdir(mode=0o700)
        self._made.append((inner, _identity(inner)))
        if _identity(root) != parent or [*child.iterdir()] != [inner] or any(inner.iterdir()):
            raise OSError("invalid scratch folder")
        self._opened = True
        self._scratch = open_survey(child, app_version=self.store.app_version)
        self._owned_child()
        _writable(self._scratch, True)

    def _owned_child(self):
        child, parent, identity = self._owner
        try:
            if (_identity(self._staging) != parent or child.parent != self._staging
                    or _identity(child) != identity):
                raise OSError("scratch folder changed")
            untouched.no_links(child / "survey" / "survey.db")
        except old.FolderUnreadable:
            raise OSError("scratch folder changed") from None
        return child

    def stage(self, session_id: str) -> Staged | Refused:
        with self._exclusive():
            if self._pair:
                raise ImportWaiting("busy")
            folder = old.read_folder(self._eligible(session_id))
            if _importing(folder.manifest):
                raise ImportWaiting("recording")
            files = tuple(FileStamp(*astuple(item)) for item in folder.files)
            try:
                self._open(files)
                projected = old.recovered_manifest(folder, now=time.time())
                staged = adopt(self.survey, self._scratch, projected, files)
                present = {stamp.name for stamp in files}
                for name in old.ROW_FILES:
                    extra = old.recovered_rows(folder, name)
                    if extra or name + ".jsonl" in present:
                        source = streams.stream(name)
                        select = (old.part_of(folder, manifest=projected)
                                  if source is streams.OBSERVATIONS else None)
                        keep_lines(staged, source, old.file_lines(folder, name),
                                   recovered=extra, part_of=select)
                self._pair = Comparison(folder, projected, staged)
                return staged
            except (KeepError, old.FolderUnreadable) as exc:
                changed = untouched.inventory(folder.path, files)
                if changed:
                    return Refused(session_id, changed, files)
                if isinstance(exc, KeepError):
                    return Refused(session_id, (exc.difference,), files)
                raise
            finally:
                if not self._pair:
                    self._discard()

    def compare(self, staged: Staged) -> Verified | Refused:
        with self._exclusive():
            if not self._pair or self._pair.staged is not staged or self._verified:
                raise ValueError("expected the current staged drive")
            try:
                self._owned_child()
                untouched.no_links(self._pair.folder.path)
                old._files(self._pair.folder.path)
                result = _compare(self._pair)
                if isinstance(result, Verified):
                    self._verified = result
                return result
            except KeepError as exc:
                return Refused(staged.session, (exc.difference,), staged.files)
            except (old.FolderUnreadable, FileNotFoundError):
                changed = untouched.inventory(self._pair.folder.path, staged.files)
                if changed:
                    return Refused(staged.session, changed, staged.files)
                raise
            finally:
                if not self._verified:
                    self._discard()

    def admit(self, verified: Verified) -> DriveSession | Refused:
        with self._exclusive():
            if not self._verified or self._verified is not verified:
                raise ValueError("expected the current compared drive")
            staged = verified.staged
            try:
                self._owned_child()
                with self._claimed(staged.session), self.store.writer_locked():
                    if DriveRecorder.active(self.store, staged.session) is not None:
                        raise ImportWaiting("recording")
                    changed = untouched.inventory(self._pair.folder.path, staged.files)
                    if changed:
                        return Refused(staged.session, changed, staged.files, verified.notes)
                    try:
                        return admit_from(self.survey, verified)
                    except KeepError as exc:
                        return Refused(staged.session, (exc.difference,), staged.files,
                                       verified.notes)
                    except FileExistsError:
                        raise old.FolderUnreadable("this drive already exists") from None
            finally:
                self._discard()

    def import_folder(self, session_id: str) -> DriveSession | Refused:
        with self._attempt():
            return self._import(session_id)

    def _import(self, session_id):
        result = self.stage(session_id)
        if isinstance(result, Staged):
            result = self.compare(result)
        if isinstance(result, Verified):
            result = self.admit(result)
        if isinstance(result, Refused):
            with self._exclusive(), self._claimed(session_id):
                if DriveRecorder.active(self.store, session_id) is not None:
                    raise ImportWaiting("recording")
                try:
                    refuse(self.survey, session_id, result.files, result.differences,
                           notes=result.notes)
                except FileExistsError:
                    raise old.FolderUnreadable("this drive already exists") from None
        return result

    def import_all(self, *, cancelled: Callable[[], bool] | None = None) -> list[FolderState]:
        """Try each waiting folder once, oldest first. A refused one is only tried again by name."""
        listed = self._listed()
        states = {state.session_id: state for _, state in listed}
        waiting = sorted((started, state.session_id) for started, state in listed
                         if state.state == "waiting")
        for _, name in waiting:
            if cancelled and cancelled():
                break
            try:
                with self._attempt():
                    # The drive may have been tried or have moved since it was listed.
                    now = self._look(name, states[name].path)[1]
                    if now.state != "waiting":
                        states[name] = now
                        continue
                    result = self._import(name)
            except old.FolderUnreadable as exc:
                state, say = "unreadable", _why_unreadable(exc.reason)
            except ImportWaiting as exc:
                state, say = "waiting", _WAITING[exc.reason]
            else:
                if isinstance(result, Refused):
                    state, say = "refused", _why_refused(result.differences)
                else:
                    state, say = "admitted", _SAY["admitted"]
            states[name] = replace(states[name], state=state, say=say)
        return list(states.values())

    def _discard(self):
        try:
            if self._scratch:
                self._scratch.close()
            if self._owner:
                self._owned_child()
                if any(_identity(folder) != made for folder, made in self._made):
                    raise OSError("scratch folder changed")
                if self._opened:
                    for name in _SCRATCH:
                        (self._made[-1][0] / name).unlink(missing_ok=True)
                # A folder that holds anything else is not empty, and so it stays.
                for folder, _ in reversed(self._made):
                    folder.rmdir()
        except (OSError, sqlite3.Error):
            logging.getLogger(__name__).warning("Could not clean up the temporary drive copy.")
        finally:
            self._clear()

    def close(self) -> None:
        with self._exclusive():
            self._discard()
