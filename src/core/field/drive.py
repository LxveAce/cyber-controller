"""Session manifests, parts and persistent warnings."""

from dataclasses import dataclass
from datetime import datetime

from .codec import (
    Record,
    boolean,
    checked,
    choice,
    epoch,
    filename,
    integer,
    note,
    optional,
    pattern,
    sequence,
    text,
)
from .source import FileKind, SourceFile, SourceRef, sha256_digest

_STEM = pattern(r"[0-9]{8}-[0-9]{6}(?:-[0-9]+)?")
_OTHER_COUNTS = frozenset((
    "rows", "placed", "unplaced", "ignored", "dropped",
    "alert_delayed", "alert_dropped", "alert_suppressed",
))


def _session_id(value):
    datetime.strptime(_STEM(text(value))[:15], "%Y%m%d-%H%M%S")
    return value


def _counts(value):
    from .drive_sources import count_keys

    if not isinstance(value, dict):
        raise ValueError("expected counts")
    allowed = count_keys() | _OTHER_COUNTS
    return {k: integer(v) for k, v in value.items() if k in allowed}


@dataclass(frozen=True)
class DrivePart(Record):
    index: int = checked(integer)
    filename: str = checked(filename)
    kind: FileKind = checked(FileKind)
    rows: int = checked(integer)
    bytes: int = checked(integer)
    sha256: str | None = checked(optional(sha256_digest))
    state: str = checked(choice("active", "complete", "incomplete"))
    created_at: float = checked(epoch)


@dataclass(frozen=True)
class DriveWarning(Record):
    code: str = checked(choice("storage", "position", "source", "time"))
    text: str = checked(note)
    since: float = checked(epoch)
    acknowledged: bool = checked(boolean)
    lasting: bool = checked(boolean)


@dataclass(frozen=True)
class DriveSession(Record):
    id: str = checked(_session_id)
    name: str = checked(text)
    origin: str = checked(choice("live", "import", "recovered"))
    state: str = checked(choice("waiting", "running", "stopping", "stopped", "incomplete", "discarded"))
    started_at: float = checked(epoch)
    stopped_at: float | None = checked(optional(epoch))
    row_policy: str = checked(choice("representative", "full"))
    sources: tuple[SourceRef, ...] = checked(sequence(SourceRef.from_json))
    counts: dict[str, int] = checked(_counts)
    parts: tuple[DrivePart, ...] = checked(sequence(DrivePart.from_json))
    files: tuple[SourceFile, ...] = checked(sequence(SourceFile.from_json))
    warnings: tuple[DriveWarning, ...] = checked(sequence(DriveWarning.from_json))
    app_version: str = checked(text)
    next_part: int | None = checked(optional(integer), default=None)

    def next_index(self) -> int:
        """Removed parts may still have a held copy or a queued export under their number."""
        return max(self.next_part or 1, max((p.index for p in self.parts), default=0) + 1)
