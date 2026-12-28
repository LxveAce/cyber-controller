"""Read receiver ownership and the most recent take without starting any services."""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import count
from threading import Lock
from typing import Annotated

from src.core.redaction import Known, redact

from ..kit.commands import Named, Need, Panel, Refused, Reply, Shown
from ..kit.failure_text import where
from .wire_listen_live import _key, _observation, audio_state, decoder_release

panel = Panel("listen", "receiver-watch", "Receiver and recording", above="wire-listen-live")
LOCAL = (Need("localOnly", "Use local-only mode."), Need("madeHere", "Use this computer."))
LIMIT = 500
UNAVAILABLE = "Receiver status unavailable. Refresh to check."
Hz = Annotated[int, Named("freq_hz"), Shown(label="Frequency", unit="Hz")]
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class File:
    record: str
    kind: str
    state: str
    hz: int
    name: str | None
    says: str


@dataclass(frozen=True)
class Target:
    receiver: str
    run_id: str
    decoder: bool
    release: str
    phase: str
    record: str | None
    freq_hz: Hz
    mode: str
    progress: str
    warning: str
    squelch: int | None
    audio_ready: bool
    dropped: int
    file: Annotated[File | None, Shown(view="listen-state")]
    kind: str | None
    gain: str
    accepted_frames: int | None


@dataclass(frozen=True)
class RunRow:
    id: str
    receiver: str
    run_id: str
    mode: str
    freq_hz: Hz
    progress: str
    release: str
    requested_gain: str
    gain: str
    squelch: int | None
    phase: str
    record: str
    dropped: int
    file: str
    warning: str
    records: int | None


@dataclass(frozen=True)
class ObservationRow:
    id: str
    run_id: str
    seq: int
    model: str
    readings: str
    time_utc: Annotated[float, Named("time_utc"), Shown(label="UTC", unit="s")]
    frequency_hz: Annotated[int, Named("frequency_hz"), Shown(label="Frequency", unit="Hz")]
    rssi_db: Annotated[float | None, Named("rssi_db"), Shown(label="RSSI", unit="dB")]
    snr_db: Annotated[float | None, Named("snr_db"), Shown(label="SNR", unit="dB")]


@dataclass(frozen=True)
class Changes:
    sequence: int
    targets: list[Target]
    complete: bool


@dataclass(frozen=True)
class Watch:
    says: Annotated[str, Shown(label="")]
    runs: Annotated[list[RunRow], Shown(empty="")]
    observations: Annotated[list[ObservationRow], Shown(empty="")]
    changes: Annotated[Changes, Shown(view="listen-state", label="")]
    withheld: int
    observations_withheld: int
    ended_dropped: int
    as_of: Annotated[float, Shown(hidden=True)]
    updated: Annotated[str, Shown(label="Updated (UTC)")]


class Readings:
    def __init__(self):
        self.sequence = count(1)
        self.pages = {}
        self.faults = {}
        self.last_report = 0
        self.lock = Lock()

    def report(self, sequence, faults, *, listed):
        # A slower poll must not reopen a fault or clear one seen by a newer poll.
        with self.lock:
            if sequence <= self.last_report:
                return
            self.last_report = sequence
            # An unavailable job list cannot tell us that a missing file recovered.
            if not listed:
                for key, location in self.faults.items():
                    if key[0] == "decoder observations":
                        faults.setdefault(key, location)
            previous, self.faults = self.faults, faults
        for (reading, job), location in faults.items():
            if previous.get((reading, job)) != location:
                logger.error("Could not read %s.\n%s", reading, location)

    def observations(self, decoder, jobs, faults):
        rows = []
        missing = False
        with self.lock:
            keep = {}
            for job in jobs:
                if not job.records or len(rows) >= LIMIT:
                    continue
                key = job.id, job.records
                try:
                    window = self.pages.get(key)
                    expected = min(100, job.records)
                    if window is None:
                        page = decoder.records(job.id, max(0, job.records - 100), 100)
                        window = [ObservationRow(f"{job.id}:{row['seq']}", job.id, **_observation(row))
                                  for row in page.rows[:expected]]
                    if len(window) == expected:
                        keep[key] = window
                    else:
                        missing = True
                    rows.extend(window[:LIMIT - len(rows)])
                except (OSError, ValueError, KeyError, RuntimeError) as error:
                    faults["decoder observations", job.id] = where(error)
                    missing = True
            self.pages = keep
        return rows, missing


def _gain(value):
    if value is None:
        return "Unknown"
    return "Automatic" if value == "auto" else f"{value:g} dB"


