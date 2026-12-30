"""Finished survey files on their way to the services a person chose.

Nothing is sent unless a person queued it and confirmed, or turned on ``uploads.auto_upload``. An
imported file is never queued on its own. Keys stay inside the providers: they are in no log line,
no audit detail and nothing this module returns.
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import Future, wait
from contextvars import copy_context
from dataclasses import dataclass, replace
from pathlib import Path

from src.core import install, wardrive_upload
from src.core.field.source import FileKind
from src.core.uploads import keys
from src.core.uploads.ledger import (
    AUTH,
    DETAIL_LIMIT,
    DONE,
    DUPLICATE,
    NOTHING,
    PENDING,
    REJECTED,
    RETRY,
    STATES,
    UNCONFIRMED,
    WAITING,
    Ledger,
)
from src.core.uploads.wardrift import WardriftProvider

log = logging.getLogger(__name__)

_ENDINGS = (
    ("aircraft.json.gz", FileKind.AIRCRAFT_GZ),
    ("mesh.json.gz", FileKind.MESH_GZ),
    ("aircraft.csv", FileKind.AIRCRAFT_CSV),
    ("mesh.csv", FileKind.MESH_CSV),
    ("summary.csv", FileKind.SUMMARY),
    ("track.csv", FileKind.TRACK),
    ("wigle.csv", FileKind.WIGLE),
)
_COUNTED = {
    DONE: "sent", DUPLICATE: "sent", REJECTED: "refused", NOTHING: "nothing",
    PENDING: "waiting", RETRY: "waiting", AUTH: "waiting", UNCONFIRMED: "unconfirmed",
}
STOPPED_WHILE_QUEUED = "STOP ALL came while this was being queued. Queue it again to send it"
SHARING_NOTES = (
    "These files hold the places you surveyed and what was heard there.",
    "A service keeps what it receives. This app cannot take an upload back.",
)
NO_KEY = "No service has a usable key"
KEPT_HERE = "Saved on this computer. Nothing was queued."
STOPPED_FIRST = "STOP ALL came first. Nothing was queued."
LATER = ("The drive is saved. Its files are still being made ready. They are queued when that is "
         "done, if uploads are on.")
UNREADY = "Upload preparation failed."
#: Seconds a stop that uploads waits for its offer, once, whatever holds the offer up.
PATIENCE = 0.5


#: The admission for a drive that ends without uploading. No queue takes it, so the drive is
#: saved and nothing is queued.
NOT_SENT = object(), 0


def automatic(view) -> bool:
    """Whether a person let ended drives upload on their own. Only a plain yes counts."""
    section = view.get("uploads") if isinstance(view, Mapping) else None
    return isinstance(section, Mapping) and section.get("auto_upload") is True


def _afterwards(offer: Future) -> dict:
    """What an offer came to that nobody waited for."""
    failure = offer.exception()
    if failure is None:
        return {"said": KEPT_HERE} | offer.result()
    log.error("Queuing the files of an ended drive raised %s", type(failure).__name__)
    return {"said": UNREADY, "error": UNREADY}


def listed(labels) -> str:
    *first, last = labels
    return f"{', '.join(first)} and {last}" if first else last


@dataclass(frozen=True)
class UploadFile:
    """A finished file and the name the ledger files its outcomes under.

    ``sent`` is how much of it a service confirmed on an earlier try, for a provider that can go
    on from there. The queue supplies the offset, stop check and job callback for this attempt."""
    key: str
    path: Path
    name: str
    kind: str
    sent: int = 0
    check_stop: Callable[[], None] | None = None
    posted: Callable[[dict[str, str]], None] | None = None


def _check_key(provider) -> dict:
    try:
        answer = dict(provider.test_key())
    except Exception:
        answer = {"ok": False, "state": RETRY, "detail": "The key check stopped unexpectedly"}
    return {
        "ok": answer.get("ok") is True, "state": str(answer.get("state") or ""),
        "detail": str(answer.get("detail") or "")[:DETAIL_LIMIT], "time": int(time.time()),
    }


def _head(path: Path) -> bytes:
    try:
        with path.open("rb") as stream:
            return stream.read(wardrive_upload.CSV_HEAD)
    except OSError:
        return b""


def _digest(path: Path) -> str:
    """The SHA-256 of the file's bytes, or "" when they cannot be read just now."""
    try:
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        return ""


