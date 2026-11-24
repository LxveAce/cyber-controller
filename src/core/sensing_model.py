"""Keep one current presence and motion verdict per node from CsiSensorProtocol sensing_verdict
events. Use the supplied clock to fade readings over their TTL and evict the stalest at
capacity. No Qt or I/O. Never transmit or route people into the target pool. Only presence
and motion are PROVEN for commodity 2.4 GHz CSI in SENSING_TIERS.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass, field

from src.core.sensing import PROVEN

_MAX_NODES = 256          # stalest node is evicted when a new one arrives at the cap
_DEFAULT_TTL = 15.0       # seconds since last_seen after which a node's reading is considered stale
_MOTION_HISTORY = 64      # bounded per-node motion ring for a future trend sparkline
_NOT_TAKEN_KEPT = 16      # ports whose reading was not taken; the one heard from longest ago goes


@dataclass
class NodeSensing:
    """Latest verdict, age and bounded motion trend for one node."""

    node_id: str
    presence: bool = False
    motion: float = 0.0
    confidence: float = 0.0
    tier: str = PROVEN
    first_seen: float = 0.0
    last_seen: float = 0.0
    verdicts: int = 0
    motion_history: list[float] = field(default_factory=list)

    def age(self, now: float) -> float:
        return max(0.0, now - self.last_seen)

    def is_fresh(self, now: float, ttl: float = _DEFAULT_TTL) -> bool:
        return self.age(now) <= ttl

    def freshness(self, now: float, ttl: float = _DEFAULT_TTL) -> float:
        """Fade from 1.0 when seen to 0.0 at or beyond the TTL."""
        if ttl <= 0:
            return 1.0
        return max(0.0, min(1.0, 1.0 - self.age(now) / ttl))

    def occupied(self, now: float, ttl: float = _DEFAULT_TTL) -> bool:
        """Report occupancy only for fresh presence readings. A silent node's last positive
        verdict must expire.
        """
        return self.presence and self.is_fresh(now, ttl)


class SensingModel:
    """Bounded, TTL-aware rollup of CSI sensing verdicts (mirrors ``DroneWatchModel``)."""

    def __init__(self, max_nodes: int = _MAX_NODES) -> None:
        self._nodes: dict[str, NodeSensing] = {}
        self._max_nodes = max(1, int(max_nodes))
        # Per port, the newest reading that was not taken: (said_at, words), oldest first.
        self._not_taken: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self._not_taken_dropped = 0
        self._not_taken_lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._nodes)

    @property
    def count(self) -> int:
        return len(self._nodes)

    def observe(self, data: object, now: float) -> "NodeSensing | None":
        """Return the updated row or None for non-dict input. Use ``node`` for missing IDs so a
        single unnamed sensor still works.
        """
        if not isinstance(data, dict):
            return None
        node_id = str(data.get("node_id", "") or "").strip() or "node"
        n = self._nodes.get(node_id)
        if n is None:
            if len(self._nodes) >= self._max_nodes:
                self._evict_stalest()
            n = NodeSensing(node_id=node_id, first_seen=now)
            self._nodes[node_id] = n
        # Current-state fields: latest verdict wins (presence/motion/confidence are a live reading).
        n.presence = bool(data.get("presence"))
        n.motion = _clamp01(_num(data.get("motion"), 0.0))
        n.confidence = _clamp01(_num(data.get("confidence"), 0.0))
        tier = data.get("tier")
        if tier:
            n.tier = str(tier)
        n.motion_history.append(n.motion)
        if len(n.motion_history) > _MOTION_HISTORY:
            del n.motion_history[: len(n.motion_history) - _MOTION_HISTORY]
        n.last_seen = now
        n.verdicts += 1
        return n

    def not_taken_from(self, port: str, said_at: float, words: str) -> bool:
        """Keep that a reading from *port* was not taken, when and why. Each port holds its
        newest. Ports come from whatever is plugged in, so the list keeps the newest and counts
        the ones that went. Returns whether *port* was not listed before."""
        with self._not_taken_lock:
            new = port not in self._not_taken
            self._not_taken[port] = (said_at, words)
            self._not_taken.move_to_end(port)
            if len(self._not_taken) > _NOT_TAKEN_KEPT:
                self._not_taken.popitem(last=False)
                self._not_taken_dropped += 1
            return new

    def not_taken(self) -> "tuple[list[dict], int]":
        """The readings not taken, newest first, as ``{port, said_at, words}``, and how many
        older ones went from the list."""
        with self._not_taken_lock:
            listed = [{"port": port, "said_at": said_at, "words": words}
                      for port, (said_at, words) in reversed(self._not_taken.items())]
            return listed, self._not_taken_dropped

    def _evict_stalest(self) -> None:
        """Evict the oldest reading to bound memory as transient nodes appear."""
        if not self._nodes:
            return
        stalest = min(self._nodes.values(), key=lambda n: n.last_seen)
        self._nodes.pop(stalest.node_id, None)

    def get(self, node_id: str) -> "NodeSensing | None":
        return self._nodes.get(node_id.strip()) if isinstance(node_id, str) else None

    def nodes(self, now: float | None = None, ttl: float = _DEFAULT_TTL,
              fresh_only: bool = False) -> "list[NodeSensing]":
        """Snapshot of node rows, most-recently-seen first. fresh_only drops rows older than ttl."""
        rows = list(self._nodes.values())
        if fresh_only and now is not None:
            rows = [n for n in rows if n.is_fresh(now, ttl)]
        rows.sort(key=lambda n: n.last_seen, reverse=True)
        return rows

    def summary(self, now: float, ttl: float = _DEFAULT_TTL) -> dict:
        """Header counts: total nodes tracked, how many are fresh, and how many report the room
        occupied RIGHT NOW (fresh + presence). ``any_occupied`` drives a room-occupied indicator."""
        rows = list(self._nodes.values())
        occupied = sum(1 for n in rows if n.occupied(now, ttl))
        return {
            "total": len(rows),
            "fresh": sum(1 for n in rows if n.is_fresh(now, ttl)),
            "occupied": occupied,
            "any_occupied": occupied > 0,
        }


def _num(value: object, default: float) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _clamp01(v: float) -> float:
    return 0.0 if v < 0.0 else 1.0 if v > 1.0 else v
