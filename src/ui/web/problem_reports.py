"""Report operations shared by the two local user interfaces."""

from __future__ import annotations

import secrets
from hashlib import sha256
from threading import Lock

from src.core import diagnostics

SEND_TO = "https://github.com/LxveAce/cyber-controller/issues/new"


class Reports:
    def __init__(self, gather, held):
        self._gather = gather
        self._held = held
        self._lock = Lock()
        self._ring = None
        self._generation = None

    def build(self, note: str, logs: str) -> diagnostics.Report:
        facts, known, not_listed, passed_over = self._gather()
        return diagnostics.build_report(note, facts=facts, logs=logs, known=known,
                                        not_listed=not_listed, passed_over=passed_over)

    def make(self, note, logs, owner=None):
        report = self.build(note, logs)
        return self._held.put(report, owner), report

    def get(self, report_id):
        return self._held.get(report_id)

    def check(self, owner, digest: str) -> diagnostics.Report | None:
        report = self._held.find(owner, digest)
        if report is not None:
            body = report.text.encode("utf-8")
            if len(body) != report.size or sha256(body).hexdigest() != digest:
                raise ValueError("The report changed. Preview it again.")
        return report

    def generation(self):
        with self._lock:
            ring = diagnostics.get_ring_handler()
            if ring is None:
                raise LookupError("Serial history is unavailable.")
            if ring is not self._ring:
                self._ring = ring
                self._generation = secrets.token_hex(16)
            return self._generation

    def exclude(self, scope, generation=None):
        if scope != "all_ports":
            raise ValueError("Choose all serial ports.")
        ring = diagnostics.get_ring_handler()
        if ring is None:
            raise LookupError("Serial history is unavailable.")
        with ring.lock:
            if (ring is not diagnostics.get_ring_handler()
                    or generation is not None and generation != self.generation()):
                raise LookupError("Serial history changed. Review again.")
            ring.exclude_terminal_history()