def kind_of(path: Path) -> str:
    name = path.name.lower()
    for ending, kind in _ENDINGS:
        if name == ending or name.endswith("." + ending):
            return kind.value
    if name.endswith(".csv") and _head(path).startswith(b"WigleWifi-"):
        return FileKind.WIGLE.value
    return FileKind.UNKNOWN.value


def upload_file(item) -> UploadFile:
    """Accept an :class:`UploadFile`, a path, or a mapping with ``path`` and optionally ``key``,
    ``name`` and ``kind``. The key defaults to the file name, so two files of one name in different
    sessions need a key of their own."""
    if isinstance(item, UploadFile):
        return item
    given = item if isinstance(item, Mapping) else {"path": item}
    path = Path(given["path"])
    name = str(given.get("name") or path.name)
    return UploadFile(str(given.get("key") or name), path, name, str(given.get("kind") or kind_of(path)))


class ServiceProvider:
    """WiGLE or WDG Wars, with the key the person saved."""

    def __init__(self, service: str, *, transport=wardrive_upload.https_request):
        self.service = service
        self.label = wardrive_upload.PROVIDERS[service].label
        self._transport = transport

    def _token(self) -> str:
        return keys.key(self.service)

    def describe(self) -> dict:
        token = self._token()
        return {"label": self.label, "configured": bool(token), "key": wardrive_upload.mask_key(token)}

    def key_stamp(self) -> str:
        """Changes when the saved key does, without being the key."""
        return hashlib.sha256(self._token().encode("utf-8")).hexdigest()

    def eligible(self, file: UploadFile) -> dict:
        if file.kind not in wardrive_upload.ACCEPTS[self.service]:
            return {"eligible": False, "reason": f"{self.label} does not take this kind of file"}
        if not self._token():
            locked = keys.kept(self.service).state == "closed"
            return {"eligible": False,
                    "reason": keys.LOCKED if locked else f"No {self.label} key is saved"}
        if not file.path.is_file():
            return {"eligible": False, "reason": "The file is no longer there"}
        if file.kind == FileKind.WIGLE.value and not wardrive_upload.has_data_row(_head(file.path)):
            return {"eligible": False, "reason": "The file has no rows yet"}
        return {"eligible": True, "reason": ""}

    def send(self, file: UploadFile, *, progress=None) -> dict:
        def request(*args):
            if file.check_stop is not None:
                file.check_stop()
            return self._transport(*args)

        return wardrive_upload.send_file(
            self.service, file.path, self._token(), kind=file.kind, name=file.name,
            transport=request, progress=progress, sent=file.sent, posted=file.posted,
        )

    def test_key(self) -> dict:
        return wardrive_upload.test_key(self.service, self._token(), transport=self._transport)


