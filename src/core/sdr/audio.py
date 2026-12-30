"""Receive mono PCM from rtl_fm and serve independent playback cursors."""

import logging
import math
import re
import struct
import time
import uuid
from dataclasses import dataclass
from threading import Event, Lock, Thread
from typing import Literal

from src.core import safety, stop_gate
from src.core.field import codec, files

from . import calibration, discovery, programs, recordings, runner
from .owner import Overtaken, refuse_overtaken
from .recordings import RATE, FileResult

logger = logging.getLogger(__name__)

_FRAME = RATE // 50 * 2
_CAPACITY = 30 * RATE * 2
# A stalled device or file can outlast a blocking stop. Only the device needs the claim.
_STOP_WAIT = 15.0
_RTL_ID = codec.pattern(r"rtlsdr:[A-Za-z0-9_.-]{1,57}")
_FAILURE = re.compile(
    r"failed to open|open failed|usb_claim|libusb error|usb error|no supported devices|"
    r"disconnected|access denied|resource busy|kernel driver is active|library error|"
    r"failed to submit|cb transfer status|no matching devices", re.I,
)


def _argv(path, device, frequency, mode, gain, ppm):
    selector = device.serial if device.id == f"rtlsdr:{device.serial}" else str(device.index)
    args = [path, "-d", selector, "-f", str(frequency)]
    if mode == "wfm":
        args.extend(["-M", "wbfm", "-s", "192000", "-r", str(RATE)])
    else:
        args.extend(["-M", "am" if mode == "am" else "fm", "-s", str(RATE)])
    if gain != "auto":
        args.extend(["-g", f"{gain:.1f}"])
    if ppm:
        args.extend(["-p", str(ppm)])
    return [*args, "-"]


