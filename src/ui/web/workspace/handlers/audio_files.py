"""Keep the input timeline alongside a squelch-gated session WAV."""

import json
import re
import shutil
import time
from dataclasses import asdict, dataclass, field, replace
from hashlib import sha256
from threading import Lock

from flask import abort

from src.core.field import files
from src.core.sdr import recordings

from .parity_audio_recording import KEY, SessionWriter, _folders, _stat
from .wire_listen_live import _service, require_acknowledged

LOG_NAME = re.compile(r"([a-f0-9]{32})-([a-f0-9]{32})\.gaps")
MAX_SPANS = 32
MAX_ROWS = 50


@dataclass
class Timeline:
    hz: int
    mode: str
    started: int = field(default_factory=lambda: time.time_ns() // 1000)
    omitted: int = 0
    dropped: int = 0
    queueLoss: int = 0
    intervals: int = 0
    spans: list = field(default_factory=list)
    name: str = ""
    saved: int | None = None
    storageLoss: int | None = None
    state: str = "Recording"

    def gap(self, kind, start, end):
        self.intervals += 1
        if len(self.spans) < MAX_SPANS:
            self.spans.append([kind, start, end])
        if kind == "Squelch":
            self.omitted += end - start
        else:
            self.dropped += 1
            self.queueLoss += end - start

    @classmethod
    def read(cls, path):
        if _stat(path).st_size > 8192:
            raise ValueError
        data = json.loads(path.read_bytes())
        if not isinstance(data, dict) or data.keys() != cls.__dataclass_fields__.keys():
            raise ValueError
        item = cls(**data)
        counts = (item.hz, item.started, item.omitted, item.dropped, item.queueLoss,
                  item.intervals, item.saved, item.storageLoss)
        if (not all(type(n) is int and 0 <= n < 2**53 for n in counts)
                or item.mode not in ("am", "fm", "nfm", "wfm")
                or item.state not in ("Closed", "Interrupted", "Storage stopped", "No audible audio",
                                      "Queue overflow")
                or not isinstance(item.name, str)
                or bool(item.name) != bool(item.saved)
                or (item.name and (not recordings._NAME.fullmatch(item.name)
                                    or not item.name.endswith(f"_{item.hz}Hz_{item.mode}.wav")))
                or not isinstance(item.spans, list)
                or len(item.spans) != min(item.intervals, MAX_SPANS)):
            raise ValueError
        for kind, start, end in item.spans:
            if (not isinstance(kind, str) or kind not in ("Queue", "Squelch") or type(start) is not int
                    or type(end) is not int or not 0 <= start < end < 2**53):
                raise ValueError
        return item


class LoggedWriter(SessionWriter):
    def __init__(self, session, history, finished):
        self.timeline = Timeline(session.stream.frequency, session.mode)
        self.origin = session.stream.end
        self.muted_at = None
        self.accepted = 0
        self.history = history
        self.finished = finished
        self.lock = Lock()
        super().__init__(session)

    def snapshot(self):
        with self.lock:
            log = replace(self.timeline, spans=self.timeline.spans.copy())
            if log.state == "Recording" and (self.closing or self.done.is_set()):
                log.state = "Finishing"
            offset = (self.stream.end - self.origin) // 2
            if self.muted_at is not None and offset > self.muted_at:
                log.gap("Squelch", self.muted_at, offset)
            return dict(runId=self.run, record=self.record, **asdict(log))

    def close(self, timeout=None):
        with self.lock:
            self._end_mute((self.stream.end - self.origin) // 2)
        super().close(timeout)

    def _end_mute(self, offset):
        if self.muted_at is not None and offset > self.muted_at:
            self.timeline.gap("Squelch", self.muted_at, offset)
            self.muted_at = None

    def offer(self, pcm, gate):
        # The stream advances its byte cursor after offering even a short, muted block.
        with self.lock:
            if self.closing or self.done.is_set():
                return
            offset = (self.stream.end - self.origin) // 2
            if not gate:
                if self.muted_at is None:
                    self.muted_at = offset
                return
            self._end_mute(offset)
            before = self.dropped
            super().offer(pcm, True)
            if self.dropped != before:
                self.timeline.gap("Queue", offset, offset + len(pcm) // 2)
            else:
                self.accepted += len(pcm) // 2

    def _run(self):
        super()._run()
        log = self.timeline
        saved = 0
        name = ""
        try:
            if self.part:
                path = self.part.with_suffix(".wav")
                if _stat(path).st_ino == self.inode and recordings.validate(path)["valid"]:
                    saved = (_stat(path).st_size - 44) // 2
                    name = path.name
        except (OSError, ValueError):
            self.error = "Could not verify the finished WAV."
        with self.lock:
            self._end_mute((self.stream.end - self.origin) // 2)
            log.name = name
            log.saved = saved
            log.storageLoss = self.accepted - saved
            if self.error or log.storageLoss or not self.closing:
                log.state = "Storage stopped"
            elif self.stream.failure:
                log.state = "Interrupted"
            elif log.dropped:
                log.state = "Queue overflow"
            else:
                log.state = "Closed" if saved else "No audible audio"
        try:
            if self.history != _folders()[1]:
                raise ValueError
            path = self.history / f"{self.run}-{self.record}.gaps"
            files.atomic_write_private(path, json.dumps(asdict(log)).encode())
        except (OSError, ValueError):
            self.error = "Gap log unavailable on disk."
            self.finished(self, False)
        else:
            self.finished(self, True)


def bind(services):
    active = {}
    unsaved = files.LiveRing(16)
    lock = Lock()

    def finished(writer, persisted):
        with lock:
            if not persisted:
                unsaved.add(dict(writer.snapshot(), logUnsaved=True))
            del active[writer.record]

    def session_for(run):
        try:
            return _service(services, False)._get(run)
        except ValueError:
            abort(409, description="Choose a current listening session.")

    def report(run):
        if run and not KEY.fullmatch(run):
            abort(409, description="Choose a listening session.")
        with lock:
            rows = [writer.snapshot() for writer in active.values()]
            rows.extend(unsaved.items())
        rows = [row for row in rows if not run or row["runId"] == run]
        seen = {row["record"] for row in rows}
        unavailable = 0
        try:
            _, history = _folders()
            for path in history.glob("*.gaps"):
                match = LOG_NAME.fullmatch(path.name)
                if not match or (run and match[1] != run) or match[2] in seen:
                    continue
                try:
                    item = Timeline.read(path)
                    rows.append(dict(runId=match[1], record=match[2], **asdict(item)))
                except (OSError, TypeError, ValueError, RecursionError):
                    unavailable += 1
        except (OSError, ValueError):
            if not rows:
                abort(409, description="Check the local recording folder and its permissions.")
            unavailable += 1
        if run and not rows and not unavailable:
            session_for(run)
        rows.sort(key=lambda row: row["started"], reverse=True)
        return dict(kind="audioGaps", session=run, logs=rows[:MAX_ROWS], rate=recordings.RATE,
                    withheld=max(0, len(rows) - MAX_ROWS), unavailable=unavailable,
                    lostLogs=unsaved.dropped)

    def ready(call, session):
        stream = session.stream
        # The receiver's own pair, not the request's: another document may have retuned it.
        require_acknowledged(call.request, freq_hz=stream.frequency, mode=session.mode)
        if (session.writer or session.claim.cancel.is_set() or stream.failure
                or stream.frequency != call.request["freq_hz"]
                or stream.last_audio is None or time.monotonic() - stream.last_audio >= 3):
            abort(409, description="Check the frequency, audio input and active recording.")
        try:
            library, history = _folders()
        except (OSError, ValueError):
            abort(409, description="Choose a local recording folder without links.")
        identity = sha256(f"{library}:{history}:{id(stream)}".encode()).hexdigest()
        return session.claim.job_id, str(stream.frequency), session.mode, str(session.squelch), identity

    def subjects(call):
        session = session_for(call.request["runId"])
        with session.lock:
            return ready(call, session)

    def begin(call):
        run = call.request["runId"]
        session = session_for(run)
        with services.field.starting() as admitted:
            if not admitted:
                abort(503, description="The app is closing.")
            with session.lock:
                if ready(call, session) != call.subjects:
                    abort(409, description="Listening changed. Review the recording again.")
                try:
                    library, history = _folders()
                    folder = next(p for p in (library, *library.parents) if p.exists())
                    if shutil.disk_usage(folder).free < 32 * 1024 * 1024:
                        abort(409, description="Recording requires 32 MiB of free space.")
                    with lock:
                        writer = LoggedWriter(session, history, finished)
                        active[writer.record] = writer
                except (OSError, ValueError):
                    abort(409, description="Cannot start recording. Check local storage.")
                session.writer = writer
                session.recording_warning = ""
                session.dropped = 0
        return report(run)

    def finish(call):
        run = call.request["runId"]
        session = session_for(run)
        with session.lock:
            if (not isinstance(session.writer, LoggedWriter)
                    or session.writer.record != call.request["record"]):
                abort(409, description="This logged recording is no longer active.")
            session.finish_recording(timeout=0.3)
        return report(run)

    def listing(call):
        return report(call.request["runId"])

    begin.subjects = subjects
    begin.review = lambda call: (
        f"Record {call.subjects[0]} at {call.subjects[1]} Hz in {call.subjects[2]} "
        f"with squelch {call.subjects[3]}. Save audible audio to a local WAV and log gaps. "
        "Check local restrictions before recording or sharing audio.")
    begin.classify = lambda call: ({"WRITES"}, set())
    finish.classify = lambda call: ({"STOP"}, set())
    listing.classify = lambda call: ({"READ"}, set())
    return {"listen.logAudio": begin, "listen.finishLoggedAudio": finish, "listen.audioGaps": listing}
