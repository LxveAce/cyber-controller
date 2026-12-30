"""Session-bound WAV evidence and reversible local removal for Listen."""

import json
import re
from dataclasses import asdict, dataclass, field, replace
from hashlib import file_digest, sha256
from stat import S_ISREG
from threading import Lock

from flask import abort

from src.core import install, local_paths
from src.core.field import files
from src.core.firmware_artifact import _publish_no_replace
from src.core.sdr import recordings
from src.core.sdr.owner import Overtaken

from .wire_listen_live import require_acknowledged

LIST = "listen.audioFiles"
BEGIN = "listen.beginAudio"
END = "listen.finishAudio"
REMOVE = "listen.removeAudio"
UNDO = "listen.restoreAudio"
KEY = re.compile("[0-9a-f]{32}")
RECEIPT = re.compile(r"([0-9a-f]{32})-([0-9a-f]{32})\.json")


def _folders():
    root = install.sdr_dir()
    library = root / "recordings"
    history = root / "recording-history"
    if not local_paths.is_local_path(str(root), folder=True) or any(
        path.is_symlink() or path.is_junction() for path in (root, library, history)
    ):
        raise ValueError("Unsafe recording folder")
    return library, history


def _stat(path):
    info = path.lstat()
    if not S_ISREG(info.st_mode) or info.st_nlink != 1 or path.is_junction():
        raise ValueError("Expected a local file without links")
    return info


def _digest(path):
    with path.open("rb") as audio:
        return file_digest(audio, "sha256").hexdigest()


