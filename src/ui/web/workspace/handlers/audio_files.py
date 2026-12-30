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
from src.core.sdr.owner import Overtaken

from .parity_audio_recording import (
    KEY,
    SessionWriter,
    _folders,
    _stat,
    finish_writer,
    ready,
    recording_index,
)
from .wire_listen_live import _service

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
    kind = "logged"

    def __init__(self, session, history, finished):
        super().__init__(session)
        self.history = history
        self.retire = finished
        self.muted_at = None
        self.log_saved = False

    def start(self):
        self.timeline = Timeline(self.hz, self.mode)
        self.origin = self.stream.end
        super().start()

    def snapshot(self):
        with self.lock:
            log = replace(self.timeline, spans=self.timeline.spans.copy())
            if self.closing and not self.done.is_set():
                log.state = "Finishing"
            offset = (self.stream.end - self.origin) // 2
            if self.muted_at is not None and offset > self.muted_at:
                log.gap("Squelch", self.muted_at, offset)
            row = dict(runId=self.run, record=self.record, **asdict(log))
            if self.done.is_set() and not self.log_saved:
                row["logUnsaved"] = True
            return row

    def request_close(self):
        with self.lock:
            if not self.closing:
                self._end_mute((self.stream.end - self.origin) // 2)
                self._closing.set()

    def _end_mute(self, offset):
        if self.muted_at is not None and offset > self.muted_at:
            self.timeline.gap("Squelch", self.muted_at, offset)
            self.muted_at = None

    def _offer(self, pcm, gate):
        # The stream advances its byte cursor after offering even a short, muted block.
        offset = (self.stream.end - self.origin) // 2
        if not gate:
            if self.muted_at is None:
                self.muted_at = offset
            return
        self._end_mute(offset)
        super()._offer(pcm, True)
        if self.dropped != self.timeline.dropped:
            self.timeline.gap("Queue", offset, offset + len(pcm) // 2)

    def _run(self):
        super()._run()
        log = self.timeline
        with self.lock:
            log.name = self.name or ""
            log.saved = self.frames or 0
            log.storageLoss = self.storage_loss
            # An unfinished log must not attest to a successful close.
            log.state = "Interrupted"
        self._write_log()

    def _write_log(self):
        try:
            if self.history != _folders()[1]:
                raise ValueError
            path = self.history / f"{self.run}-{self.record}.gaps"
            files.atomic_write_private(path, json.dumps(asdict(self.timeline)).encode())
        except (OSError, ValueError):
            self.log_saved = False
        else:
            self.log_saved = True

    def _publish(self, result):
        result = super()._publish(result)
        log = self.timeline
        with self.lock:
            if result.state == "closed":
                log.state = "Closed"
            elif result.state == "silent":
                log.state = "No audible audio"
            elif self.error or result.storage_loss or result.receipt is False:
                log.state = "Storage stopped"
            elif result.dropped:
                log.state = "Queue overflow"
            else:
                log.state = "Interrupted"
        if self.log_saved and log.state != "Interrupted":
            self._write_log()
        if not self.log_saved:
            result = replace(result, state="partial" if result.name else "failed",
                             reason=(result.reason + " Gap log unavailable on disk.").strip())
        return replace(result, omitted=log.omitted, log_saved=self.log_saved)

    def _work(self):
        super()._work()
        self.retire(self, self.result)


def bind(services):
    index = recording_index(services)
    active = {}
    unsaved = files.LiveRing(16)
    lock = Lock()

    def finished(writer, result):
        with lock:
            if not result.log_saved:
                unsaved.add(dict(writer.snapshot(), state=writer.timeline.state, logUnsaved=True))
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

    def selection(call, session, stopped=None):
        stream = ready(call, session, stopped)
        try:
            library, history = _folders()
        except (OSError, ValueError):
            abort(409, description="Choose a local recording folder without links.")
        identity = sha256(f"{library}:{history}:{stream.id}".encode()).hexdigest()
        return stream, history, (session.claim.job_id, str(stream.frequency), session.mode,
                                 str(session.squelch), identity)

    def subjects(call):
        return selection(call, session_for(call.request["runId"]))[2]

    def begin(call):
        run = call.request["runId"]
        session = session_for(run)
        stream, history, selected = selection(call, session, call.stopped)
        if selected != call.subjects:
            abort(409, description="Listening changed. Review the recording again.")
        try:
            folder = next(p for p in (history, *history.parents) if p.exists())
            if shutil.disk_usage(folder).free < 32 * 1024 * 1024:
                abort(409, description="Recording requires 32 MiB of free space.")
            writer = LoggedWriter(session, history, finished)
        except (OSError, ValueError):
            abort(409, description="Cannot start recording. Check local storage.")
        with services.field.starting() as admitted:
            if not admitted:
                abort(503, description="The app is closing.")
            with lock:
                try:
                    index.attach(session, writer, stream, stopped=call.stopped)
                except (ValueError, Overtaken) as error:
                    abort(409, description=str(error))
                active[writer.record] = writer
        return report(run)

    def finish(call):
        run = call.request["runId"]
        file = finish_writer(session_for(run), call.request["record"], "logged")
        return dict(report(run), file=file)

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
