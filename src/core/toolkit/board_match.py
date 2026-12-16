"""Compare offline board manifests. Agreement cannot establish what hardware runs."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, get_args

from .fleet_drift import Processor

_ROLES = get_args(Processor)


def _check_labels(*values: str | None) -> None:
    for value in values:
        if value is not None and (
            type(value) is not str or not value or value != value.strip() or not value.isprintable()
        ):
            raise ValueError("Use exact nonempty labels or None for missing evidence")


@dataclass(frozen=True, slots=True)
class ProcessorImage:
    processor: Processor
    chip: str | None = None
    release_id: str | None = None
    version: str | None = None
    sha256: str | None = None

    def __post_init__(self) -> None:
        if type(self.processor) is not str or self.processor not in _ROLES:
            raise ValueError("Unknown processor role")
        _check_labels(self.chip, self.release_id, self.version)
        if self.sha256 is not None:
            if type(self.sha256) is not str or not re.fullmatch("[0-9a-fA-F]{64}", self.sha256):
                raise ValueError("Expected a full SHA-256 digest")
            object.__setattr__(self, "sha256", self.sha256.lower())

    @classmethod
    def from_bytes(
        cls, processor: Processor, chip: str, release_id: str, version: str, image: bytes,
    ) -> ProcessorImage:
        if type(image) is not bytes or not image:
            raise ValueError("Expected nonempty image bytes")
        return cls(processor, chip, release_id, version, hashlib.sha256(image).hexdigest())


@dataclass(frozen=True, slots=True)
class BoardManifest:
    """Use an explicit display ID even for a board without a display."""

    board_id: str | None = None
    revision: str | None = None
    display: str | None = None
    images: tuple[ProcessorImage, ...] = ()

    def __post_init__(self) -> None:
        _check_labels(self.board_id, self.revision, self.display)
        if type(self.images) is not tuple or any(
            type(row) is not ProcessorImage for row in self.images
        ):
            raise ValueError("Expected a tuple of processor images")
        if len({row.processor for row in self.images}) != len(self.images):
            raise ValueError("Each processor role may appear only once")


@dataclass(frozen=True, slots=True)
class FieldCheck:
    field: str
    expected: str | None
    supplied: str | None

    @property
    def state(self) -> Literal["missing", "conflict", "match"]:
        if self.expected is None or self.supplied is None:
            return "missing"
        return "match" if self.expected == self.supplied else "conflict"


@dataclass(frozen=True, slots=True)
class MatchReport:
    checks: tuple[FieldCheck, ...]
    reported_versions: tuple[FieldCheck, ...]
    clock_consistent: bool | None

    @property
    def verdict(self) -> Literal["conflict", "incomplete", "manifest_match"]:
        states = {check.state for check in self.checks}
        if "conflict" in states:
            return "conflict"
        return "manifest_match" if states == {"match"} else "incomplete"


def match_board(
    manifest: BoardManifest,
    candidate: BoardManifest,
    *,
    reported_versions: Mapping[Processor, str | None] | None = None,
    clock_consistent: bool | None = None,
) -> MatchReport:
    """The reference lists every required role, including main. Reports are independent."""
    if type(manifest) is not BoardManifest or type(candidate) is not BoardManifest:
        raise ValueError("Expected two board manifests")
    if clock_consistent is not None and type(clock_consistent) is not bool:
        raise ValueError("Expected a boolean clock observation or None")
    versions = {} if reported_versions is None else reported_versions
    if not isinstance(versions, Mapping) or any(
        type(role) is not str or role not in _ROLES for role in versions
    ):
        raise ValueError("Expected reported versions by processor role")
    _check_labels(*versions.values())

    checks = [
        FieldCheck("board_id", manifest.board_id, candidate.board_id),
        FieldCheck("revision", manifest.revision, candidate.revision),
        FieldCheck("display", manifest.display, candidate.display),
    ]
    expected = {row.processor: row for row in manifest.images}
    supplied = {row.processor: row for row in candidate.images}
    observations = []
    for role in _ROLES:
        target = expected.get(role)
        actual = supplied.get(role)
        if role != "main" and target is None and actual is None and role not in versions:
            continue
        observations.append(FieldCheck(
            f"{role}.version", target.version if target else None, versions.get(role),
        ))
        if role != "main" and target is None:
            if actual is not None:
                checks.append(FieldCheck(f"{role}.processor", "absent", role))
            continue
        checks.append(FieldCheck(
            f"{role}.processor", role if target else None, role if actual else None,
        ))
        for field in ("chip", "release_id", "version", "sha256"):
            checks.append(FieldCheck(
                f"{role}.{field}", getattr(target, field, None), getattr(actual, field, None),
            ))
    return MatchReport(tuple(checks), tuple(observations), clock_consistent)
