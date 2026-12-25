"""Receive mono PCM from rtl_fm and serve independent playback cursors."""

import math
import re
import struct
import time
import uuid
from threading import Lock, Thread

from src.core.field import codec, files

from . import calibration, discovery, programs, recordings, runner
from .recordings import RATE


_FRAME = RATE // 50 * 2
_CAPACITY = 30 * RATE * 2
# How long a stop of every session waits for them to end. A read from a stick pulled out
# mid-read can hold a session past it; that session is left to end on its own.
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


class _Stream:
    def __init__(self, frequency, base=0):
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
        self.recording_warning = ""
        self.dropped = 0
        self.stuck = False

    def active(self):
        if self.claim.cancel.is_set():
            raise ValueError(self.stream.failure or "Listening has ended.")

    def finish_recording(self, timeout=None):
        if self.writer:
            self.writer.close(timeout)
            if not self.writer.done.is_set():
                return
            self.dropped = self.writer.dropped
            if self.writer.error:
                self.recording_warning = self.writer.error
            elif self.dropped:
                self.recording_warning = "Some audio could not be recorded."
            self.writer = None

    def receive(self, stream, chunk):
        data = stream.odd + chunk
        size = len(data) & ~1
        stream.odd = data[size:]
        for pos in range(0, size, _FRAME):
            with self.lock:
                if self.stream is not stream or self.claim.cancel.is_set() or stream.failure:
                    return
                if self.writer and self.writer.done.is_set():
                    self.finish_recording()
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

    def start(self, receiver_id, freq_hz, mode, squelch, gain) -> str:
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
            claim = self._owner.claim(receiver_id, job)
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
        except (ValueError, OSError, RuntimeError):
            session.stream.failure = "Could not open or read the receiver."
        finally:
            session.claim.cancel.set()
            with session.lock:
                session.finish_recording()
            with self._lock:
                if not session.stuck:
                    self._owner.release(session.claim)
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

    def tune(self, id, freq_hz):
        codec.integer(freq_hz, 1, 2_000_000_000)
        session = self._get(id)
        with session.lock:
            session.active()
            if session.stream.frequency != freq_hz:
                session.finish_recording(timeout=0.3)
                session.stream = _Stream(freq_hz, session.stream.end)
                session.stream.settle = time.monotonic() + 0.4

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

    def record(self, id, on):
        codec.boolean(on)
        session = self._get(id)
        with session.lock:
            if not on or (session.writer and session.writer.done.is_set()):
                session.finish_recording(timeout=0.3)
            if not on:
                return
            session.active()
            stream = session.stream
            if stream.last_audio is None or time.monotonic() - stream.last_audio >= 3:
                raise ValueError("Wait for audio before recording.")
            if session.writer and session.writer.closing:
                raise ValueError("The previous recording is still finishing.")
            if not session.writer:
                session.writer = recordings.Writer(stream.frequency, session.mode)
                session.recording_warning = ""
                session.dropped = 0

    def status(self, id) -> dict:
        session = self._get(id)
        with session.lock:
            stream = session.stream
            if session.writer and session.writer.done.is_set():
                session.finish_recording()
            writer = session.writer
            ended = session.claim.cancel.is_set()
            waiting = "Retuning." if stream.settle else "Opening receiver."
            return dict(freq_hz=stream.frequency, mode=session.mode, gain=stream.gain,
                        progress=stream.failure or ("Stopped." if ended else stream.progress or waiting),
                        warning=session.recording_warning or stream.warning,
                        recording=bool(writer and not writer.closing),
                        finishing=bool(writer and writer.closing),
                        dropped=writer.dropped if writer else session.dropped)

    def stop(self, id):
        session = self._get(id)
        session.claim.cancel.set()
        session.thread.join()
        if session.stuck:
            raise RuntimeError(session.stream.failure)

    def active_recordings(self) -> tuple[tuple[str, str | None], ...]:
        with self._lock:
            sessions = tuple(self._sessions.items())
        active = []
        for key, session in sessions:
            with session.lock:
                writer = session.writer
                if writer and not writer.done.is_set():
                    record = None if writer.closing else getattr(writer, "record", None)
                    active.append((key, record))
        return tuple(active)

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        return bool(self._sessions)

    def cancel_all(self):
        """Tell every session to stop and wait up to ``_STOP_WAIT`` seconds in all for them to
        end. One still reading then keeps its stick until it ends, and is told again by the next
        stop."""
        with self._lock:
            sessions = list(self._sessions.values())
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
