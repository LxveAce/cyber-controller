"""Local mono PCM recordings and their WAV library."""

import re
import shutil
import struct
import time
from datetime import UTC, datetime
from itertools import count
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, Thread

from src.core import install
from src.core.field import files
from src.core.field.sdr import Recording


RATE = 24000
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
        if not match or path.is_symlink():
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


class Writer:
    """Keep disk operations off the receiver thread. Only open intervals enter the queue."""

    def __init__(self, freq_hz: int, mode: str):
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
        self._thread = Thread(target=self._run, name="wav-writer", daemon=True)
        self._thread.start()

    def offer(self, pcm: bytes, gate: bool) -> None:
        if self._closing.is_set() or self.done.is_set():
            return
        if not gate:
            self._gap = True
        elif pcm:
            try:
                self._queue.put_nowait((pcm, self._gap))
                self._gap = False
            except Full:
                self.dropped += 1

    @property
    def closing(self) -> bool:
        return self._closing.is_set()

    def close(self, timeout=None) -> None:
        self._closing.set()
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
            files.write_at(part, 0, _header(0))
            return part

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
                block = _GAP + pcm if gap and size else pcm
                size += files.append_bytes(part, block[:_LIMIT - size])
                if size >= _LIMIT:
                    break
        except OSError:
            self.error = "Could not write the recording."
        finally:
            try:
                if part is not None:
                    # A failed append may still have written complete samples.
                    payload = part.stat().st_size - 44
                    if 0 < payload <= _LIMIT and payload % 2 == 0:
                        files.write_at(part, 0, _header(payload))
                        files.promote(part, part.with_suffix(".wav"))
                    else:
                        self.error = "Incomplete recording."
            except OSError:
                self.error = "Could not finish the recording."
            self.done.set()
