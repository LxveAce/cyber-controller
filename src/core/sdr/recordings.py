"""Local mono PCM recordings and their WAV library."""

import logging
import re
import shutil
import struct
import time
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from itertools import count
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, Lock, Thread
from typing import Literal
from uuid import uuid4

from src.core import install
from src.core.field import files
from src.core.field.sdr import Recording

logger = logging.getLogger(__name__)
_PARTS = set()
RATE = 24000
SAVE_WAIT = 0.3
_MIB = 1024 * 1024
_MIN_TIME = 1704067200
_LIMIT = min(1800 * RATE * 2, 64 * _MIB)
_GAP = bytes(RATE * 2 // 4)
_STAMP = "%Y%m%d-%H%M%S"
_NAME = re.compile(
    r"listen_([0-9]{8}-[0-9]{6})(?:-[1-9][0-9]{0,7})?_"
    r"([1-9][0-9]{0,9})Hz_(am|fm|nfm|wfm)\.wav"
)


def _header(size: int) -> bytes:
    return struct.pack(
        "<4sI8sIHHIIHH4sI", b"RIFF", 36 + size, b"WAVEfmt ", 16,
        1, 1, RATE, RATE * 2, 2, 16, b"data", size,
    )


def validate(path: Path) -> dict:
    """Check the entire fixed PCM header against the actual payload length."""
    path = Path(path)
    try:
        if path.suffix.lower() != ".wav" or path.is_symlink() or not path.is_file():
            return {"valid": False}
        size = path.stat().st_size
        payload = size - 44
        if not 0 < payload <= _LIMIT or payload % 2:
            return {"valid": False}
        with path.open("rb") as stream:
            valid = stream.read(44) == _header(payload)
    except OSError:
        return {"valid": False}
    return dict(valid=valid, sample_rate=RATE, bytes=size, seconds=payload / (2 * RATE))


def list() -> list[dict]:
    folder = install.sdr_dir() / "recordings"
    if folder.is_symlink() or folder.is_junction():
        return []
    rows = []
    for path in sorted(folder.glob("*.wav"), reverse=True):
        match = _NAME.fullmatch(path.name)
        if not match or path.is_symlink() or path.with_suffix(".part") in _PARTS:
            continue
        stamp, hz, mode = match.groups()
        try:
            when = datetime.strptime(stamp + "Z", _STAMP + "%z").timestamp()
        except ValueError:
            continue
        info = validate(path)
        if when >= _MIN_TIME and info["valid"]:
            rows.append(Recording(path.name, when, int(hz), mode, **info).to_json())
    return rows


def unfinished() -> tuple[str, ...]:
    folder = install.sdr_dir() / "recordings"
    if folder.is_symlink() or folder.is_junction():
        return ()
    return tuple(sorted(path.name for path in folder.glob("*.part")
                        if _NAME.fullmatch(path.with_suffix(".wav").name)
                        and not path.is_symlink() and path.is_file()
                        and path.stat().st_size > 44 and path not in _PARTS))


@dataclass(frozen=True)
class FileResult:
    record: str
    kind: Literal["plain", "session", "logged"]
    hz: int
    mode: str
    state: Literal["closed", "silent", "partial", "failed"]
    name: str | None
    frames: int | None
    padding: int | None
    dropped: int
    omitted: int | None
    queue_loss: int | None
    storage_loss: int | None
    receipt: bool | None
    log_saved: bool | None
    reason: str

    def says(self) -> str:
        def count(value):
            return "Unknown" if value is None else str(value)

        def evidence(value):
            return {True: "saved", False: "missing", None: "not required"}[value]

        if self.name:
            label = "Saved" if self.state == "closed" else "Partial WAV"
            detail = f"{label} {self.name} · {self.frames} frames · {self.frames / RATE:g} s"
        elif self.state == "silent":
            detail = "No audible audio. No WAV created. 0 frames · 0 s"
        else:
            detail = "Could not verify a finished WAV. Check local storage. Frames Unknown · Duration Unknown"
        lines = [f"{detail} at {self.hz} Hz {self.mode}", f"{self.kind} recording {self.record}",
                 self.reason, f"Dropped blocks {self.dropped}", f"Padding frames {count(self.padding)}"]
        if self.padding:
            lines.append("File duration includes inserted silence")
        if self.kind == "logged":
            lines.append(f"Samples omitted by squelch {count(self.omitted)}")
        lines.extend((f"Queue samples lost {count(self.queue_loss)}",
                      f"Storage samples lost {count(self.storage_loss)}",
                      f"Receipt {evidence(self.receipt)}", f"Gap log {evidence(self.log_saved)}"))
        return " · ".join(filter(bool, lines))

    def wire(self):
        return dict(record=self.record, kind=self.kind, state=self.state, hz=self.hz,
                    name=self.name, says=self.says())


class Writer:
    """Keep disk operations off the receiver thread. Only open intervals enter the queue."""

    kind = "plain"

    def __init__(self, freq_hz: int, mode: str):
        self.record = uuid4().hex
        self.hz = freq_hz
        self.mode = mode
        self.stream = None
        self.result: FileResult | None = None
        self.part = None
        self.name = None
        self.frames = None
        self.padding = 0
        self.accepted = 0
        self.queue_loss = 0
        self.lock = Lock()
        self.finished = None
        now = time.time()
        if now < _MIN_TIME:
            raise ValueError("Set the system clock before recording.")
        self._stamp = datetime.fromtimestamp(now, UTC).strftime(_STAMP)
        self._suffix = f"_{freq_hz}Hz_{mode}.wav"
        if not _NAME.fullmatch(f"listen_{self._stamp}{self._suffix}"):
            raise ValueError("Invalid recording frequency or mode.")
        self._folder = install.sdr_dir() / "recordings"
        self._folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self._folder.is_symlink() or self._folder.is_junction():
            raise ValueError("Recording folder must be a local directory.")
        if shutil.disk_usage(self._folder).free < 32 * _MIB:
            raise OSError("Recording requires 32 MiB of free space.")
        self.done = Event()
        self.error: str | None = None
        self.dropped = 0
        self._gap = False
        self._queue = Queue(64)
        self._closing = Event()
        self._thread = Thread(target=self._work, name="wav-writer", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def offer(self, pcm: bytes, gate: bool) -> None:
        with self.lock:
            if not self.closing:
                self._offer(pcm, gate)

    def _offer(self, pcm, gate):
        if not gate:
            self._gap = True
        elif pcm:
            try:
                self._queue.put_nowait((pcm, self._gap))
                self.accepted += len(pcm) // 2
                self._gap = False
            except Full:
                self.dropped += 1
                self.queue_loss += len(pcm) // 2

    @property
    def closing(self) -> bool:
        return self._closing.is_set()

    def request_close(self) -> None:
        with self.lock:
            self._closing.set()

    def close(self, timeout=None) -> None:
        self.request_close()
        self._thread.join(timeout)

    def _reserve(self) -> Path:
        for n in count():
            serial = f"-{n}" if n else ""
            final = self._folder / f"listen_{self._stamp}{serial}{self._suffix}"
            if final.exists() or final.is_symlink():
                continue
            part = final.with_suffix(".part")
            try:
                part.touch(mode=0o600, exist_ok=False)
            except FileExistsError:
                continue
            _PARTS.add(part)
            self.part = part
            self.inode = part.lstat().st_ino
            files.write_at(part, 0, _header(0))
            return part

    @property
    def storage_loss(self):
        saved = self.frames - self.padding if self.name else 0
        return max(0, self.accepted - saved)

    def _reason(self):
        reasons = (self.error, self.stream and self.stream.failure,
                   "Some audio could not be recorded." if self.dropped else "",
                   "Audio missing from the WAV." if self.storage_loss else "")
        return " ".join(filter(bool, reasons))

    def _result(self) -> FileResult:
        reason = self._reason()
        if self.name:
            state = "partial" if reason else "closed"
        else:
            state = "failed" if reason else "silent"
        return FileResult(self.record, self.kind, self.hz, self.mode, state, self.name,
                          0 if state == "silent" else self.frames, self.padding, self.dropped,
                          None, self.queue_loss, self.storage_loss, None, None, reason)

    def _publish(self, result):
        return result

    def _work(self):
        try:
            try:
                self._run()
            except Exception:
                logger.exception("Recording failed")
                self.error = "Recording failed. Check the log."
            self.request_close()
            result = self._result()
            if self.finished:
                try:
                    self.finished(self, result)
                except Exception:
                    logger.exception("Recording evidence callback failed")
                    result = replace(result, state="partial" if result.name else "failed",
                                     reason=(result.reason + " Recording evidence unavailable.").strip())
            self.result = self._publish(result)
        except Exception:
            logger.exception("Could not report the recording")
            self.error = "Recording evidence unavailable. Check the log."
            self.result = Writer._result(self)
        finally:
            self.done.set()
            if self.part:
                _PARTS.discard(self.part)

    def _run(self) -> None:
        part = None
        size = 0
        check = time.monotonic() + 5
        try:
            while not self._closing.is_set() or not self._queue.empty():
                if part and time.monotonic() >= check:
                    files.write_at(part, 0, _header(size))
                    if shutil.disk_usage(self._folder).free < 16 * _MIB:
                        self.error = "Recording stopped because disk space is low."
                        break
                    check = time.monotonic() + 5
                try:
                    pcm, gap = self._queue.get(timeout=0.05)
                except Empty:
                    continue
                if part is None:
                    part = self._reserve()
                padding = len(_GAP) if gap and size else 0
                block = (_GAP + pcm if padding else pcm)[:_LIMIT - size]
                try:
                    written = files.append_bytes(part, block)
                except OSError:
                    # A short append can include only a prefix of the separator.
                    written = max(0, part.stat().st_size - 44 - size)
                    self.padding += min(written, padding) // 2
                    raise
                self.padding += min(written, padding) // 2
                size += written
                if written != len(block):
                    self.error = "Only part of the audio could be written."
                    break
                if size >= _LIMIT:
                    self.error = "Recording reached its 64 MiB limit and ended."
                    break
        except OSError:
            self.error = "Could not write the recording."
        finally:
            self.request_close()
            if part is not None:
                try:
                    self._promote(part)
                except (OSError, ValueError):
                    self.error = "Could not finish the recording."

    def _promote(self, part):
        info = part.lstat()
        payload = info.st_size - 44
        if (info.st_ino != self.inode or info.st_nlink != 1 or part.is_symlink()
                or not 0 < payload <= _LIMIT or payload % 2):
            raise ValueError("Incomplete recording.")
        files.write_at(part, 0, _header(payload))
        final = part.with_suffix(".wav")
        files.promote(part, final)
        info = final.lstat()
        if info.st_ino != self.inode or info.st_nlink != 1 or not validate(final)["valid"]:
            raise ValueError("Could not verify the recording.")
        self.frames = (info.st_size - 44) // 2
        self.name = final.name
