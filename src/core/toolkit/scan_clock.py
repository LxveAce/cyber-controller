"""Offline reconstruction of a scan from recorded milestones."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Callable

from src.core.recon.targets import TargetSet
from src.core.toolkit.scan_facts import HostFact, ScanFacts


_KINDS = frozenset({"started", "host_started", "host_result", "progress", "cancel_requested", "finished"})


@dataclass(frozen=True)
class ScanMilestone:
    kind: str
    at_s: float
    host: str = ""
    result: HostFact | None = None
    percent: float | None = None

    def __post_init__(self):
        if self.kind not in _KINDS or type(self.at_s) not in (int, float) or not math.isfinite(self.at_s):
            raise ValueError("Invalid scan milestone.")
        if self.kind in {"host_started", "host_result"}:
            if type(self.host) is not str or not self.host:
                raise ValueError("A host milestone needs a host.")
        elif self.host:
            raise ValueError("Only host milestones can name a host.")
        if self.kind == "host_result":
            if not isinstance(self.result, HostFact) or self.result.key != self.host or self.result.outcome == "unobserved":
                raise ValueError("A result milestone needs a matching attempted host.")
        elif self.result is not None:
            raise ValueError("Only a host result can contain facts.")
        if self.kind == "progress":
            if type(self.percent) not in (int, float) or not math.isfinite(self.percent) or not 0 <= self.percent <= 100:
                raise ValueError("Invalid progress.")
        elif self.percent is not None:
            raise ValueError("Only progress milestones can contain a percentage.")


@dataclass(frozen=True)
class ScanTimeline:
    facts: ScanFacts
    progress_percent: float | None
    clock_resets: int
    cancelled_work: tuple[str, ...]
    unfinished_work: tuple[str, ...]


class ScanClock:
    def __init__(self, requested: TargetSet, *, clock: Callable[[], float] = time.monotonic,
                 scan_id: str = "simulated", classification: str = "routine"):
        if not isinstance(requested, TargetSet) or not callable(clock):
            raise ValueError("A target set and clock are required.")
        self.requested = requested
        self.clock = clock
        self.scan_id = scan_id
        self.classification = classification
        self._milestones: list[ScanMilestone] = []

    @property
    def milestones(self) -> tuple[ScanMilestone, ...]:
        return tuple(self._milestones)

    def record(self, kind: str, *, host: str = "", result: HostFact | None = None,
               percent: float | None = None) -> ScanMilestone:
        milestone = ScanMilestone(kind, self.clock(), host, result, percent)
        self._milestones.append(milestone)
        return milestone

    def snapshot(self) -> ScanTimeline:
        return self.replay(self.requested, self.milestones, scan_id=self.scan_id,
                           classification=self.classification, as_at_s=self.clock())

    @staticmethod
    def replay(requested: TargetSet, milestones: tuple[ScanMilestone, ...], *,
               scan_id: str = "simulated", classification: str = "routine",
               as_at_s: float | None = None) -> ScanTimeline:
        if not isinstance(requested, TargetSet) or type(milestones) is not tuple or any(
                not isinstance(item, ScanMilestone) for item in milestones):
            raise ValueError("Invalid scan history.")
        if not milestones or milestones[0].kind != "started" or any(
                item.kind == "started" for item in milestones[1:]):
            raise ValueError("A scan needs one initial start milestone.")
        if as_at_s is not None and (type(as_at_s) not in (int, float) or not math.isfinite(as_at_s)):
            raise ValueError("Invalid snapshot time.")

        results: dict[str, HostFact] = {}
        attempted: set[str] = set()
        begun: dict[str, float] = {}
        progress = None
        cancelled = False
        finished = False
        elapsed = 0.0
        resets = 0
        previous = milestones[0].at_s
        scope = set(requested.specs)

        for item in milestones:
            if finished:
                raise ValueError("Milestone after scan finish.")
            delta = item.at_s - previous
            if delta < 0:
                resets += 1
            else:
                elapsed += delta
            previous = item.at_s
            if item.host and item.host not in scope:
                raise ValueError("Host outside requested scope.")
            if item.kind == "host_started":
                if cancelled:
                    raise ValueError("Host attempt after cancellation.")
                if item.host in attempted:
                    raise ValueError("Host attempted more than once.")
                attempted.add(item.host)
                begun[item.host] = elapsed
            elif item.kind == "host_result":
                if item.host not in attempted or item.host in results:
                    raise ValueError("Host result without a pending attempt.")
                result = item.result
                assert result is not None
                result = HostFact(result.key, result.outcome, result.origin, result.ports,
                                  elapsed - begun[item.host], result.uncertainty)
                results[item.host] = result
            elif item.kind == "progress":
                progress = item.percent
            elif item.kind == "cancel_requested":
                cancelled = True
            elif item.kind == "finished":
                finished = True

        if as_at_s is not None and not finished:
            delta = as_at_s - previous
            if delta < 0:
                resets += 1
            else:
                elapsed += delta

        pending = tuple(key for key in requested.specs if key in attempted and key not in results)
        cancelled_work = pending if cancelled else ()
        hosts = tuple(results.get(key) or HostFact(
            key, "cancelled" if key in cancelled_work else "unobserved", "unknown",
            elapsed_s=elapsed - begun[key] if key in pending else None,
            uncertainty=("Attempt cancelled" if key in cancelled_work else
                         "Attempt unfinished" if key in pending else "No result",))
            for key in requested.specs)
        state = "cancelled" if cancelled else "complete" if finished and not pending and all(
            host.outcome == "observed" for host in hosts) else "incomplete"
        facts = ScanFacts(requested, scan_id, state, hosts, elapsed, classification)
        return ScanTimeline(facts, progress, resets, cancelled_work, pending)