def _version(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


@dataclass(frozen=True)
class Take:
    name: str
    inode: int
    digest: str
    state: str
    dropped: int

    @classmethod
    def read(cls, path):
        if _stat(path).st_size > 1024:
            raise ValueError("Invalid recording evidence")
        item = cls(**json.loads(path.read_bytes()))
        if (not recordings._NAME.fullmatch(item.name) or type(item.inode) is not int
                or not re.fullmatch("[0-9a-f]{64}", item.digest)
                or item.state not in ("partial", "closed")
                or type(item.dropped) is not int or item.dropped < 0):
            raise ValueError("Invalid recording evidence")
        return item

    def locate(self, library, history, record):
        original = library / self.name
        held = history / (record + ".wav")
        removed = held.exists() or held.is_symlink()
        source, target = (held, original) if removed else (original, held)
        info = _stat(source)
        if info.st_ino != self.inode or not recordings.validate(source)["valid"]:
            raise ValueError("Recording replaced")
        return source, target, info, "removed" if removed else self.state


class SessionWriter(recordings.Writer):
    """Only the writer knows which same-second name it reserved."""

    kind = "session"

    def __init__(self, session):
        self.run = session.claim.job_id
        self.saved = False
        super().__init__(session.stream.frequency, session.mode)
        self.stream = session.stream

    def _run(self):
        super()._run()
        if not self.name:
            return
        try:
            library, history = _folders()
            path = self.part.with_suffix(".wav")
            if path.parent != library or _stat(path).st_ino != self.inode:
                raise ValueError("Recording replaced")
            # Protect the WAV through log publication and any interruption during it.
            self.take = Take(path.name, self.inode, _digest(path), "partial", self.dropped)
            self.receipt = history / f"{self.run}-{self.record}.json"
            self._write_take(self.take)
        except (OSError, ValueError):
            self.error = ((self.error or "") + " Recording evidence unavailable. "
                          "Check the local recording folder.").strip()

    def _write_take(self, item):
        files.atomic_write_private(self.receipt, json.dumps(asdict(item)).encode())
        self.saved = True

    def _publish(self, result):
        if result.state == "closed" and self.saved:
            try:
                self._write_take(replace(self.take, state=result.state))
            except (OSError, ValueError):
                return replace(result, state="partial", reason="Could not confirm the final receipt.",
                               receipt=False)
        return result

    def _result(self):
        result = super()._result()
        return replace(result, receipt=None if result.state == "silent" else self.saved)

    def row(self):
        result = self.result if self.done.is_set() else None
        path = self.part
        size = None
        if result:
            state = result.state
            name = result.name or ""
            if name:
                size = 44 + 2 * result.frames
        else:
            state = "finishing" if self.closing else "recording"
            name = path.name if path else ""
            if path:
                try:
                    size = _stat(path).st_size
                except (OSError, ValueError):
                    size = None
        return dict(runId=self.run, record=self.record, name=name, state=state,
                    bytes=size, dropped=self.dropped, file=result and result.wire())


@dataclass
class RecordingIndex:
    lock: Lock = field(default_factory=Lock)
    writers: dict[str, SessionWriter] = field(default_factory=dict)

    def attach(self, session, writer, stream, *, stopped=None):
        with self.lock:
            self.writers[writer.record] = writer
            try:
                session.attach(writer, stream, stopped=stopped)
            except BaseException:
                del self.writers[writer.record]
                raise


def recording_index(services):
    # A build binds the command catalogue without opening a field context.
    if services is None or services.field is None:
        return RecordingIndex()
    return vars(services.field).setdefault("_recording_index", RecordingIndex())


def ready(call, session, stopped=None):
    with session.lock:
        stream = session.stream
        require_acknowledged(call.request, freq_hz=stream.frequency, mode=session.mode)
        try:
            session.ready(stopped=stopped)
        except (ValueError, Overtaken) as error:
            abort(409, description=str(error))
        if stream.frequency != call.request["freq_hz"]:
            abort(409, description="Session changed or already recording. Refresh audio files.")
        return stream


def finish_writer(session, record, kind=None):
    try:
        writer = session.finish_recording(timeout=recordings.SAVE_WAIT, record=record, kind=kind)
    except ValueError as error:
        abort(409, description=str(error))
    return writer.result.wire() if writer.done.is_set() else None


def bind(services):
    index = recording_index(services)
    writers = index.writers

    def session_for(run):
        service = services.field.service("listen")
        if service is None:
            abort(503, description="The listening service is unavailable.")
        try:
            return service._get(run)
        except ValueError:
            abort(409, description="Choose a current audio session.")

    def report(run, selected="", message=""):
        try:
            library, history = _folders()
            unfinished = recordings.unfinished()
        except (OSError, ValueError):
            abort(409, description="Check the local recording folders for links.")
        rows = []
        unavailable = 0
        with index.lock:
            for key, writer in tuple(writers.items()):
                if writer.saved and writer.done.is_set():
                    del writers[key]
                elif not run or run == writer.run:
                    rows.append(writer.row())
            for path in sorted(history.glob("*.json"), reverse=True):
                match = RECEIPT.fullmatch(path.name)
                if not match:
                    continue
                owner, record = match.groups()
                if record in writers or run and owner != run:
                    continue
                try:
                    item = Take.read(path)
                    _, _, info, state = item.locate(library, history, record)
                    rows.append(dict(runId=owner, record=record, name=item.name, state=state,
                                     bytes=info.st_size, dropped=item.dropped))
                except (OSError, ValueError, TypeError, RecursionError):
                    unavailable += 1
        if run and not rows and not unavailable:
            session_for(run)
        return dict(kind="sessionAudio", session=run, rows=rows, selected=selected,
                    unavailable=unavailable, message=message, unfinished=unfinished)

    def listing(call):
        return report(call.request["runId"])

    def selection(call, session, stopped=None):
        stream = ready(call, session, stopped)
        try:
            library, _ = _folders()
        except (OSError, ValueError):
            abort(409, description="Choose a local recording folder without links.")
        revision = sha256(f"{library}:{stream.id}".encode()).hexdigest()
        return stream, (session.claim.job_id, str(stream.frequency), session.mode, revision)

    def start_subjects(call):
        return selection(call, session_for(call.request["runId"]))[1]

    def begin(call):
        run = call.request["runId"]
        session = session_for(run)
        stream, subjects = selection(call, session, call.stopped)
        if subjects != call.subjects:
            abort(409, description="The audio session changed. Review again.")
        try:
            writer = SessionWriter(session)
        except (OSError, ValueError):
            abort(409, description="Cannot record. Check local storage and free space.")
        with services.field.starting() as admitted:
            if not admitted:
                abort(503, description="The app is closing.")
            try:
                index.attach(session, writer, stream, stopped=call.stopped)
            except (ValueError, Overtaken) as error:
                abort(409, description=str(error))
        return report(run, writer.record, "Recording started.")

    def finish(call):
        run, record = call.request["runId"], call.request["record"]
        file = finish_writer(session_for(run), record)
        return dict(report(run, record, "Finish requested."), file=file)

    def change(call, apply=False):
        run, record = call.request["runId"], call.request["record"]
        undo = call.command["id"] == UNDO
        if not KEY.fullmatch(run) or not KEY.fullmatch(record):
            abort(409, description="Choose a session recording.")
        with index.lock:
            if record in writers and not writers[record].done.is_set():
                abort(409, description="Only closed files can move. Refresh audio files.")
            try:
                library, history = _folders()
                item = Take.read(history / f"{run}-{record}.json")
                source, target, info, state = item.locate(library, history, record)
                if state != ("removed" if undo else "closed") or item.state != "closed":
                    abort(409, description="Choose a completed recording in the expected folder.")
                if target.exists() or target.is_symlink():
                    abort(409, description="The destination is occupied. Nothing was replaced.")
                if _digest(source) != item.digest or _version(_stat(source)) != _version(info):
                    abort(409, description="The audio changed. Refresh audio files.")
                identity = sha256(f"{source}:{target}:{info.st_mtime_ns}".encode()).hexdigest()
                subjects = run, record, item.name, str(info.st_size), item.digest, identity
                if not apply:
                    return subjects
                if call.subjects != subjects:
                    abort(409, description="Recording changed. Review again.")
                _publish_no_replace(source, target)
            except (OSError, ValueError, TypeError, RecursionError):
                abort(409, description="Recording changed or unavailable. Refresh audio files.")
        message = "Restored to recordings." if undo else "Removed locally. Undo restores this file."
        return report(run, record, message)

    def move(call):
        return change(call, apply=True)

    def review(call):
        run, _, name, size, *_ = call.subjects
        action = ("Restore the local copy to its original name without overwriting another file."
                  if call.command["id"] == UNDO else
                  "Move this file out of recordings into local recovery. Undo restores it.")
        return f"{action} Session {run}. {name} ({size} bytes)."

    begin.subjects = start_subjects
    begin.review = lambda call: (
        f"Record session {call.subjects[0]} at {call.subjects[1]} Hz in {call.subjects[2]} "
        "to a local WAV. Check local restrictions before recording or sharing audio.")
    move.subjects = change
    move.review = review
    listing.classify = lambda call: ({"READ"}, set())
    begin.classify = lambda call: ({"WRITES"}, set())
    finish.classify = lambda call: ({"STOP"}, set())
    move.classify = lambda call: ({"WRITES" if call.command["id"] == UNDO else "ERASES"}, set())
    return {LIST: listing, BEGIN: begin, END: finish, REMOVE: move, UNDO: move}