class UploadQueue:
    """Sends queued files one at a time and files every answer in the ledger.

    ``providers`` maps a service name to an object with ``eligible(file) -> dict``,
    ``send(file, *, progress) -> dict`` and ``test_key() -> dict``; ``describe()`` and
    ``key_stamp()`` are used when it has them. A file's path is remembered only while the app
    runs and until STOP ALL, so a file still waiting after a restart or STOP ALL is queued again
    by the person."""

    def __init__(self, ledger: Ledger, settings, audit, providers: Mapping[str, object]):
        self._ledger = ledger
        self._settings = settings if callable(settings) else (lambda: settings)
        self._audit = audit
        self._providers = dict(providers)
        self._lock = threading.RLock()
        self._jobs: dict[tuple[str, str], UploadFile] = {}
        self._blocked: dict[str, str] = {}
        self._tests: dict[str, tuple[int, dict]] = {}
        self._current: dict | None = None
        self._thread: threading.Thread | None = None
        self._stopping = False
        # Each STOP ALL counts up. Work asked for before a stop registers no job and wakes
        # nothing after it.
        self._stops = 0
        self._stop_lock = threading.Lock()
        self._applied_stops = 0
        self._closed = False
        self._failures = 0

    def preview(self, files, services) -> dict:
        """Which of the files could go to which of the services, and where each already stands.
        Reads the files and the ledger; contacts nobody."""
        chosen = self._chosen(services)
        rows = []
        for file in map(upload_file, files):
            digest = self._known_digest(file)
            per_service = {}
            for name in chosen:
                answer = self._eligible(name, file)
                _, state = self._ledger.match(file.key, name, digest)
                per_service[name] = {
                    "eligible": answer["eligible"], "reason": answer["reason"],
                    "state": state,
                }
            rows.append({"key": file.key, "name": file.name, "kind": file.kind, "services": per_service})
        return {"files": rows, "services": {name: self._describe(name) for name in chosen}}

    def _known_digest(self, file: UploadFile) -> str:
        return _digest(file.path) if self._ledger.get(file.key) and file.path.is_file() else ""

    def enqueue(self, files, services, *, user, confirmed, asked_at: int | None = None,
                again: bool = False) -> dict:
        """Queue the files for the services. Without ``confirmed=True`` nothing is queued and the
        answer says what would leave this computer, for the person to confirm."""
        if asked_at is None:
            asked_at = self.admit()
        files = [upload_file(item) for item in files]
        chosen = self._chosen(services)
        if confirmed is not True:
            labels = {name: self._describe(name)["label"] for name in chosen}
            targets = ", ".join(labels.values()) or "no service"
            reasons = [f"{len(files)} files would be sent to {targets}"]
            uncertain = []
            for file in files:
                digest = self._known_digest(file)
                if not digest:
                    continue
                for name in chosen:
                    _, state = self._ledger.match(file.key, name, digest)
                    if state == UNCONFIRMED:
                        uncertain.append(name)
            if uncertain:
                where = listed(labels[name] for name in dict.fromkeys(uncertain))
                reasons.append(f"{len(uncertain)} of them may already be at {where}, which "
                               "answered without confirming. Sending again can make a second copy.")
            return {
                "error": "confirm_required", "level": "shares-data", "queued": 0,
                "reasons": reasons, "again": len(uncertain), "notes": list(SHARING_NOTES),
            }
        answer = self._queue(files, chosen, asked_at, again=again)
        known = [name for name in chosen if name in self._providers]
        self._note("uploads_queue", user=user, files=len(files), services=known, queued=answer["queued"])
        if answer["queued"]:
            self._wake(asked_at)
        return answer

    def offer(self, files, *, imported: bool = False, asked_at: int | None = None) -> dict:
        """Tell the queue that files were finished. They are queued for every service with a key
        only when ``uploads.auto_upload`` is on, and never when they came from an import.

        *asked_at* is what :meth:`admit` gave when the work that finished the files was asked
        for. When STOP ALL came since, nothing is queued. Without it, the offer is admitted now.

        A drive ends inside this call, and an offer can be held up by the settings, by this
        queue or by its files. So another thread makes the offer and the caller waits for it
        once. The answer then says that the files come later, and is filled in when they did.
        A stop that keeps the files here has nothing to wait for."""
        if asked_at is None:
            asked_at = self.admit()
        if asked_at < 0:
            return {"queued": 0, "skipped": [], "said": KEPT_HERE}
        offer = Future()

        def make():
            try:
                offer.set_result(self._offer(files, imported, asked_at))
            except BaseException as failure:  # noqa: BLE001 - raised again for who waits
                offer.set_exception(failure)

        # The audit entry names the request that asked.
        threading.Thread(target=copy_context().run, args=(make,), name="upload-offer",
                         daemon=True).start()
        if wait([offer], PATIENCE).done:
            return offer.result()
        answer = {"queued": 0, "skipped": [], "said": self._held(asked_at) or LATER}
        offer.add_done_callback(lambda made: answer.update(_afterwards(made)))
        return answer

    def _offer(self, files, imported: bool, asked_at: int) -> dict:
        on = automatic(self._settings())
        if imported or not on:
            return {"queued": 0, "skipped": [], "mode": "auto" if on else "manual"}
        files = [upload_file(item) for item in files]
        ready = [name for name in self._providers if self._describe(name)["configured"]]
        # Making the files took time, and the switch may have gone off since.
        if not automatic(self._settings()):
            return {"queued": 0, "skipped": [], "mode": "manual"}
        answer = self._queue(files, ready, asked_at, automatic=True)
        self._note("uploads_auto_queue", files=len(files), services=ready, queued=answer["queued"])
        if answer["queued"]:
            self._wake(asked_at)
        said = (self._held(asked_at) if answer.get("stopped")
                else self._said(files, ready, answer))
        return {**answer, "mode": "auto", "said": said}

    def _held(self, asked_at: int) -> str:
        """Why nothing asked for at *asked_at* is queued, or "" while it still may be."""
        return STOPPED_FIRST if asked_at != self._stops else ""

    def _said(self, files: list[UploadFile], ready: list[str], answer: dict) -> str:
        """What an automatic offer did, in words for the person who ended the drive."""
        if not ready:
            return f"{NO_KEY}. Nothing was queued."
        refused = {(row["file"], row["service"]) for row in answer["skipped"]}
        went = [(file.name, name) for file in files for name in ready
                if (file.name, name) not in refused]
        labels = {name: self._describe(name)["label"] for name in ready}
        if not went:
            return f"No new file for {listed(labels.values())}. Nothing was queued."
        count = len({file for file, _ in went})
        services = listed(label for name, label in labels.items()
                          if any(name == taker for _, taker in went))
        return f"Queued {count} file{'' if count == 1 else 's'} for {services}."

    def ready(self) -> list[str]:
        """The labels of the services that an ended drive would go to now. Contacts nobody and
        takes no lock of this queue."""
        described = map(self._describe, self._providers)
        return [about["label"] for about in described if about["configured"]]

    def retry(self, file_key=None, *, asked_at: int | None = None) -> dict:
        """Retry refusals and temporary failures only for the bytes originally queued."""
        if asked_at is None:
            asked_at = self.admit()
        with self._lock:
            jobs = []
            if self._apply_stops() == asked_at:
                jobs = [(job, file) for job, file in self._jobs.items()
                        if file_key is None or file_key in (job[0], file.key)]
        reopened = 0
        for (key, service), file in jobs:
            entry = self._ledger.get(key).get(service, {})
            if entry.get("state") not in (REJECTED, RETRY) or not file.path.is_file():
                continue
            if entry.get("sha256") != _digest(file.path):
                continue
            with self._lock:
                if self._stops != asked_at or self._jobs.get((key, service)) is not file:
                    continue
                # The same bytes may already have another answer, even another refusal.
                current = self._ledger.get(key).get(service)
                if current != entry:
                    continue
                if self._mark(key, service, PENDING, "Waiting to send again"):
                    reopened += current["state"] == REJECTED
        self._note("uploads_retry", files=reopened)
        self._wake(asked_at)
        return {"reopened": reopened, "waiting": len(self._waiting_files(self._ledger.entries()))}

    def outcomes(self, sha256: str) -> dict[str, dict]:
        """What each service answered for the file with exactly these bytes: per service its
        ``state``, ``detail``, ``ref`` and ``time``. Empty when that file was never queued."""
        return self._ledger.outcomes(sha256)

    def test(self, service=None, *, asked_at: int | None = None) -> dict:
        """Ask one service, or each of them, whether it accepts the saved key. A service that
        refused a key takes files again once its test passes."""
        if asked_at is None:
            asked_at = self.admit()
        results = {}
        for name in ([service] if service is not None else list(self._providers)):
            provider = self._providers.get(name)
            if provider is None:
                results[name] = {"ok": False, "state": REJECTED, "detail": "Unknown upload service"}
                continue
            result = _check_key(provider) if self._stops == asked_at else None
            with self._lock:
                if result is None or self._stops != asked_at:
                    result = {"ok": False, "stopped": True, "state": "stopped",
                              "detail": "STOP ALL interrupted the key check. Check the key again"}
                elif result["ok"]:
                    self._blocked = {held: stamp for held, stamp in self._blocked.items() if held != name}
                # A check interrupted by STOP ALL can return after a fresh check.
                previous = self._tests.get(name)
                if previous is None or previous[0] <= asked_at:
                    self._tests[name] = (asked_at, result)
            results[name] = result
        passed = sum(1 for result in results.values() if result["ok"])
        known = sorted(name for name in results if name in self._providers)
        self._note("uploads_key_test", services=known, passed=passed)
        if passed:
            self._wake(asked_at)
        return results

    def state(self) -> dict:
        entries = self._ledger.entries()
        with self._lock:
            current = dict(self._current) if self._current else None
            running = self._thread is not None
            blocked = set(self._blocked)
            tests = {name: dict(result) for name, (_, result) in self._tests.items()}
            failures = self._failures
        services = {}
        for name in self._providers:
            if name in blocked:
                check = tests.setdefault(name, {"ok": False, "state": AUTH, "detail": ""})
                check["detail"] = ". ".join(filter(None, ("Uploads are blocked", check["detail"])))
            counts = dict.fromkeys(_COUNTED.values(), 0)
            last = None
            for file_key, per_service in entries.items():
                entry = per_service.get(name)
                if entry is None:
                    continue
                counts[_COUNTED[entry["state"]]] += 1
                if last is None or entry["time"] >= last["time"]:
                    last = {"file": file_key, **entry}
            services[name] = {
                **self._describe(name), **counts,
                "blocked": name in blocked, "last": last, "test": tests.get(name),
            }
        waiting = self._waiting_files(entries)
        return {
            "available": True, "mode": "auto" if automatic(self._settings()) else "manual", "running": running,
            "current": current, "waiting": len(waiting), "waiting_files": waiting,
            "failures": failures, "services": services,
        }

    def wait_idle(self, timeout: float | None = None) -> bool:
        with self._lock:
            thread = self._thread
        if thread is None or thread is threading.current_thread():
            return True
        thread.join(timeout)
        return not thread.is_alive()

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        return self._thread is not None

    def cancel_all(self) -> None:
        """Let an in-flight request finish. Keep confirmed offsets in the ledger, but detach
        the files. Sending the rest requires selecting and confirming the files again."""
        finish = self.request_stop()
        finish()

    def request_stop(self) -> Callable[[], int]:
        """Publish STOP ALL immediately, without waiting for a ledger write or a worker."""
        with self._stop_lock:
            self._stops += 1
        return self._apply_stops

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._stopping = True
        self.wait_idle(5.0)

    def admit(self) -> int:
        """Snapshot the count without waiting behind a stop. Registration checks it under lock."""
        return self._stops

    def _apply_stops(self) -> int:
        """Detach old jobs once, even if a new request beats the cleanup thread to the lock."""
        with self._lock:
            stops = self._stops
            if self._applied_stops != stops:
                self._stopping = True
                self._jobs.clear()
                self._applied_stops = stops
            return stops

    def _chosen(self, services) -> list[str]:
        names = [services] if isinstance(services, str) else list(services or self._providers)
        return [name for name in dict.fromkeys(names) if isinstance(name, str)]

    def _describe(self, name: str) -> dict:
        describe = getattr(self._providers.get(name), "describe", None)
        about = describe() if describe is not None else {}
        return {
            "label": str(about.get("label") or name),
            "configured": about.get("configured", name in self._providers) is True,
            "key": str(about.get("key") or ""),
        }

    def _eligible(self, name: str, file: UploadFile) -> dict:
        provider = self._providers.get(name)
        if provider is None:
            return {"eligible": False, "reason": "Unknown upload service"}
        answer = provider.eligible(file)
        return {"eligible": answer.get("eligible") is True, "reason": str(answer.get("reason") or "")}

    def _queue_one(self, file: UploadFile, name: str, digest: str, asked_at: int,
                   automatic: bool, again: bool = False) -> str:
        """Register a job only after saving its identity, or return the reason it was skipped. A
        file asked for before the last STOP ALL is not registered."""
        if not digest:
            return "The file could not be read"
        with self._lock:
            if self._apply_stops() != asked_at:
                return STOPPED_WHILE_QUEUED
            key, state = self._ledger.match(file.key, name, digest)
            if state == UNCONFIRMED and again is not True:
                label = self._describe(name)["label"]
                return (f"{label} answered without confirming before. Check your uploads there, "
                        "then confirm sending it again")
            if state == "conflict":
                return "This ledger key belongs to another file"
            if state == REJECTED:
                # Chosen again and confirmed by a person, these same bytes are held again so a
                # retry can send them, as after STOP ALL let go of them. Nothing is sent yet.
                if not automatic:
                    self._jobs[(key, name)] = file
                return "Refused before. Use retry to send it again"
            if state in (DONE, DUPLICATE, NOTHING):
                return "Already settled"
            if automatic and state != "new":
                return "An earlier entry exists. Queue this file manually"
            if state not in (PENDING, AUTH) and not self._mark(
                key, name, PENDING, "Waiting to send", sha256=digest
            ):
                return "The upload record could not be saved"
            self._jobs[(key, name)] = file
            return ""

    def _queue(self, files: list[UploadFile], services: list[str], asked_at: int | None = None,
               *, automatic=False, again: bool = False) -> dict:
        """Queue each file for each service, as asked for at stop count *asked_at* (now when not
        given). When STOP ALL came meanwhile, the jobs it let go of and the ones not yet
        registered stay unqueued: ``queued`` is 0 and ``stopped`` is said."""
        if asked_at is None:
            asked_at = self.admit()
        queued, skipped = 0, []
        for file in files:
            digest = None
            for name in services:
                answer = self._eligible(name, file)
                reason = answer["reason"]
                if answer["eligible"]:
                    digest = _digest(file.path) if digest is None else digest
                    reason = self._queue_one(file, name, digest, asked_at, automatic, again)
                    if not reason:
                        queued += 1
                        continue
                skipped.append({"file": file.name, "service": name, "reason": reason})
        if self._stops != asked_at:
            return {"queued": 0, "skipped": skipped, "stopped": True}
        return {"queued": queued, "skipped": skipped}

    def _mark(self, file_key: str, service: str, state: str, detail: str, ref: str = "",
              sent: int | None = None, sha256: str | None = None, *, tried: bool = True) -> bool:
        # One more try before giving up: a virus scanner can hold the ledger for a moment.
        for _ in range(2):
            try:
                self._ledger.set(file_key, service, state, detail, ref, sent=sent, sha256=sha256,
                                 tried=tried)
                return True
            except OSError:
                continue
        log.warning("Upload ledger not saved, failures %d", self._failed())
        return False

    def _failed(self) -> int:
        with self._lock:
            self._failures += 1
            return self._failures

    def _note(self, action: str, **details) -> None:
        if self._audit is None:
            return
        try:
            self._audit(action, **details)
        except Exception:
            log.warning("Upload audit entry not written, failures %d", self._failed())

    def _waiting_files(self, entries: dict[str, dict[str, dict]]) -> list[dict]:
        """Every file the ledger still holds unsent at some service. ``ready`` is false for one
        queued before the app last started: its place on disk is not known until it is queued again."""
        with self._lock:
            self._apply_stops()
            jobs = dict(self._jobs)
        rows = []
        for file_key, per_service in entries.items():
            services = {name: entry["state"] for name, entry in per_service.items() if entry["state"] in WAITING}
            if not services:
                continue
            located = [jobs.get((file_key, name)) for name in services]
            named = next((file.name for file in located if file is not None), file_key)
            rows.append({"key": file_key, "name": named, "ready": None not in located, "services": services})
        return rows

    def _wake(self, asked_at: int) -> None:
        """Start sending, for work asked for at stop count *asked_at*. A wake asked for before
        the last STOP ALL leaves the queue as STOP ALL left it."""
        with self._lock:
            if self._closed or self._apply_stops() != asked_at:
                return
            self._stopping = False
            if self._thread is None:
                self._thread = threading.Thread(target=self._drain, name="upload-queue", daemon=True)
                self._thread.start()

    def _next(self, held: set[str], gone: set[tuple[str, str]]) -> tuple[UploadFile, str] | None:
        for service, stamp in list(self._blocked.items()):
            current = getattr(self._providers.get(service), "key_stamp", None)
            if current is not None and current() != stamp:
                self._blocked = {name: kept for name, kept in self._blocked.items() if name != service}
        for job, file in self._jobs.items():
            service = job[1]
            if service in held or service in self._blocked or job in gone or service not in self._providers:
                continue
            if self._ledger.get(job[0]).get(service, {}).get("state") in (PENDING, AUTH):
                return replace(file, key=job[0]), service
        return None

    def _drain(self) -> None:
        # A service that asked for a later try, or refused the key, is left alone for the rest of
        # this pass so the other services can go on.
        held: set[str] = set()
        gone: set[tuple[str, str]] = set()
        selected_at = self.admit()
        while True:
            with self._lock:
                stops = self._apply_stops()
                if selected_at != stops:
                    # A fresh confirmation can reuse the same ledger key after STOP ALL.
                    held.clear()
                    gone.clear()
                    selected_at = stops
                job = None if self._stopping else self._next(held, gone)
                if job is None:
                    self._current = None
                    self._thread = None
                    return
                file, service = job
                self._current = {"file": file.name, "service": service, "done": 0, "total": 0}
            result = self._send(file, service, selected_at)
            if result is None:
                gone.add((file.key, service))
                continue
            with self._lock:
                # The same bytes may have been confirmed again while the last reply arrived.
                if (result.get("stopped") and self._apply_stops() != selected_at
                        and (file.key, service) in self._jobs):
                    result.update(state=PENDING, detail="Waiting to continue")
                saved = self._mark(file.key, service, result["state"], result["detail"], result["ref"],
                                   result.get("sent"), tried=result.get("tried", True))
                if result["state"] in (DONE, DUPLICATE, NOTHING, UNCONFIRMED):
                    self._jobs.pop((file.key, service), None)
            if not saved or result["state"] == RETRY:
                held.add(service)
            elif result["state"] == AUTH:
                stamp = getattr(self._providers[service], "key_stamp", None)
                with self._lock:
                    self._blocked[service] = stamp() if stamp is not None else ""

    def _send(self, file: UploadFile, service: str, selected_at: int) -> dict | None:
        """Send only if the queued bytes are still available at this path."""
        if not file.path.is_file():
            return None
        entry = self._ledger.get(file.key).get(service, {})
        if _digest(file.path) != entry.get("sha256"):
            return None
        confirmed = entry.get("sent", 0)
        job = None

        def posted(outcome):
            nonlocal job
            # Even a stop during the POST cannot take the file back from the service.
            with self._lock:
                saved = self._mark(file.key, service, **outcome)
            job = {**outcome, "tried": not saved}

        def check_stop():
            if self._closed or self._stops != selected_at:
                raise wardrive_upload.UploadStopped

        def progress(done, total):
            nonlocal confirmed
            confirmed = done
            self._progress(done, total)
            if done < total:
                check_stop()

        ready = replace(file, sent=confirmed, check_stop=check_stop, posted=posted)
        provider = self._providers[service]
        with self._lock:
            if self._stopping or self._stops != selected_at:
                return None
        try:
            answer = provider.send(ready, progress=progress)
        except wardrive_upload.UploadStopped:
            if job is not None:
                return job
            return {"state": RETRY, "stopped": True, "detail": "Upload stopped. Queue the file again to continue.",
                    "ref": "", "sent": confirmed}
        except FileNotFoundError:
            return job
        except Exception:
            log.warning("Upload stopped unexpectedly, failures %d", self._failed())
            return job or {"state": RETRY, "detail": "The upload stopped unexpectedly", "ref": ""}
        state = answer.get("state") if isinstance(answer, Mapping) else None
        if job is not None and state not in (DONE, REJECTED):
            return job
        if state not in STATES or state == PENDING:
            return {"state": RETRY, "detail": "The service gave no clear answer", "ref": ""}
        result = {"state": state, "detail": str(answer.get("detail") or ""), "ref": str(answer.get("ref") or "")}
        if job is not None:
            result["tried"] = job["tried"]
        if isinstance(answer.get("sent"), int):
            result["sent"] = answer["sent"]
        elif confirmed > ready.sent and state in (DONE, DUPLICATE, RETRY):
            result["sent"] = confirmed
        return result

    def _progress(self, done: int, total: int) -> None:
        with self._lock:
            if self._current is not None:
                self._current = {**self._current, "done": done, "total": total}


def build(ctx) -> UploadQueue:
    keys.settle()
    providers: dict[str, object] = {name: ServiceProvider(name) for name in ("wigle", "wdgwars")}
    providers["wardrift"] = WardriftProvider(ctx.load_settings)
    return UploadQueue(Ledger(install.uploads_dir() / "ledger.json"), ctx.load_settings, ctx.audit, providers)
