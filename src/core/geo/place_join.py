"""Private retrospective receiver positions for one authorized document revision.

Supply recorded track fixes and observations in recording order, before filtering.
The caller selects compatible clocks and retains the originals by ID. Project
the derived evidence for the audience before displaying or sharing it.
"""

from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace
from typing import NamedTuple

from ..toolkit.fix_quality import Placement, SurveySample, TimedFix, join_samples
from .place_record import Place, Position

_LIMIT = 100_000


@dataclass(frozen=True, slots=True, kw_only=True)
class JoinPolicy:
    """Add the signed offset to observation times, never to the recorded fixes."""

    offset_s: float
    max_age_s: float = 5
    max_gap_s: float = 30
    max_accuracy_m: float | None = None
    version: str = field(default="earlier-v1", init=False)

    def __post_init__(self):
        self._apply((), ())

    def _apply(self, samples: tuple[SurveySample, ...],
               fixes: tuple[TimedFix, ...]) -> tuple[Placement, ...]:
        return join_samples(samples, fixes, offset_s=self.offset_s, max_age_s=self.max_age_s,
                            max_gap_s=self.max_gap_s, max_accuracy_m=self.max_accuracy_m)


@dataclass(frozen=True, slots=True, repr=False)
class DerivedPlacement:
    sample_id: str
    policy: JoinPolicy
    position: Position
    fix_id: str | None = None
    next_fix_id: str | None = None


@dataclass(frozen=True, slots=True)
class JoinResult:
    rows: tuple[DerivedPlacement, ...] = field(repr=False)
    indexed: int
    advances: int
    comparisons: int
    policy_candidates: int


class _Run(NamedTuple):
    receiver: str
    visit: int
    segment: str
    clock_run: str | None
    reset: int


def _break_before(row: Place, stamp: float | None) -> bool:
    return row.time.gapBefore or row.time.breakReason is not None or stamp is None


def _runs(records: Sequence[Place], *,
          track: bool) -> Iterator[tuple[Place, _Run | None, float | None]]:
    """Number receiver visits and clock resets independently on each side."""
    visits: dict[str, int] = defaultdict(int)
    last_receiver = None
    previous = {}
    for row in records:
        receiver = row.source.receiver
        clock = row.time
        if receiver and receiver != last_receiver:
            visits[receiver] += 1
        last_receiver = receiver
        if not receiver or not clock.segment:
            yield row, None, None
            continue

        stamp = row.position.fixUtcMs if track else None
        if stamp is None:
            stamp = clock.observedUtcMs
        stream = (receiver, visits[receiver], clock.segment, clock.clockRun)
        run, last = previous.get(stream, (0, None))
        reversed_time = stamp is not None and last is not None and stamp < last
        if _break_before(row, stamp) or reversed_time:
            run += 1
        previous[stream] = run, stamp
        yield row, _Run(*stream, run), stamp


def _withheld(row: Place) -> bool:
    return row.position.state == "withheld" or bool(row.handling.withheld)


def _timed_fix(row: Place, stamp: float, segment: str) -> TimedFix:
    pos = row.position
    if (pos.role != "receiver" or row.seen["kind"] != "track" or row.links.policy
            or pos.method in ("nearest", "earlier")):
        raise ValueError("Expected an original receiver track")
    point = pos.geometry
    if point is not None and point.type != "Point":
        raise ValueError("Expected a recorded point")
    lon, lat = point.coordinates if point and not _withheld(row) else (None, None)
    return TimedFix(stamp / 1000, segment, lat, lon, row.id,
                    pos.quality or "none", pos.accuracyM, pos.sure is True)


def _position(decision: Placement, earlier: Place | None) -> Position:
    if earlier is None:
        return Position(role="receiver", state=decision.reason, method="earlier")
    if _withheld(earlier):
        return Position(role="receiver", state="withheld")
    fix_time = earlier.position.fixUtcMs
    if fix_time is None:
        fix_time = earlier.time.observedUtcMs
    age = decision.age_s * 1000 if decision.age_s is not None else None
    if decision.reason == "placed":
        return replace(earlier.position, method="earlier", fixUtcMs=fix_time, ageMs=age)
    return Position(role="receiver", state=decision.reason, method="earlier",
                    fixUtcMs=fix_time, ageMs=age)


def join_places(samples: Sequence[Place], fixes: Sequence[Place], *,
                policy: JoinPolicy) -> JoinResult:
    """Pair matching runs by order. Each cursor advances at most once per fix."""
    if len(samples) > _LIMIT or len(fixes) > _LIMIT:
        raise ValueError("Too many records for one placement review")

    index: dict[_Run, list[tuple[Place, TimedFix]]] = defaultdict(list)
    closed: set[_Run] = set()
    indexed = 0
    for record, key, stamp in _runs(fixes, track=True):
        if key is None:
            continue
        if _break_before(record, stamp):
            closed.add(key._replace(reset=key.reset - 1))
        if stamp is not None:
            index[key].append((record, _timed_fix(record, stamp, key.segment)))
            indexed += 1

    rows = []
    cursors: dict[_Run, int] = defaultdict(int)
    comparisons = advances = candidates = 0
    for record, key, stamp in _runs(samples, track=False):
        if (key is None or stamp is None or _withheld(record)
                or record.position.role != "receiver"):
            state = "withheld" if _withheld(record) else "unsupported"
            rows.append(DerivedPlacement(record.id, policy, Position(role="receiver", state=state)))
            continue
        sample = SurveySample(stamp / 1000, key.segment)
        target = sample.time_s + policy.offset_s
        run = index.get(key, ())
        cursor = cursors[key]
        while cursor < len(run):
            comparisons += 1
            if run[cursor][1].time_s > target:
                break
            cursor += 1
            advances += 1
        cursors[key] = cursor

        # Only the last equal or earlier fix and its successor affect the gap test.
        window = tuple(fix for _, fix in run[max(0, cursor - 1):cursor + 1])
        candidates += len(window)
        decision, = policy._apply((sample,), window)
        # A recorded pause ends coverage at the last fix even without a later
        # fix in this run. A clock reversal alone keeps the usual age policy.
        if cursor == len(run) and key in closed and decision.age_s:
            decision = replace(decision, reason="gap", lat=None, lon=None)
        earlier = run[cursor - 1][0] if decision.fix else None
        later = run[cursor][0] if cursor < len(run) else None
        rows.append(DerivedPlacement(
            record.id, policy, _position(decision, earlier),
            earlier.id if earlier else None, later.id if later else None,
        ))
    return JoinResult(tuple(rows), indexed, advances, comparisons, candidates)
