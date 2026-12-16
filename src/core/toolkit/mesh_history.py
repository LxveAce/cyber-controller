"""Offline, time-indexed observations of decoded mesh traffic.

Edges describe what a receiver observed. A hop count does not identify relays,
and signal strength does not establish a route or a peer position.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from src.core.field.mesh import MeshPacket
from src.core.toolkit.tunnel_file import TunnelSummary


@dataclass(frozen=True)
class MeshSession:
    session: str
    receiver: str
    health: TunnelSummary
    packets: tuple[MeshPacket, ...]

    def __post_init__(self) -> None:
        if not self.session or not self.receiver or not isinstance(self.health, TunnelSummary):
            raise ValueError("Session, receiver, and recorder summary are required")
        if not isinstance(self.packets, tuple) or any(
            not isinstance(packet, MeshPacket) for packet in self.packets
        ):
            raise ValueError("Packets must be decoded mesh records")


@dataclass(frozen=True)
class SessionHealth:
    session: str
    receiver: str
    recorder_version: str
    source_model: str
    received: int
    explicit_drops: int | None
    write_faults: int | None
    close_state: str


@dataclass(frozen=True)
class LinkObservation:
    session: str
    receiver: str
    network: str
    sender: str
    at: float
    path: str
    hops: int | None
    event_key: str | None


@dataclass(frozen=True)
class LinkGraph:
    at: float
    receivers: tuple[str, ...]
    peers: tuple[tuple[str, str], ...]
    edges: tuple[LinkObservation, ...]
    identified_events: int
    unidentified_observations: int
    health: tuple[SessionHealth, ...]


class MeshHistory:
    """Index confirmed metadata and public event observations by receive time."""

    def __init__(self, sessions: tuple[MeshSession, ...]) -> None:
        if not isinstance(sessions, tuple) or any(
            not isinstance(session, MeshSession) for session in sessions
        ):
            raise ValueError("Sessions must be a tuple of MeshSession records")
        names = [session.session for session in sessions]
        if len(names) != len(set(names)):
            raise ValueError("Session names must be unique")

        self.health = tuple(SessionHealth(
            item.session, item.receiver, item.health.recorder_version,
            item.health.model, item.health.receive_total,
            item.health.dropped if item.health.close_state == "closed" else None,
            item.health.write_faults if item.health.close_state == "closed" else None,
            item.health.close_state,
        ) for item in sessions)
        observations: list[LinkObservation] = []
        for item in sessions:
            seen: set[tuple[str, str, str]] = set()
            for packet in item.packets:
                if packet.network not in ("meshtastic", "meshcore") or packet.node_id is None:
                    continue
                event_id = packet.decoded.get("id")
                key = str(event_id) if isinstance(event_id, str) and event_id else None
                if key is not None:
                    identity = (packet.network, packet.node_id, key)
                    if identity in seen:
                        continue
                    seen.add(identity)
                mqtt = packet.decoded.get("via_mqtt") is True
                path = ("unknown" if mqtt or packet.hops is None else
                        "direct" if packet.hops == 0 else "reported")
                observations.append(LinkObservation(
                    item.session, item.receiver, packet.network, packet.node_id,
                    packet.time_utc, path, packet.hops, key,
                ))
        self.observations = tuple(sorted(
            observations, key=lambda edge: (edge.at, edge.session, edge.receiver,
                                            edge.network, edge.sender)
        ))

    def at(self, time_utc: float) -> LinkGraph:
        if isinstance(time_utc, bool) or not isinstance(time_utc, (int, float)) or not isfinite(time_utc):
            raise ValueError("A finite time is required")
        edges = tuple(edge for edge in self.observations if edge.at <= time_utc)
        identified: set[tuple[str, str, str]] = set()
        anonymous = 0
        for edge in edges:
            if edge.event_key is None:
                anonymous += 1
            else:
                identified.add((edge.network, edge.sender, edge.event_key))
        return LinkGraph(
            time_utc,
            tuple(sorted({edge.receiver for edge in edges})),
            tuple(sorted({(edge.network, edge.sender) for edge in edges})),
            edges, len(identified), anonymous, self.health,
        )
