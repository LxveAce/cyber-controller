"""Infer likely operators from LoRaWAN data headers without authenticating the MIC.

Names follow LoRa Alliance NetID Allocations R119. For released IDs the
table retains historical names from The Things Network's prefix assignments.
"""

from __future__ import annotations

import json
import math
from importlib.resources import files

_NID_BITS = (6, 6, 9, 11, 12, 13, 15, 17)


def _operator_index() -> dict[tuple[int, int], tuple[str, str]]:
    table = files("src.config").joinpath("lora", "netid_operators.json")
    index = {}
    for net_id, operator in json.loads(table.read_text(encoding="utf-8")).items():
        value = int(net_id, 16)
        kind = value >> 21
        suffix = value & ((1 << _NID_BITS[kind]) - 1)
        # Several allocations can share a prefix. Registry order breaks ties.
        index.setdefault((kind, suffix), (net_id, operator))
    return index


_OPERATORS = _operator_index()


def recognize(frame: bytes) -> dict | None:
    """Read a data frame's network prefix, leaving options and payload untouched."""
    if len(frame) < 12 or frame[0] & 3:
        return None
    message_type = frame[0] >> 5
    if message_type not in (2, 3, 4, 5) or 12 + (frame[5] & 0x0F) > len(frame):
        return None

    dev_addr = int.from_bytes(frame[1:5], "little")
    # Count leading ones in the type prefix, then skip its terminating bit.
    kind = min(7, 32 - (dev_addr ^ 0xFFFFFFFF).bit_length())
    width = _NID_BITS[kind]
    suffix = (dev_addr >> (31 - kind - width)) & ((1 << width) - 1)
    match = _OPERATORS.get((kind, suffix))
    if match is None or match[0] in ("000000", "000001"):
        return None
    net_id, operator = match
    return {
        "net_id": net_id,
        "operator": operator,
        "exact": kind <= 2,
        "uplink": message_type in (2, 4),
        "address": "02:4C:57:" + bytes.fromhex(net_id).hex(":").upper(),
    }


class OperatorTracker:
    """Confirm a network from an uplink or two downlinks within one hour."""

    def __init__(self) -> None:
        self._seen: dict[str, tuple[float, bool]] = {}

    def observe(self, frame: bytes, rssi: float | None, now: float) -> dict | None:
        """Use monotonic seconds for the current listening session."""
        hit = recognize(frame)
        if hit is None:
            return None
        net_id = hit["net_id"]
        confirmed = hit.pop("uplink")
        if net_id in self._seen:
            last, already_confirmed = self._seen[net_id]
            confirmed = confirmed or already_confirmed or now - last <= 3600
        elif len(self._seen) == 16:
            oldest = min(self._seen, key=lambda key: self._seen[key][0])
            del self._seen[oldest]
        self._seen[net_id] = now, confirmed
        if not confirmed:
            return None

        hit["rssi"] = None
        if type(rssi) is int or (isinstance(rssi, float) and math.isfinite(rssi)):
            hit["rssi"] = max(-127, min(0, rssi))
        return hit