def _goertzel_hiss(samples):
    n = len(samples)
    power = 0.0
    for k in range(4500 * n // RATE, 7500 * n // RATE):
        coefficient = 2 * math.cos(math.tau * k / n)
        a = b = 0.0
        for value in samples:
            a, b = value + coefficient * a - b, a
        power += a * a + b * b - coefficient * a * b
    return math.sqrt(2 * max(0, power)) / n


@dataclass(frozen=True)
class TuneTarget:
    run: str
    receiver_id: str
    stream: str
    old_hz: int
    mode: str
    record: str | None
    kind: str | None
    phase: Literal["idle", "recording", "finishing"]
    revision: int
    prior: FileResult | None


@dataclass(frozen=True)
class TuneResult:
    state: Literal["same", "tuned", "finishing", "unchanged", "stopped"]
    freq_hz: int
    file: FileResult | None
    reason: str


@dataclass(frozen=True)
class ListenSnapshot:
    job_id: str
    receiver_id: str
    ended: bool
    cancelled: bool
    stuck: bool
    requested_gain: str | float
    squelch: int
    phase: str
    record: str | None
    audio_ready: bool
    last_file: FileResult | None
    status: dict
    kind: str | None
    ended_at: float | None
    failed: bool = False
    accepted_frames: int | None = None


class _Stream:
    def __init__(self, frequency, base=0):
        self.id = uuid.uuid4().hex
        self.frequency = frequency
        self.base = self.end = base
        self.frames = files.LiveRing(_CAPACITY // _FRAME)
        self.tail = b""
        self.odd = b""
        self.mean = None
        self.reference = 5800
        self.level = 0.0
        self.gate = True
        self.quiet = 0
        self.last_audio = None
        self.settle = 0.0
        self.progress = ""
        self.warning = ""
        self.failure = ""
        self.gain = None

    def process(self, data, mode, squelch, writer):
        n = len(data) // 2
        raw = struct.unpack(f"<{n}h", data)
        mean = sum(raw) / n
        start = mean if self.mean is None else self.mean
        step = (mean - start) / max(1, n - 1)
        samples = [x - (start + i * step) for i, x in enumerate(raw)]
        self.mean = mean
        if mode == "am":
            overload = min(raw) < 0 or max(raw) >= 32000
            if overload or mean > 16000:
                self.warning = "Strong AM signal. Reduce the gain."
            scale = max(mean, 16000 if overload else 400)
            level = 1 if overload else 1 + math.log10(max(1, mean) / 32768) / 3
        elif mode == "wfm":
            scale = 14456
            level = 3 * math.sqrt(sum(x * x for x in samples) / n) / scale
        else:
            scale = 10240
            level = self.level
            if n >= 64:
                hiss = _goertzel_hiss(samples)
                self.reference = min(12000, max(self.reference, hiss))
                level = 20 * math.log10(self.reference / max(1, hiss)) / 30
        self.level = min(1.0, max(0.0, level))
        if mode == "wfm" or self.level >= squelch / 10:
            self.quiet = 0
            self.gate = True
        elif self.level < squelch / 10 - 0.05:
            self.quiet += n
            if self.quiet >= RATE * 2 // 5:
                self.gate = False

        if self.gate:
            clipped = [min(1.0, max(-1.0, x / scale)) for x in samples]
            pcm = struct.pack(f"<{n}h", *(round(x * 32767) for x in clipped))
            if writer:
                writer.offer(struct.pack(f"<{n}h", *(round(x * 16384) for x in clipped)), True)
        else:
            pcm = bytes(len(data))
            if writer:
                writer.offer(b"", False)
        block = self.tail + pcm
        if len(block) >= _FRAME:
            self.frames.add(block[:_FRAME])
            self.tail = block[_FRAME:]
        else:
            self.tail = block
        self.end += len(pcm)
        self.last_audio = time.monotonic()
        self.progress = "Receiving."

    def read(self, cursor, limit):
        cursor = min(self.end, max(self.base, self.end - _CAPACITY, cursor))
        index, offset = divmod(cursor - self.base, _FRAME)
        page = self.frames.since(index)
        blocks = page.rows[:(limit + offset + _FRAME - 1) // _FRAME]
        if len(blocks) == len(page.rows):
            blocks.append(self.tail)
        pcm = b"".join(blocks)[offset:offset + limit]
        return pcm, cursor + len(pcm), self.level, self.gate


class _Session:
    def __init__(self, claim, frequency, mode, squelch, gain):
        self.claim = claim
        self.mode = mode
        self.squelch = squelch
        self.gain = gain
        self.stream = _Stream(frequency)
        self.lock = Lock()
        self.writer = None
        self.last_file: FileResult | None = None
        self._revision = 0
        self.reserved = None
        self.stuck = False
        self.exit_checked = Event()
        self.ended_at = None

    def active(self):
        if self.claim.cancel.is_set() or self.stream.failure:
            raise ValueError(self.stream.failure or "Listening has ended.")

    def audio_ready(self):
        last = self.stream.last_audio
        return (not self.claim.cancel.is_set() and not self.stream.failure
                and last is not None and time.monotonic() - last < 3)

    @property
    def revision(self):
        # A writer can seal itself at the size or free space limit.
        return self._revision + int(bool(self.writer and self.writer.closing))

    @property
    def phase(self):
        if not self.writer:
            return "idle"
        return "finishing" if self.writer.closing else "recording"

    def collect(self):
        if self.writer and self.writer.done.is_set():
            self.last_file = self.writer.result
            self._revision = self.revision + 1
            self.writer = None

    def ready(self, *, stopped=None):
        # Asked before anything else: a session that STOP ALL has already ended would otherwise
        # say only that listening ended.
        refuse_overtaken(stopped, "recording")
        self.active()
        self.collect()
        if self.writer or self.reserved:
            raise ValueError("Session changed or already recording. Refresh audio files.")
        if not self.audio_ready():
            raise ValueError("Wait for receiver audio before recording.")
        return self.stream

    def attach(self, writer, stream, *, stopped=None) -> None:
        with self.lock:
            if self.ready(stopped=stopped) is not stream:
                raise ValueError("The listening session changed.")
            writer.stream = stream
            # A press lands before this hold and is seen here, or after it and finds a session
            # that records.
            with stop_gate.beginning(stopped) as late:
                if late:
                    raise Overtaken(safety.STOPPED_FIRST.format("recording"))
                self.writer = writer
            try:
                writer.start()
            except BaseException:
                self.writer = None
                raise
            self._revision += 1

    def seal(self):
        writer = self.writer
        if writer and not writer.closing:
            writer.request_close()
        return writer

    def finish_recording(self, timeout=None, *, record=None, kind=None):
        with self.lock:
            self.collect()
            if record is not None and (not self.writer or self.writer.record != record
                                       or kind and self.writer.kind != kind):
                raise ValueError("This recording is no longer active. Refresh audio files.")
            writer = self.seal()
        if writer:
            writer.done.wait(timeout)
            with self.lock:
                self.collect()
            return writer

    def target(self):
        self.active()
        self.collect()
        if self.reserved:
            raise ValueError("A frequency change is already in progress.")
        writer = self.writer
        return TuneTarget(self.claim.job_id, self.claim.receiver_id, self.stream.id,
                          self.stream.frequency, self.mode, writer and writer.record,
                          writer and writer.kind, self.phase, self.revision, self.last_file)

    def receive(self, stream, chunk):
        data = stream.odd + chunk
        size = len(data) & ~1
        stream.odd = data[size:]
        for pos in range(0, size, _FRAME):
            with self.lock:
                if self.stream is not stream or self.claim.cancel.is_set() or stream.failure:
                    return
                self.collect()
                stream.process(data[pos:min(size, pos + _FRAME)], self.mode, self.squelch, self.writer)

    def listen(self, stream, device, path):
        ppm = calibration.applied_ppm(device.id)
        argv = _argv(path, device, stream.frequency, self.mode, self.gain, ppm)
        opened = time.monotonic()
        diagnostic_size = 0

        def diagnostic(line):
            nonlocal diagnostic_size
            diagnostic_size += len(line.encode("utf-8")) + 1
            if diagnostic_size > 256 * 1024:
                stream.failure = "Too much receiver output."
            if _FAILURE.search(line):
                stream.failure = "Receiver unavailable. Check USB access and the driver."
            for index, serial, _ in discovery._rtl_rows(line):
                if device.serial and index == device.index and serial != device.serial:
                    stream.failure = "The receiver serial number changed."
            used = re.search(r"Using device (\d{1,5}):", line)
            if used and int(used[1]) != device.index:
                stream.failure = "The receiver index changed."
            if re.search(r"PLL not locked|failed to set|overload", line, re.I):
                stream.warning = "Check tuner lock, gain and correction."
            gain = re.search(r"gain set to (automatic|[+-]?\d{1,3}(?:\.\d+)?)", line, re.I)
            if gain:
                stream.gain = "auto" if gain[1].lower() == "automatic" else float(gain[1])
            if stream.last_audio is None and re.search(r"gain|tuned to|output at", line, re.I):
                stream.progress = "Waiting for audio."

        def cancelled():
            if self.claim.cancel.is_set() or stream.failure:
                return True
            now = time.monotonic()
            if stream is not self.stream:
                return bool(stream.progress) or now - opened >= 3
            if stream.last_audio is None:
                if now - opened >= 8:
                    stream.failure = "No audio from the receiver."
            elif now - stream.last_audio >= 3:
                stream.failure = "Receiver audio stopped."
            return bool(stream.failure)

        return runner.run_program(argv, on_line=diagnostic, should_cancel=cancelled,
                                  on_bytes=lambda data: self.receive(stream, data))

    def run(self, device, path):
        while not self.claim.cancel.is_set():
            stream = self.stream
            end = self.listen(stream, device, path)
            with self.lock:
                if not end.seen_gone:
                    self.stuck = True
                    self.stream.failure = "The receiver did not stop."
                    return
                if self.stream is stream:
                    if not self.claim.cancel.is_set() and not stream.failure:
                        stream.failure = "Receiver audio ended." if end.ok else "Receiver failed."
                    return
            if self.claim.cancel.wait(0.5):
                return
            while (delay := self.stream.settle - time.monotonic()) > 0:
                if self.claim.cancel.wait(delay):
                    return
            device = calibration.select_receiver(self.claim.receiver_id)


class ListenService:
    def __init__(self, owner, ctx):
        self._owner = owner
        self._lock = Lock()
        self._sessions = {}
        self._ended = files.LiveRing(4)
        self._closed = False

    def start(self, receiver_id, freq_hz, mode, squelch, gain, *, stopped=None) -> str:
        _RTL_ID(receiver_id)
        codec.integer(freq_hz, 1, 2_000_000_000)
        codec.choice("am", "fm", "nfm", "wfm")(mode)
        codec.number(squelch, 0, 10)
        if gain != "auto":
            gain = codec.number(gain, 0, 60)
        job = uuid.uuid4().hex
        with self._lock:
            if self._closed:
                raise ValueError("Listening is closed.")
            claim = self._owner.claim(receiver_id, job, stopped=stopped, what="listening session")
            try:
                program = programs.find("rtl_fm")
                if not program:
                    raise ValueError("rtl_fm is unavailable.")
                device = calibration.select_receiver(receiver_id)
                session = _Session(claim, freq_hz, mode, squelch, gain)
                session.thread = Thread(target=self._run, args=(session, device, program.path),
                                        name="sdr-listen", daemon=True)
                self._sessions[job] = session
                session.thread.start()
            except BaseException:
                self._sessions.pop(job, None)
                self._owner.release(claim)
                raise
        return job

    def _run(self, session, device, path):
        try:
            session.run(device, path)
        except Exception:
            logger.exception("Listening failed")
            with session.lock:
                session.stream.failure = "Listening failed. Check the log."
        finally:
            session.claim.cancel.set()
            with session.lock:
                session.seal()
                if not session.stuck:
                    self._owner.release(session.claim)
                session.exit_checked.set()
            session.finish_recording()
            if not session.stuck:
                with self._lock:
                    session.ended_at = time.time()
                    self._sessions.pop(session.claim.job_id)
                    self._ended.add(session)

    def _get(self, job):
        with self._lock:
            if job in self._sessions:
                return self._sessions[job]
            for session in self._ended.items():
                if session.claim.job_id == job:
                    return session
        raise ValueError("Unknown listening session.")

    def target(self, id) -> TuneTarget:
        session = self._get(id)
        with session.lock:
            return session.target()

    def tune(self, id, freq_hz, *, expected: TuneTarget | None = None) -> TuneResult:
        codec.integer(freq_hz, 1, 2_000_000_000)
        session = self._get(id)
        with session.lock:
            target = session.target()
            if expected is not None and expected != target:
                raise ValueError("The listening session changed. Review again.")
            if target.phase == "finishing":
                raise ValueError("Still finishing. Review Tune again when the file is ready.")
            if target.old_hz == freq_hz:
                reason = "Already tuned." + (" Recording continues." if target.record else "")
                return TuneResult("same", freq_hz, None, reason)
            writer = session.seal()
            session.reserved = target
        try:
            completed = not writer or writer.done.wait(recordings.SAVE_WAIT)
            with session.lock:
                session.collect()
                stream = session.stream
                file = writer.result if writer and writer.done.is_set() else None
                if (session.claim.cancel.is_set() or stream.failure
                        or self._owner.owner_of(target.receiver_id) != id):
                    return TuneResult("stopped", stream.frequency, file,
                                      stream.failure or "The receiver stopped. Frequency unchanged.")
                off = f"Recording is off. Still receiving {target.old_hz} Hz."
                if not completed:
                    return TuneResult("finishing", stream.frequency, file,
                                      "Still finishing. Review Tune again when the file is ready. " + off)
                if (session.reserved is not target or stream.id != target.stream
                        or session.revision != target.revision + (2 if writer else 0)
                        or writer and (not file or session.last_file is not file)):
                    return TuneResult("unchanged", stream.frequency, file,
                                      "The listening session changed. Review again.")
                if file and file.state not in ("closed", "silent"):
                    return TuneResult("unchanged", stream.frequency, file, file.reason + " " + off)
                session.stream = _Stream(freq_hz, stream.end)
                session.stream.settle = time.monotonic() + 0.4
                session._revision += 1
                return TuneResult("tuned", freq_hz, file, f"Retuning to {freq_hz} Hz.")
        finally:
            with session.lock:
                session.reserved = None

    def set_squelch(self, id, squelch):
        session = self._get(id)
        with session.lock:
            session.active()
            session.squelch = codec.number(squelch, 0, 10)

    def pcm(self, id, cursor, max_bytes) -> tuple[bytes, int, float, bool]:
        """Cursors count bytes across retunes and only advance by whole samples."""
        codec.integer(cursor)
        codec.integer(max_bytes, 2)
        if cursor % 2:
            raise ValueError("Expected a whole sample offset.")
        session = self._get(id)
        with session.lock:
            data = session.stream.read(cursor, max_bytes & ~1)
            if not data[0] and session.claim.cancel.is_set():
                raise ValueError(session.stream.failure or "Listening has ended.")
            return data

    def record(self, id, on, *, record=None, stopped=None):
        """Return the started take's ID. Omitting the ID on Stop targets the current take."""
        codec.boolean(on)
        session = self._get(id)
        if not on:
            session.finish_recording(timeout=recordings.SAVE_WAIT, record=record)
            return
        with session.lock:
            session.collect()
            if session.writer and not session.writer.closing:
                session.active()
                return session.writer.record
            stream = session.ready(stopped=stopped)
        writer = recordings.Writer(stream.frequency, session.mode)
        session.attach(writer, stream, stopped=stopped)
        return writer.record

    def status(self, id) -> dict:
        return self.snapshot(id).status

    def snapshot(self, id) -> ListenSnapshot:
        return self._snapshot(self._get(id))

    def snapshots(self) -> tuple[ListenSnapshot, ...]:
        with self._lock:
            sessions = (*self._sessions.values(), *reversed(self._ended.items()))
        return tuple(self._snapshot(session) for session in sessions)

    def ended_dropped(self) -> int:
        return self._ended.stats()["dropped"]

    @staticmethod
    def _snapshot(session) -> ListenSnapshot:
        with session.lock:
            stream = session.stream
            session.collect()
            writer = session.writer
            file = session.last_file
            ended = session.claim.cancel.is_set()
            # The legacy stop route waits for both the program and its last file.
            released = session.exit_checked.is_set() and not session.stuck and not writer
            progress = stream.progress or ("Retuning." if stream.settle else "Opening receiver.")
            if ended:
                progress = ("Stopped." if released else
                            "Receiver asked to stop. Release not confirmed.")
            phase = session.phase
            status = dict(
                freq_hz=stream.frequency, mode=session.mode, gain=stream.gain,
                progress=stream.failure or progress, released=released, stopping=ended and not released,
                warning=(file.reason if file and not writer else "") or stream.warning,
                recording=phase == "recording", finishing=phase == "finishing",
                phase=phase, record=writer and writer.record, file=file and file.wire(),
                audioReady=session.audio_ready(),
                dropped=writer.dropped if writer else file.dropped if file else 0,
            )
            return ListenSnapshot(session.claim.job_id, session.claim.receiver_id,
                                  session.ended_at is not None, ended, session.stuck,
                                  session.gain, session.squelch, phase, status["record"],
                                  status["audioReady"], file, status, writer and writer.kind,
                                  session.ended_at, bool(stream.failure), writer and writer.accepted)

    def request_stop(self, id, *, timeout=0.3) -> bool:
        session = self._get(id)
        session.claim.cancel.set()
        if not session.exit_checked.wait(timeout):
            return False
        if session.stuck:
            raise RuntimeError(session.stream.failure)
        return self._owner.owner_of(session.claim.receiver_id) is None

    def stop(self, id):
        session = self._get(id)
        session.claim.cancel.set()
        session.thread.join(_STOP_WAIT)
        if session.stuck:
            raise RuntimeError(session.stream.failure)
        return not session.thread.is_alive()

    def active_recordings(self) -> tuple[tuple[str, str | None], ...]:
        with self._lock:
            sessions = tuple(self._sessions.items())
        active = []
        for key, session in sessions:
            with session.lock:
                session.collect()
                writer = session.writer
                if writer:
                    record = None if writer.closing else writer.record
                    active.append((key, record))
        return tuple(active)

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        return bool(self._sessions)

    def cancel_overtaken(self) -> None:
        """Stop the sessions a STOP ALL came after, as ``cancel_all`` stops every one. One asked
        for since the last press is neither told nor waited for."""
        self._cancel(every=False)

    def cancel_all(self) -> None:
        """Tell every session to stop and wait up to ``_STOP_WAIT`` seconds in all for them to
        end. One still reading then keeps its stick until it ends, and is told again by the next
        stop."""
        self._cancel(every=True)

    def _cancel(self, *, every: bool) -> None:
        with self._lock:
            sessions = [session for session in self._sessions.values()
                        if every or session.claim.overtaken()]
            for session in sessions:
                session.claim.cancel.set()
        deadline = time.monotonic() + _STOP_WAIT
        for session in sessions:
            session.thread.join(max(0.0, deadline - time.monotonic()))

    def close(self):
        with self._lock:
            self._closed = True
        self.cancel_all()


def build(ctx):
    owner = ctx.service("receiver_owner")
    return ListenService(owner, ctx) if owner is not None else None
