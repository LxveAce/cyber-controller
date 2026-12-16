"""Optional, already connected local Wi-Fi service. Inventory stays on the desktop."""

import re
from dataclasses import dataclass
from threading import Event
from typing import Protocol

from ..field.observation import Observation
from . import wifi_sweep


class LocalHelper(Protocol):
    def describe(self) -> dict:
        """Return version and operations without opening a device or changing access."""
        ...

    def sweep(self, interface: str, stop: Event) -> list[Observation]:
        """Return only after releasing the interface, including on cancellation."""
        ...


@dataclass(frozen=True)
class RadioBackend:
    helper: LocalHelper | None
    version: str = ""
    reason: str = ""

    def status(self) -> dict:
        return dict(mode="helper" if self.helper is not None else "direct",
                    version=self.version, reason=self.reason,
                    operations=["sweep"] if self.helper is not None else [],
                    direct_operations=["adapters", "sweep"])

    def scanner(self, adapter, stop, *, direct=False):
        if self.helper is None:
            return wifi_sweep.Scanner(adapter, stop, direct=direct)
        return _HelperScanner(self.helper, adapter["interface"], stop)


def negotiate(helper: LocalHelper | None) -> RadioBackend:
    if helper is None:
        return RadioBackend(None, reason="No local radio service configured.")
    try:
        info = helper.describe()
    except Exception:
        return RadioBackend(None, reason="Local radio service unavailable.")
    version = info.get("version") if isinstance(info, dict) else None
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]{1,4}(?:\.[0-9]{1,4}){1,2}", version):
        return RadioBackend(None, reason="Invalid local radio service version.")
    operations = info.get("operations")
    if (not version.startswith("1.") or not isinstance(operations, (list, tuple))
            or not all(isinstance(op, str) for op in operations)
            or "sweep" not in operations or not callable(getattr(helper, "sweep", None))):
        return RadioBackend(None, version, "Incompatible local radio service.")
    return RadioBackend(helper, version)


@dataclass
class _HelperScanner:
    helper: LocalHelper
    interface: str
    stop: Event
    method = "local service"
    fallback = ""
    freshness = "unknown"
    stale = 0

    def sweep(self) -> list[Observation]:
        if self.stop.is_set():
            raise wifi_sweep.ScanError("Wi-Fi sweep cancelled.")
        try:
            rows = self.helper.sweep(self.interface, self.stop)
        except Exception:
            # The service may have started the sweep. Retrying directly could duplicate it.
            raise wifi_sweep.ScanError("Local radio service sweep failed.") from None
        if not isinstance(rows, list) or not all(
            isinstance(row, Observation) and row.kind == "wifi"
            and row.source.family == "host_wifi" and row.source.id == self.interface
            for row in rows
        ):
            raise wifi_sweep.ScanError("Invalid local radio service response.")
        return rows