def _audio(owner, snap):
    state = audio_state(owner, snap)
    return Target(_key(snap.receiver_id), snap.job_id, False, state["release"], snap.phase,
                  snap.record, state["freq_hz"], state["mode"], state["progress"], state["warning"],
                  snap.squelch, snap.audio_ready, state["dropped"] if snap.record else 0,
                  File(**state["file"]) if state["file"] else None, snap.kind, _gain(state["gain"]),
                  snap.accepted_frames)


def _decoder(job, release):
    return Target(_key(job.receiver_id), job.id, True, release, job.state, None,
                  job.options["frequency_hz"], job.decoder, job.state,
                  redact(job.end_words, Known()).text, None, False, job.dropped, None, None, "", None)


def _row(target, source):
    file = target.file.says if target.file else ""
    if target.record and file:
        file = "Previous " + file
    return RunRow(target.run_id, target.receiver, target.run_id, target.mode, target.freq_hz,
                  target.progress, target.release,
                  "" if target.decoder else _gain(source.requested_gain),
                  target.gain,
                  target.squelch, target.phase, target.record or "", target.dropped, file,
                  target.warning, source.records if target.decoder else None)


@panel.query("listen.watch", label="Refresh status", menu=("Tools", "Capture", "Listen"),
             context=("document",), roles=("operator",), needs=LOCAL, load="open")
def watch(call, request: Empty) -> Reply[Watch]:
    field = call.services.field
    cache = vars(field).setdefault("_listen_readings", Readings())
    sequence = next(cache.sequence)
    failed = set()
    faults = {}

    def loaded(name):
        try:
            return field.loaded_service(name)
        except RuntimeError:
            failed.add(name)
            return None

    audio, decoder, owner = loaded("listen"), loaded("sdr"), loaded("receiver_owner")
    candidates = []
    dropped = 0
    if audio:
        try:
            snapshots = audio.snapshots()
            dropped = audio.ended_dropped()
            for snap in snapshots:
                candidates.append((snap.ended_at, _audio(owner, snap), snap))
        except (RuntimeError, OSError, ValueError) as error:
            faults["audio sessions", None] = where(error)
            failed.add("listen")
    if decoder:
        try:
            ended = []
            for job in decoder.jobs():
                if job.decoder != "rtl_433":
                    continue
                if type(job.options.get("frequency_hz")) is not int:
                    failed.add("sdr")
                    continue
                release = decoder_release(owner, job)
                if job.state in ("ended", "failed") and release != "held":
                    ended.append((job.ended_at or job.started_at, job, release))
                else:
                    candidates.append((None, _decoder(job, release), job))
            ended.sort(key=lambda item: (-item[0], item[1].id))
            for at, job, release in ended[:4]:
                candidates.append((at, _decoder(job, release), job))
        except (RuntimeError, OSError, ValueError) as error:
            faults["decoder jobs", None] = where(error)
            failed.add("sdr")
    candidates.sort(key=lambda item: (item[0] is not None, -(item[0] or 0), item[1].run_id))
    shown = candidates[:LIMIT]
    targets = [target for _, target, _ in shown]
    rows = [_row(target, source) for _, target, source in shown]
    jobs = [source for _, target, source in shown if target.decoder]
    observations, missing = cache.observations(decoder, jobs, faults)
    cache.report(sequence, faults, listed="sdr" not in failed)
    if (failed and not candidates and (not audio or "listen" in failed)
            and (not decoder or "sdr" in failed)):
        raise Refused("unavailable", UNAVAILABLE)
    wanted = sum(min(source.records, 100) for _, target, source in candidates if target.decoder)
    withheld = len(candidates) - len(rows)
    busy = any(at is None for at, _, _ in candidates)
    notes = []
    uncertain = failed or any(target.release == "unknown" for target in targets)
    if uncertain:
        notes.append(UNAVAILABLE)
    elif not busy:
        notes.append("No receiver running. Choose one to start or open a saved recording.")
    if withheld:
        notes.append("Some runs are omitted. Check receiver status.")
    if missing:
        notes.append("Some decoder observations are unavailable.")
    if dropped:
        notes.append(f"{dropped} earlier results no longer shown. Refresh audio files or show gap logs.")
    changes = Changes(sequence, targets, not (uncertain or withheld))
    now = datetime.now(UTC)
    return Reply(Watch(" ".join(notes), rows, observations, changes, withheld,
                       wanted - len(observations), dropped, now.timestamp(),
                       now.strftime("%Y-%m-%d %H:%M:%S")),
                 again=1 if busy else 2, expires=5)
