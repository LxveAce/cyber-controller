"""Cancellable decoder jobs, one per receiver."""

import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from uuid import uuid4

from src.core import install, tool_process
from src.core.field.codec import Page, identifier
from src.core.field.sdr import DecoderJob

from . import calibration, discovery, programs, runner
from .decoders import DECODERS
from .owner import Busy, Claim, ReceiverOwner, refuse_overtaken
from .store import JobStore


def _start_thread(body):
    threading.Thread(target=body, name="sdr-decoder", daemon=True).start()


class SdrService:
    def __init__(self, owner: ReceiverOwner, ctx):
        self._owner = owner
        self._dispatch = ctx.work_dispatch
        self._store = JobStore(install.sdr_dir() / "jobs")
        self._jobs = {job.id: job for job in self._store.load()}
        self._claims: dict[str, Claim] = {}
        self._lock = threading.Lock()
        self._closed = False

    def start(self, decoder: str, receiver_id: str, options: dict, *, stopped=None) -> DecoderJob:
        spec = DECODERS.get(identifier(decoder))
        if spec is None:
            raise ValueError("Unknown decoder.")
        options = spec.validate(options)
        identifier(receiver_id)
        with self._lock:
            if self._closed:
                raise RuntimeError("Decoder service is closed.")
        # Looking for receivers runs their tools. The claim asks again, for a later press.
        refuse_overtaken(stopped, "sensor decoder")
        receiver = next((r for r in discovery.list_receivers() if r.id == receiver_id), None)
        if receiver is None:
            raise ValueError("Receiver not found.")
        if receiver.kind == "rtlsdr":
            receiver = replace(receiver, ppm_applied=calibration.applied_ppm(receiver.id))
        argv = spec.build_argv(options, receiver)
        program = programs.find(decoder)
        if program is None:
            raise RuntimeError("Decoder program not found.")
        argv[0] = program.path
        job = DecoderJob(
            id=uuid4().hex, decoder=decoder, receiver_id=receiver.id, options=options,
            state="starting", started_at=time.time(), ended_at=None, end_words="",
            records=0, dropped=0, program=f"{program.name} {program.version}",
        )
        with self._lock:
            if self._closed:
                raise RuntimeError("Decoder service is closed.")
            claim = self._owner.claim(receiver.id, job.id, stopped=stopped, what="sensor decoder")
            try:
                self._store.create(job)
            except BaseException:
                self._owner.release(claim)
                raise
            self._jobs[job.id] = job
            self._claims[job.id] = claim
        try:
            self._dispatch(_start_thread, lambda: self._run(claim, argv), "SDR decoder")
        except BaseException:
            self._finish(claim, "failed", "Could not start the decoder.")
            raise
        return self.job(job.id)

    def _run(self, claim: Claim, argv: list[str]) -> None:
        job_id = claim.job_id
        with self._lock:
            job = self._jobs[job_id]
            if not claim.cancel.is_set():
                job = replace(job, state="running")
                self._jobs[job_id] = job
        spec = DECODERS[job.decoder]
        seq = 0

        def on_line(line):
            nonlocal seq
            self._store.output(job_id, line)
            record = spec.parse_line(line)
            if record is None:
                return
            seq += 1
            hz = record.frequency_hz or job.options["frequency_hz"]
            self._store.append(replace(record, seq=seq, job_id=job_id, frequency_hz=hz))
            with self._lock:
                self._jobs[job_id] = replace(self._jobs[job_id], records=seq)

        try:
            self._store.save(job)
            end = runner.run_program(argv, on_line=on_line, should_cancel=claim.cancel.is_set)
        except Exception:
            self._finish(claim, "failed", "Could not run the decoder or save its output.")
            return
        ended = end.seen_gone and (end.ok or end.code is tool_process.CANCELLED)
        self._finish(claim, "ended" if ended else "failed", end.words, end.dropped,
                     seen_gone=end.seen_gone)

    def _finish(self, claim, state, words, dropped=0, *, seen_gone=True):
        with self._lock:
            job = replace(self._jobs[claim.job_id], state=state, ended_at=time.time(),
                          end_words=words[:160], dropped=dropped)
            try:
                self._store.save(job)
            except OSError:
                job = replace(job, state="failed", end_words="Could not save decoder status.")
            finally:
                self._jobs[job.id] = job
                self._claims.pop(job.id)
                # A process whose exit was not observed may still hold the stick.
                if seen_gone:
                    self._owner.release(claim)

    def job(self, job_id: str) -> DecoderJob:
        with self._lock:
            return self._jobs[job_id]

    def jobs(self) -> list[DecoderJob]:
        with self._lock:
            return sorted(self._jobs.values(), key=lambda job: job.started_at, reverse=True)

    def delete(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs[job_id]
            if (job.state not in ("ended", "failed")
                    or self._owner.owner_of(job.receiver_id) == job.id):
                raise Busy("Stop the decoder and wait for it to finish first.")
            self._store.delete(job.id)
            self._jobs.pop(job.id)

    def records(self, job_id: str, cursor: int = 0, limit: int = 500) -> Page:
        return self._store.records(self.job(job_id), cursor, limit)

    def export(self, job_id: str, fmt: str) -> Iterator[bytes]:
        return self._store.export(self.job(job_id), fmt)

    def _stop(self, job_id):
        job = self._jobs[job_id]
        if claim := self._claims.get(job_id):
            claim.cancel.set()
            job = replace(job, state="stopping")
            self._jobs[job_id] = job
        return job

    def stop(self, job_id: str) -> DecoderJob:
        with self._lock:
            return self._stop(job_id)

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        return bool(self._claims)

    def cancel_overtaken(self) -> None:
        """Stop the jobs a STOP ALL came after. One asked for since the last press is left."""
        self._cancel(every=False)

    def cancel_all(self) -> None:
        self._cancel(every=True)

    def _cancel(self, *, every: bool) -> None:
        with self._lock:
            for job_id, claim in self._claims.items():
                if every or claim.overtaken():
                    self._stop(job_id)

    def close(self) -> None:
        with self._lock:
            self._closed = True
        self.cancel_all()


def build(ctx) -> SdrService | None:
    owner = ctx.service("receiver_owner")
    return SdrService(owner, ctx) if owner is not None else None
