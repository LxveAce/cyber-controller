"""Compare supplied backup bytes and manifests without opening files or restoring data."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Literal


_SHA256 = re.compile(r"[0-9a-fA-F]{64}\Z")


@dataclass(frozen=True, slots=True)
class BackupExtent:
    start: int
    length: int
    sha256: str

    @property
    def end(self) -> int:
        return self.start + self.length


@dataclass(frozen=True, slots=True)
class BackupManifest:
    format: str
    chip: str
    board_id: str
    flash_size: int
    size_detected: bool
    image_sha256: str
    extents: tuple[BackupExtent, ...]


@dataclass(frozen=True, slots=True)
class ByteRange:
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class BackupComparison:
    verified: bool
    issues: tuple[str, ...]
    changed: tuple[ByteRange, ...]
    digest_coverage_left: tuple[ByteRange, ...]
    digest_coverage_right: tuple[ByteRange, ...]
    omitted_left: tuple[ByteRange, ...]
    omitted_right: tuple[ByteRange, ...]
    target_match: bool | None
    restore_compatibility: Literal["unknown"] = "unknown"


def _gaps(size: int, extents: tuple[BackupExtent, ...]) -> tuple[ByteRange, ...]:
    gaps = []
    cursor = 0
    for extent in extents:
        if cursor < extent.start:
            gaps.append(ByteRange(cursor, extent.start))
        cursor = extent.end
    if cursor < size:
        gaps.append(ByteRange(cursor, size))
    return tuple(gaps)


def _inspect(
    manifest: BackupManifest, image: bytes, side: str
) -> tuple[list[str], tuple[ByteRange, ...], tuple[ByteRange, ...]]:
    issues = []
    if manifest.format != "raw":
        return [f"{side}: unsupported package format"], (), ()
    if (not isinstance(manifest.chip, str) or not manifest.chip
            or not isinstance(manifest.board_id, str) or not manifest.board_id
            or type(manifest.flash_size) is not int
            or manifest.flash_size <= 0 or type(manifest.size_detected) is not bool):
        return [f"{side}: incomplete target metadata"], (), ()
    if len(image) != manifest.flash_size:
        issues.append(f"{side}: image length differs from declared flash size")
    if not manifest.size_detected:
        issues.append(f"{side}: flash size was assumed")
    if not isinstance(manifest.image_sha256, str) or not _SHA256.fullmatch(manifest.image_sha256):
        issues.append(f"{side}: invalid image digest")
    elif hashlib.sha256(image).hexdigest() != manifest.image_sha256.lower():
        issues.append(f"{side}: image digest mismatch")

    previous = 0
    valid = True
    for extent in manifest.extents:
        if (type(extent.start) is not int or type(extent.length) is not int
                or extent.start < previous or extent.length <= 0
                or extent.end > manifest.flash_size
                or not isinstance(extent.sha256, str) or not _SHA256.fullmatch(extent.sha256)):
            valid = False
            break
        previous = extent.end
    if not valid:
        issues.append(f"{side}: invalid or overlapping extent")
        return issues, (), ()

    coverage = []
    for extent in manifest.extents:
        if extent.end > len(image):
            issues.append(f"{side}: extent is truncated")
        elif hashlib.sha256(image[extent.start:extent.end]).hexdigest() != extent.sha256.lower():
            issues.append(f"{side}: extent digest mismatch at {extent.start}")
        else:
            coverage.append(ByteRange(extent.start, extent.end))
    return issues, tuple(coverage), _gaps(manifest.flash_size, manifest.extents)


def _changed(left: bytes, right: bytes, covered: tuple[ByteRange, ...]) -> tuple[ByteRange, ...]:
    changed = []
    for span in covered:
        start = None
        for position in range(span.start, span.end):
            if left[position] != right[position]:
                if start is None:
                    start = position
            elif start is not None:
                changed.append(ByteRange(start, position))
                start = None
        if start is not None:
            changed.append(ByteRange(start, span.end))
    return tuple(changed)


def compare_backups(left: BackupManifest, left_image: bytes,
                    right: BackupManifest, right_image: bytes) -> BackupComparison:
    """Report verified byte differences only; matching bytes do not prove a safe restore."""
    left_issues, left_coverage, left_omitted = _inspect(left, left_image, "left")
    right_issues, right_coverage, right_omitted = _inspect(right, right_image, "right")
    issues = left_issues + right_issues
    target_match = None
    if left.format == right.format == "raw" and not any(
            "target metadata" in issue for issue in issues):
        target_match = (left.chip, left.board_id, left.flash_size) == (
            right.chip, right.board_id, right.flash_size)
        if not target_match:
            issues.append("target metadata differs")
    verified = not issues
    common = []
    if verified:
        for a in left_coverage:
            for b in right_coverage:
                start, end = max(a.start, b.start), min(a.end, b.end)
                if start < end:
                    common.append(ByteRange(start, end))
    return BackupComparison(verified, tuple(issues),
                            _changed(left_image, right_image, tuple(common)) if verified else (),
                            left_coverage, right_coverage, left_omitted, right_omitted,
                            target_match)
