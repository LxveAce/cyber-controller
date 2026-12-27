"""Prepared Software OS writes for the local workspace."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from src.core import host_platform as platform
from src.core import os_catalog
from src.core.backends import sd_backend as sd
from src.core.storage import paths

_DISK_FIELDS = ("identity", "medium_id", "disk_id", "device", "name",
                "size", "bus", "system", "boot", "fixed", "labels", "labels_known")
_BUSES = {"USB", "SD", "MMC"}
_READY_SECONDS = 900
log = logging.getLogger(__name__)


@dataclass
class _Job:
    work_id: str
    owner: str
    disk: dict
    folder: str
    scratch: tempfile.TemporaryDirectory
    phase: str = "resolve"
    prepared: os_catalog.PreparedImage | None = None
    confirmation: str = ""
    question: str = ""
    message: str = ""
    may_be_incomplete: bool = False
    terminal: bool = False
    thread: threading.Thread | None = None
    ready_at: float = 0
    previous_unfinished: bool = False
    stop: threading.Event = field(default_factory=threading.Event)


class OSWorkService:
    def __init__(self, on_event: Callable[[dict], None], *, scratch_root: Path | None = None,
                 clock: Callable[[], float] = time.monotonic):
        self._on_event = on_event
        self._scratch_root = scratch_root
        self._note_root = scratch_root / "os-writes" if scratch_root is not None else None
        self._clock = clock
        self._lock = threading.RLock()
        self._choices: dict[str, tuple[str, dict]] = {}
        self._jobs: dict[str, _Job] = {}
        self._busy: set[str] = set()
        self._closing = False

    @staticmethod
    def _valid_disk(disk: dict) -> bool:
        size = disk.get("size")
        return (isinstance(disk.get("device"), str) and bool(disk["device"])
                and isinstance(disk.get("identity"), str) and bool(disk["identity"].strip())
                and isinstance(disk.get("name"), str) and bool(disk["name"].strip())
                and isinstance(size, int) and 0 < size < sd._MAX_SD_BYTES
                and str(disk.get("bus", "")).upper() in _BUSES
                and disk.get("system") is False and disk.get("boot") is False
                and disk.get("fixed") in (True, False, None)
                and disk.get("labels_known") is True
                and isinstance(disk.get("labels"), list)
                and all(isinstance(label, str) for label in disk["labels"]))

    @staticmethod
    def _scan() -> list[dict]:
        return sd.detect_sd_cards(lambda _line: None)

    def _note_path(self, disk: dict) -> Path:
        digest = hashlib.sha256()
        medium = disk.get("medium_id") or disk.get("disk_id") or "blank"
        digest.update(f"{medium}\0{disk['size']}".encode())
        key = digest.hexdigest()
        root = self._note_root
        if root is None:
            root = paths.dir("os-writes")
        return root / f"{key}.json"

    @classmethod
    def _fresh_disk(cls, selected: dict) -> dict:
        disks = cls._scan()
        matches = [disk for disk in disks if disk.get("device") == selected["device"]]
        if len(matches) != 1 or not cls._valid_disk(matches[0]):
            raise ValueError("drive is absent, ambiguous, or no longer supported")
        current = matches[0]
        if sum(disk.get("identity") == current["identity"] for disk in disks) != 1:
            raise ValueError("drive identity is ambiguous")
        for name in _DISK_FIELDS:
            if current.get(name) != selected.get(name):
                raise ValueError(f"drive {name} changed since selection")
        return current

    def choices(self, owner: str) -> list[dict]:
        disks = self._scan()
        permission_reason = sd.raw_write_permission_reason()
        offered = []
        with self._lock:
            self._expire_ready()
            if self._closing:
                raise ValueError("application is closing")
            self._choices = {key: value for key, value in self._choices.items()
                             if value[0] != owner}
            for disk in disks:
                if permission_reason and self._valid_disk(disk):
                    offered.append({"selection": None, "device": disk["device"],
                                    "name": disk["name"],
                                    "unavailable_reason": permission_reason})
                    continue
                if not self._valid_disk(disk):
                    if disk.get("unavailable_reason"):
                        offered.append({"selection": None, "device": disk["device"],
                                        "name": disk["name"],
                                        "unavailable_reason": disk["unavailable_reason"]})
                    continue
                if sum(other.get("device") == disk["device"] or
                       other.get("identity") == disk["identity"] for other in disks) != 1:
                    continue
                token = secrets.token_urlsafe(24)
                self._choices[token] = (owner, dict(disk))
                offered.append({"selection": token, "device": disk["device"],
                                "name": disk["name"], "size": disk["size"],
                                "bus": disk["bus"], "fixed": disk["fixed"],
                                "labels": list(disk["labels"]),
                                "previous_write_unfinished": self._note_path(disk).exists()})
        return offered

    def _event(self, job: _Job, phase: str | None = None) -> None:
        try:
            self._on_event({"work_id": job.work_id, "phase": phase or job.phase,
                            "terminal": job.terminal, "message": job.message,
                            "may_be_incomplete": job.may_be_incomplete})
        except Exception:
            log.exception("OS work event could not be delivered for %s", job.work_id)

    def _stage(self, job: _Job, phase: str) -> None:
        with self._lock:
            job.phase = phase
            self._event(job)

    def _finish(self, job: _Job, phase: str, message: str, *, incomplete: bool = False) -> None:
        with self._lock:
            if job.terminal:
                return
            job.phase = phase
            job.message = message
            job.may_be_incomplete = incomplete
            job.terminal = True
            self._busy.discard(job.disk["identity"])
            self._event(job)
        try:
            job.scratch.cleanup()
        except OSError:
            log.warning("temporary OS image folder could not be removed: %s", job.folder,
                        exc_info=True)

    def _expire_ready(self) -> None:
        now = self._clock()
        for job in self._jobs.values():
            if job.phase == "ready" and now - job.ready_at >= _READY_SECONDS:
                self._finish(job, "failure", "erase question expired; nothing was written")

    def start(self, image_id: str, selection: str, owner: str) -> str:
        entry = os_catalog.get_image(image_id)
        with self._lock:
            self._expire_ready()
            if self._closing:
                raise ValueError("application is closing")
            choice = self._choices.pop(selection, None)
            if choice is None or choice[0] != owner:
                raise ValueError("select a drive from a fresh list")
            disk = self._fresh_disk(choice[1])
            if disk["identity"] in self._busy:
                raise ValueError("drive is busy with another OS write")
            scratch = tempfile.TemporaryDirectory(
                prefix="cc-os-", dir=self._scratch_root or sd.private_cache_dir("os_work"))
            work_id = secrets.token_urlsafe(18)
            job = _Job(work_id, owner, disk, scratch.name, scratch)
            job.previous_unfinished = self._note_path(disk).exists()
            self._busy.add(disk["identity"])
            self._jobs[work_id] = job
            job.thread = threading.Thread(target=self._prepare, args=(job, entry), daemon=True)
            job.thread.start()
            return work_id

    def _prepare(self, job: _Job, entry: os_catalog.OSImage) -> None:
        try:
            prepared = os_catalog.prepare_os_image(
                entry, job.folder, lambda _line: None,
                on_phase=lambda phase: self._stage(job, phase), require_complete=True,
                cancelled=job.stop.is_set)
            image = Path(prepared.image_path).resolve()
            if image.parent != Path(job.folder).resolve():
                raise ValueError("image is outside its private download directory")
            if image.suffix.lower() != f".{prepared.resolved.image_type}":
                raise ValueError("unsupported image type")
            self._capacity(prepared, job.disk)
            self._fresh_disk(job.disk)
            with self._lock:
                if self._closing:
                    raise ValueError("application is closing")
                job.prepared = prepared
                job.confirmation = secrets.token_urlsafe(24)
                job.question = os_catalog.build_erase_question(
                    job.disk, entry.name, prepared.resolved.version, prepared.digest)
                if job.previous_unfinished:
                    try:
                        recorded = json.loads(self._note_path(job.disk).read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        recorded = {}
                    model = recorded.get("model") or job.disk["name"]
                    size = recorded.get("size") or job.disk["size"]
                    labels = ", ".join(recorded.get("labels") or job.disk["labels"])
                    job.question += (" A write to this drive was not seen to end."
                                     f" The recorded medium was {model} ({size} bytes; "
                                     f"volumes: {labels or 'no named volumes'})."
                                     " The medium must be written again.")
                job.phase = "ready"
                job.ready_at = self._clock()
                self._event(job)
        except Exception as exc:
            self._finish(job, "failure", str(exc))
        finally:
            if self._closing and job.terminal:
                try:
                    job.scratch.cleanup()
                except OSError:
                    log.warning("temporary OS image folder could not be removed: %s", job.folder,
                                exc_info=True)

    @staticmethod
    def _capacity(prepared: os_catalog.PreparedImage, disk: dict) -> None:
        if prepared.size <= 0:
            raise ValueError("image is empty or unreadable")
        padded = ((prepared.size + 511) // 512) * 512 if platform.system() == "Windows" \
            else prepared.size
        if padded > disk["size"]:
            raise ValueError("image including sector padding will not fit the drive")

    def _owned(self, work_id: str, owner: str) -> _Job:
        job = self._jobs.get(work_id)
        if job is None or job.owner != owner:
            raise ValueError("unknown OS work id")
        return job

    def status(self, work_id: str, owner: str) -> dict:
        with self._lock:
            self._expire_ready()
            job = self._owned(work_id, owner)
            result = {"work_id": work_id, "phase": job.phase, "terminal": job.terminal,
                      "message": job.message, "may_be_incomplete": job.may_be_incomplete}
            if job.phase == "ready" and job.prepared is not None:
                prepared = job.prepared
                result["preview"] = {
                    "os": prepared.entry.name, "version": prepared.resolved.version,
                    "source": prepared.resolved.source, "image": Path(prepared.image_path).name,
                    "size": prepared.size, "digest": prepared.digest,
                    "verification": prepared.verification,
                    "disk": {key: job.disk[key] for key in
                             ("device", "name", "size", "bus", "fixed", "labels")},
                    "erase_question": job.question, "confirmation": job.confirmation,
                }
            return result

    def confirm(self, work_id: str, owner: str, confirmation: str, question: str,
                acknowledge_unverified: bool) -> None:
        with self._lock:
            self._expire_ready()
            job = self._owned(work_id, owner)
            if self._closing:
                raise ValueError("application is closing")
            if job.phase != "ready" or job.prepared is None:
                raise ValueError("image is not ready for confirmation")
            if (not secrets.compare_digest(job.confirmation, confirmation)
                    or question != job.question):
                raise ValueError("confirmation no longer matches this image and drive")
            if job.prepared.verification == "unverified" and not acknowledge_unverified:
                raise ValueError("acknowledge that this image has no verified check")
            job.phase = "checking"
            prepared, disk = job.prepared, job.disk
        try:
            self._fresh_disk(disk)
            self._capacity(prepared, disk)
            digest = hashlib.sha256()
            with open(prepared.image_path, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    digest.update(chunk)
            if digest.hexdigest() != prepared.digest or \
                    os.path.getsize(prepared.image_path) != prepared.size:
                raise ValueError("image changed after preparation")
        except Exception as exc:
            with self._lock:
                if job.phase != "checking":
                    job.scratch.cleanup()
                    raise ValueError("application is closing") from exc
                if self._closing:
                    raise ValueError("application is closing") from exc
                if job.phase == "checking":
                    self._finish(job, "failure",
                                 f"confirmation refused: {exc}; nothing was written")
            raise
        with self._lock:
            if job.phase != "checking":
                job.scratch.cleanup()
                raise ValueError("application is closing")
            if self._closing:
                self._finish(job, "failure", "app closed before writing; nothing was written")
                raise ValueError("application is closing")
            job.confirmation = ""
            job.phase = "writing"
            self._event(job)
            job.thread = threading.Thread(target=self._write, args=(job,), daemon=True)
            job.thread.start()

    def cancel(self, work_id: str, owner: str) -> None:
        with self._lock:
            job = self._owned(work_id, owner)
            if job.phase != "ready":
                raise ValueError("only an unconfirmed image can be cancelled")
            self._finish(job, "failure", "erase question cancelled; nothing was written")

    def _write(self, job: _Job) -> None:
        opened = False
        note_path = self._note_path(job.disk)

        def on_open() -> None:
            nonlocal opened
            opened = True

        try:
            assert job.prepared is not None
            note_path.parent.mkdir(parents=True, exist_ok=True)
            note_path.write_text(json.dumps({"model": job.disk["name"],
                                             "size": job.disk["size"],
                                             "labels": job.disk["labels"],
                                             "time": time.time()}), encoding="utf-8")
            rc = os_catalog.write_prepared_image(
                job.prepared, job.disk["device"], lambda _line: None,
                expected_target=job.disk,
                on_phase=lambda phase: self._stage(job, phase), on_open=on_open)
            if rc:
                message = ("write or read-back failed; drive is incomplete and "
                           "must be written again"
                           if opened else "write refused before raw open; nothing was written")
                self._finish(job, "failure", message, incomplete=opened)
            else:
                self._finish(job, "success", "image written and read back")
        except Exception as exc:
            message = (f"write stopped: {exc}; drive is incomplete and must be written again"
                       if opened else f"write refused: {exc}")
            if not opened and "nothing was written" not in message:
                message += "; nothing was written"
            self._finish(job, "failure", message, incomplete=opened)
        finally:
            if opened or not job.previous_unfinished:
                note_path.unlink(missing_ok=True)

    def begin_close(self) -> None:
        with self._lock:
            self._closing = True
            self._choices.clear()
            for job in self._jobs.values():
                if job.phase in ("ready", "checking"):
                    job.confirmation = ""
                    self._finish(job, "failure", "app closed before writing; nothing was written")
                elif job.phase in ("resolve", "fetch", "check"):
                    job.stop.set()
                    job.phase = "failure"
                    job.message = "app closed during preparation; nothing was written"
                    job.terminal = True
                    self._busy.discard(job.disk["identity"])
                    self._event(job)
                elif job.phase in ("writing", "read-back"):
                    self._event(job, "waiting")

    def stop_checking_for_close(self) -> list[str]:
        """Spend confirmations being checked without closing admission for other work."""
        with self._lock:
            stopped = []
            for job in self._jobs.values():
                if job.phase == "checking":
                    stopped.append(job.disk["name"])
                    job.confirmation = ""
                    job.phase = "failure"
                    job.message = "app close requested before writing; nothing was written"
                    job.terminal = True
                    self._busy.discard(job.disk["identity"])
                    self._event(job)
            return stopped

    def active_writes(self) -> list[str]:
        with self._lock:
            return [f"{job.disk['name']} ({job.disk['size']} bytes)"
                    for job in self._jobs.values() if job.phase in ("writing", "read-back")]

    def close_work(self):
        with self._lock:
            return tuple({"target": job.disk["name"], "phase": job.phase}
                for job in self._jobs.values() if not job.terminal)

    def prepare_desktop_close(self) -> list[str]:
        with self._lock:
            writing = self.active_writes()
            if not writing:
                self.begin_close()
            return writing

    def wait_for_close(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        with self._lock:
            writing = [(job, job.thread) for job in self._jobs.values()
                       if job.phase in ("writing", "read-back") and job.thread is not None]
        if writing:
            log.info("Waiting up to %.0f seconds for OS writes to end: %s", timeout,
                     ", ".join(job.disk["name"] for job, _thread in writing))
        for job, thread in writing:
            thread.join(max(0, deadline - time.monotonic()))
            if thread.is_alive():
                raise TimeoutError(f"still writing {job.disk['name']} after the close wait")
        if writing:
            log.info("OS writes ended before app close")

    def wait(self, work_id: str | None = None) -> None:
        with self._lock:
            threads = [job.thread for job in self._jobs.values()
                       if job.thread is not None and (work_id is None or job.work_id == work_id)]
        for thread in threads:
            thread.join()
