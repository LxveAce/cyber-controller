"""Receive-only Wi-Fi CSI verdicts from firmware/node/node.ino.

The node reports presence, motion and confidence, never raw CSI. Use
src.core.sensing.parse_verdict to match its snprintf format. Control uses sealed
NodeLink frames. There is no serial CLI. A sensing_verdict bypasses target_ingest, the
Target pool and AutoRouter because it describes a reading rather than a scan target.

Only presence and motion are in the PROVEN tier of SENSING_TIERS for commodity 2.4 GHz
Wi-Fi. The firmware compiled with esp32:esp32@2.0.11, but live CSI captures remain
unverified. Keep the registered parser out of public display names and counts until
hardware validation.
"""
from __future__ import annotations

from typing import Annotated

from src.core.sensing import parse_verdict
from src.protocols.base import BaseProtocol, CommandInfo
from src.protocols.events import Event, Length, record


@record
class SensingVerdict(Event):
    OLD = "sensing_verdict"
    OLD_KEYS = {"presence": "presence", "motion": "motion", "confidence": "confidence",
                "tier": "tier", "node_id": "node_id"}
    presence: bool
    motion: float
    confidence: float
    tier: Annotated[str, Length(0, 32)]
    node_id: Annotated[str, Length(0, 65536)]


class CsiSensorProtocol(BaseProtocol):
    """Parser for a Wi-Fi CSI sensing node (receive-only, no CLI)."""

    driver_type = "controlmap"           # passive sensor: no text CLI (mirrors DroneMesh/FlockYou)
    capabilities = frozenset({"wifi"})   # senses via commodity 2.4 GHz Wi-Fi CSI

    @property
    def protocol_name(self) -> str:
        return "csi-sensor"

    def parse_line(self, line: str) -> Event | None:
        verdict = parse_verdict(line)
        if verdict is None:
            return None
        return SensingVerdict.of(
            "csi_sensor", presence=verdict.presence, motion=verdict.motion,
            confidence=verdict.confidence, tier=verdict.tier, node_id=verdict.node_id,
        )

    def get_commands(self) -> list[CommandInfo]:
        return []

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        if args:
            return f"{cmd} " + " ".join(str(v) for v in args.values())
        return cmd

    def identify(self, line: str) -> bool:
        # A verdict line is unambiguous: it parses under the sensing core's tolerant parser.
        return parse_verdict(line) is not None
