"""Compare supplied fleet snapshots without contacting boards or trusting port names."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal


Processor = Literal["main", "radio"]


@dataclass(frozen=True, slots=True)
class BuildSnapshot:
    processor: Processor
    firmware: str | None = None
    revision: str | None = None
    capabilities: frozenset[str] | None = None

    def __post_init__(self) -> None:
        if type(self.processor) is not str or self.processor not in ("main", "radio"):
            raise ValueError("Unknown processor")
        for value in (self.firmware, self.revision):
            if value is not None and (type(value) is not str or not value.strip()):
                raise ValueError("Build labels must be nonempty strings")
        if self.capabilities is not None and (
            type(self.capabilities) is not frozenset
            or any(type(item) is not str or not item.strip() for item in self.capabilities)
        ):
            raise ValueError("Capabilities must be a set of nonempty labels")


def _check_builds(builds: tuple[BuildSnapshot, ...]) -> None:
    if type(builds) is not tuple or any(type(build) is not BuildSnapshot for build in builds):
        raise ValueError("Expected processor snapshots")
    if len({build.processor for build in builds}) != len(builds):
        raise ValueError("Each processor may appear once")


@dataclass(frozen=True, slots=True)
class ExpectedBoard:
    board_id: str
    role: str
    builds: tuple[BuildSnapshot, ...]

    def __post_init__(self) -> None:
        if (type(self.board_id) is not str or not self.board_id.strip()
                or type(self.role) is not str or not self.role.strip()):
            raise ValueError("Expected board identity and role")
        _check_builds(self.builds)


@dataclass(frozen=True, slots=True)
class ObservedBoard:
    report_id: str
    board_id: str | None
    captured_at: datetime
    role: str | None
    builds: tuple[BuildSnapshot, ...]
    identity_verified: bool = False
    clock_consistent: bool = True
    port: str | None = None

    def __post_init__(self) -> None:
        if (type(self.report_id) is not str or not self.report_id.strip()
                or (self.board_id is not None
                    and (type(self.board_id) is not str or not self.board_id.strip()))):
            raise ValueError("Invalid report or board identity")
        if type(self.captured_at) is not datetime or self.captured_at.tzinfo is None:
            raise ValueError("Capture time must have a timezone")
        if self.role is not None and (type(self.role) is not str or not self.role.strip()):
            raise ValueError("Invalid observed role")
        if type(self.identity_verified) is not bool or type(self.clock_consistent) is not bool:
            raise ValueError("Identity and clock flags must be boolean")
        _check_builds(self.builds)


@dataclass(frozen=True, slots=True)
class Difference:
    field: str
    expected: str | frozenset[str]
    observed: str | frozenset[str]


@dataclass(frozen=True, slots=True)
class BoardComparison:
    board_id: str
    state: Literal["compared", "missing", "unresolved"]
    report_id: str | None
    observed_age: timedelta | None
    differences: tuple[Difference, ...] = ()
    unknown_fields: tuple[str, ...] = ()


def compare_fleet(
    expected: tuple[ExpectedBoard, ...],
    observed: tuple[ObservedBoard, ...],
    *,
    as_of: datetime,
    max_age: timedelta,
) -> tuple[BoardComparison, ...]:
    """Compare only fresh, uniquely identified reports; ports are display evidence only."""
    if (type(expected) is not tuple or any(type(row) is not ExpectedBoard for row in expected)
            or type(observed) is not tuple or any(type(row) is not ObservedBoard for row in observed)):
        raise ValueError("Expected tuples of board snapshots")
    if len({row.board_id for row in expected}) != len(expected):
        raise ValueError("Expected board identities must be unique")
    if (type(as_of) is not datetime or as_of.tzinfo is None
            or type(max_age) is not timedelta or max_age < timedelta(0)):
        raise ValueError("Provide a timezone-aware comparison time and nonnegative age")

    reports: dict[str, list[ObservedBoard]] = {}
    for row in observed:
        if row.board_id is not None:
            reports.setdefault(row.board_id, []).append(row)

    result = []
    for board in expected:
        candidates = reports.get(board.board_id, [])
        if not candidates:
            result.append(BoardComparison(board.board_id, "missing", None, None))
            continue
        distinct: dict[str, ObservedBoard] = {}
        conflicting = False
        for row in candidates:
            previous = distinct.setdefault(row.report_id, row)
            if previous != row:
                conflicting = True
        if conflicting or len(distinct) != 1:
            result.append(BoardComparison(board.board_id, "unresolved", None, None))
            continue
        report = next(iter(distinct.values()))
        age = as_of - report.captured_at
        if (not report.identity_verified or not report.clock_consistent
                or age < timedelta(0) or age > max_age):
            result.append(BoardComparison(board.board_id, "unresolved", report.report_id, age))
            continue

        differences: list[Difference] = []
        unknown: list[str] = []
        if report.role is None:
            unknown.append("role")
        elif report.role != board.role:
            differences.append(Difference("role", board.role, report.role))
        seen = {build.processor: build for build in report.builds}
        for target in board.builds:
            actual = seen.get(target.processor)
            for field in ("firmware", "revision", "capabilities"):
                wanted = getattr(target, field)
                if wanted is None:
                    continue
                key = f"{target.processor}.{field}"
                value = getattr(actual, field) if actual is not None else None
                if value is None:
                    unknown.append(key)
                elif value != wanted:
                    differences.append(Difference(key, wanted, value))
        result.append(BoardComparison(
            board.board_id, "compared", report.report_id, age,
            tuple(differences), tuple(unknown),
        ))
    return tuple(result)
