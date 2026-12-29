"""Compare a recording with a private survey while its folder stays home."""

import errno
import logging
import secrets
import shutil
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import astuple, dataclass, field
from threading import Lock
from typing import Literal

from src.core.field import streams
from src.core.field.survey_keep import (
    CHECKS,
    CheckResult,
    Difference,
    FileStamp,
    KeepError,
    PartNote,
    Staged,
    Verified,
    adopt,
    keep_lines,
    mark,
    receipt,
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
from .store import SessionStore

MODULES = {
    "untouched": untouched, "bytes": bytes, "parts": parts, "manifest": manifest,
    "pages": pages, "exports": exports, "finished_files": finished, "report": report,
    "map": map, streams.ALERTS.name: alerts, "evidence": evidence, "boards": boards,
    "recovery": recovery,
}
Waiting = Literal["recording", "space", "busy"]


@dataclass(frozen=True)
class Refused:
    session_id: str
    differences: tuple[Difference, ...]
    files: tuple[FileStamp, ...] = field(repr=False)
    notes: tuple[PartNote, ...] = ()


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


class FolderImporter:
    def __init__(self, survey: Survey, store: SessionStore) -> None:
        if _identity(store.root) != _identity(survey.folder):
            raise ValueError("the drive stores must share a folder")
        self.survey = survey
        self.store = store
        self._staging = survey.folder.absolute() / "survey" / "staging"
        self._guard = Lock()
        self._owner = self._scratch = self._pair = self._verified = None

    @contextmanager
    def _exclusive(self):
        if not self._guard.acquire(False):
            raise ImportWaiting("busy")
        try:
            yield
        except _NotPrivate:
            raise
        except OSError as exc:
            if exc.errno == errno.ENOSPC or getattr(
                    exc.__cause__, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL:
                raise ImportWaiting("space") from None
            raise OSError("Could not read or write the drive.") from None
        finally:
            self._guard.release()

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
        try:
            self.survey.revision(session_id)
        except FileNotFoundError:
            pass
        else:
            raise old.FolderUnreadable("this drive already exists")
        if DriveRecorder.active(self.store, session_id) is not None:
            raise ImportWaiting("recording")
        try:
            with self.store.claim(session_id):
                pass
        except ValueError as exc:
            if exc.args == ("This drive is already in use.",):
                raise ImportWaiting("recording") from None
            raise old.FolderUnreadable("invalid recording lock") from None
        for entry in path.iterdir():
            if entry.name != entry.name.casefold() and old._role(entry.name.casefold()):
                raise old.FolderUnreadable("unexpected spelling of a recording file")
        return path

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
        identity = _identity(child)
        if _identity(root) != parent or any(child.iterdir()):
            raise OSError("invalid scratch folder")
        self._owner = child, parent, identity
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

    def _discard(self):
        try:
            if self._scratch:
                self._scratch.close()
            if self._owner:
                shutil.rmtree(self._owned_child())
        except (OSError, sqlite3.Error):
            logging.getLogger(__name__).warning("Could not clean up the temporary drive copy.")
        finally:
            self._owner = self._scratch = self._pair = self._verified = None

    def close(self) -> None:
        with self._exclusive():
            self._discard()
