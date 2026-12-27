"""Origins of field data and the lifecycle shared by drive sources."""

from dataclasses import KW_ONLY, dataclass
from enum import StrEnum
from typing import Protocol, runtime_checkable

from .codec import (
    Record,
    boolean,
    checked,
    choice,
    epoch,
    filename,
    identifier,
    integer,
    mapping,
    note,
    optional,
    pattern,
    sequence,
    text,
)


class FileKind(StrEnum):
    WIGLE = "wigle"
    SUMMARY = "summary"
    AIRCRAFT_CSV = "aircraft_csv"
    AIRCRAFT_GZ = "aircraft_gz"
    MESH_CSV = "mesh_csv"
    MESH_GZ = "mesh_gz"
    TRACK = "track"
    AVR = "avr"
    WAV = "wav"
    RECON = "recon"
    CC_JSON = "cc_json"
    UNKNOWN = "unknown"


sha256_digest = pattern(r"[0-9A-Fa-f]{64}")


def _host_label(value):
    if "/" in text(value) or "\\" in value or value.startswith((".", "~")):
        raise ValueError("expected a host")
    return value


def _family(value):
    from .drive_sources import families

    if not isinstance(value, str) or value not in families():
        raise ValueError("invalid choice")
    return value


@dataclass(frozen=True)
class SourceRef(Record):
    family: str = checked(_family)
    id: str = checked(identifier)
    _: KW_ONLY
    via: str = checked(text, default="")
    hops: int | None = checked(optional(integer), default=None)
    air: bool = checked(boolean, default=False)

    def __init__(self, family: str, id: str, *legacy, via: str = "",
                 hops: int | None = None, air: bool = False):
        # Only the complete original signature predates the optional details.
        if legacy:
            if len(legacy) != 3 or via != "" or hops is not None or air is not False:
                raise TypeError("Pass via, hops and air by keyword.")
            via, hops, air = legacy
        object.__setattr__(self, "family", family)
        object.__setattr__(self, "id", id)
        object.__setattr__(self, "via", via)
        object.__setattr__(self, "hops", hops)
        object.__setattr__(self, "air", air)


@dataclass(frozen=True)
class SourceFile(Record):
    name: str = checked(filename)
    kind: FileKind = checked(FileKind)
    sha256: str = checked(sha256_digest)
    bytes: int = checked(integer)
    schema: str = checked(text)
    preamble: dict[str, str] = checked(mapping(note))
    imported_at: float = checked(epoch)
    origin: str = checked(choice("upload", "folder", "handheld"))
    host_label: str = checked(_host_label)
    rows_ok: int = checked(integer)
    rows_bad: int = checked(integer)
    notes: tuple[str, ...] = checked(sequence(note))


@runtime_checkable
class DriveSource(Protocol):
    def start(self, session_id: str | None, request: dict) -> dict: ...
    def stop(self) -> dict: ...
    def status(self) -> dict: ...
    def cancel_all(self) -> None: ...
    def close(self) -> None: ...
