"""Export the session's access points, clients and BLE devices from TargetPool as CSV. Pass
untrusted SSIDs, vendors, sources and MACs through wardrive._csv_field to prevent spreadsheet
formula injection. Write numeric channels and RSSI directly so negative values such as -52
stay numeric.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from src.core.wardrive import _csv_field
from src.models.target import Target

# Column order for the exported CSV. Stable so downstream tooling / a re-import can rely on it.
TARGET_CSV_COLUMNS: tuple[str, ...] = (
    "type", "ssid", "mac", "rssi", "channel", "device_source", "encryption", "vendor",
    "first_seen", "last_seen",
)


def _iso(dt: Any) -> str:
    """ISO-8601 string for a datetime; tolerant of a plain string / None so a malformed field can't abort."""
    try:
        return dt.isoformat()
    except AttributeError:
        return "" if dt is None else str(dt)


def target_to_csv_row(t: Target) -> str:
    """One CSV line for a target (no trailing newline). Column order matches :data:`TARGET_CSV_COLUMNS`."""
    return ",".join([
        _csv_field(t.target_type.value),
        _csv_field(t.ssid),
        _csv_field(t.mac),
        str(int(t.rssi)),
        str(int(t.channel)),
        _csv_field(t.device_source),
        _csv_field(t.encryption),
        _csv_field(t.vendor),
        _iso(t.timestamp),
        _iso(t.last_seen),
    ])


def targets_to_csv(targets: Iterable[Target]) -> str:
    """Render targets as a full CSV document: header row + one row per target + a trailing newline."""
    lines = [",".join(TARGET_CSV_COLUMNS)]
    lines.extend(target_to_csv_row(t) for t in targets)
    return "\n".join(lines) + "\n"


def export_targets_csv(targets: Iterable[Target], path: Any) -> int:
    """Write *targets* to *path* as CSV. Returns the number of target rows written (header excluded)."""
    rows = list(targets)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(targets_to_csv(rows))
    return len(rows)
