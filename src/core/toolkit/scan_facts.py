"""Offline facts and reports composed from saved Recon scans."""

from __future__ import annotations

import csv
import io
import json
import math
from dataclasses import dataclass
from xml.etree import ElementTree as ET

from src.core.recon.model import Scan
from src.core.recon.nmap_command import parse_command
from src.core.recon.targets import TargetSet, parse_targets


_OUTCOMES = frozenset({"observed", "timed_out", "cancelled", "unobserved"})
_ORIGINS = frozenset({"observed", "imported", "unknown"})
_STATES = frozenset({"open", "closed", "filtered", "unfiltered", "open|filtered", "closed|filtered", "unknown"})


def _elapsed(value: float | None) -> float | None:
    if value is None:
        return None
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("Elapsed time must be a finite nonnegative number.")
    return float(value)


@dataclass(frozen=True)
class PortFact:
    protocol: str
    number: int
    state: str
    service: str = ""
    version: str = ""

    def __post_init__(self):
        if type(self.protocol) is not str or self.protocol not in {"tcp", "udp"} or type(self.number) is not int or not 1 <= self.number <= 65535:
            raise ValueError("Invalid port identity.")
        if type(self.state) is not str or self.state not in _STATES or type(self.service) is not str or type(self.version) is not str:
            raise ValueError("Invalid port state.")


@dataclass(frozen=True)
class HostFact:
    key: str
    outcome: str
    origin: str
    ports: tuple[PortFact, ...] = ()
    elapsed_s: float | None = None
    uncertainty: tuple[str, ...] = ()

    def __post_init__(self):
        if type(self.key) is not str or not self.key or type(self.outcome) is not str or self.outcome not in _OUTCOMES or type(self.origin) is not str or self.origin not in _ORIGINS:
            raise ValueError("Invalid host fact.")
        if type(self.ports) is not tuple or any(not isinstance(port, PortFact) for port in self.ports) or type(self.uncertainty) is not tuple or any(type(note) is not str for note in self.uncertainty):
            raise ValueError("Invalid host details.")
        if self.outcome != "observed" and self.ports:
            raise ValueError("An unobserved host cannot have port facts.")
        if self.outcome != "observed" and self.origin != "unknown":
            raise ValueError("An unobserved host has unknown origin.")
        _elapsed(self.elapsed_s)


@dataclass(frozen=True)
class ScanFacts:
    requested: TargetSet
    scan_id: str
    scan_state: str
    hosts: tuple[HostFact, ...]
    elapsed_s: float | None = None
    classification: str = "routine"

    def __post_init__(self):
        if not isinstance(self.requested, TargetSet) or type(self.scan_id) is not str or type(self.scan_state) is not str or type(self.classification) is not str or self.classification not in {"routine", "intrusive", "disruptive"} or type(self.hosts) is not tuple or any(not isinstance(host, HostFact) for host in self.hosts):
            raise ValueError("Invalid scan facts.")
        _elapsed(self.elapsed_s)
        keys = [host.key for host in self.hosts]
        if len(keys) != len(set(keys)):
            raise ValueError("Host facts must have unique keys.")

    @property
    def coverage(self) -> dict[str, int]:
        counts = {outcome: sum(host.outcome == outcome for host in self.hosts) for outcome in sorted(_OUTCOMES)}
        counts["unobserved"] += max(0, self.requested.count - len(self.hosts))
        return counts

    @classmethod
    def from_scan(cls, scan: Scan, requested: TargetSet, *, origin: str = "imported") -> ScanFacts:
        if origin not in {"observed", "imported"}:
            raise ValueError("Invalid observation origin.")
        hosts = []
        for host in scan.hosts:
            if not host.key:
                continue
            ports = []
            uncertainty = list(scan.warnings)
            for port in host.ports:
                if port.protocol not in {"tcp", "udp"} or type(port.port) is not int or not 1 <= port.port <= 65535:
                    uncertainty.append("A port without a usable identity was omitted")
                    continue
                ports.append(PortFact(port.protocol, port.port, port.state or "unknown",
                                      port.service.name if port.service else "",
                                      port.service.version if port.service else ""))
            hosts.append(HostFact(host.key, "observed", origin, tuple(ports),
                                  _elapsed(host.ended_at - host.started_at)
                                  if host.started_at is not None and host.ended_at is not None else None,
                                  tuple(uncertainty)))
        level = parse_command(scan.command).level if scan.command else "routine"
        return cls(requested, scan.id, scan.state, tuple(hosts), _elapsed(scan.elapsed_s), level)

    def to_json(self) -> dict:
        return {"format": 1, "requested": list(self.requested.specs), "scan_id": self.scan_id,
                "scan_state": self.scan_state, "elapsed_s": self.elapsed_s,
                "classification": self.classification,
                "hosts": [{"key": host.key, "outcome": host.outcome, "origin": host.origin,
                           "elapsed_s": host.elapsed_s, "uncertainty": list(host.uncertainty),
                           "ports": [vars(port) for port in host.ports]} for host in self.hosts]}

    @classmethod
    def from_json(cls, data: dict) -> ScanFacts:
        if type(data) is not dict or set(data) != {"format", "requested", "scan_id", "scan_state", "elapsed_s", "classification", "hosts"} or type(data["format"]) is not int or data["format"] != 1:
            raise ValueError("Unsupported scan facts or execution request.")
        specs = data["requested"]
        if type(specs) is not list or not specs or any(type(item) is not str for item in specs):
            raise ValueError("Invalid requested scope.")
        requested = parse_targets(" ".join(specs))
        if requested.specs != tuple(specs):
            raise ValueError("Requested scope changed during decoding.")
        if type(data["hosts"]) is not list:
            raise ValueError("Invalid hosts.")
        hosts = []
        for row in data["hosts"]:
            if type(row) is not dict or set(row) != {"key", "outcome", "origin", "ports", "elapsed_s", "uncertainty"}:
                raise ValueError("Invalid host row.")
            if type(row["ports"]) is not list or type(row["uncertainty"]) is not list:
                raise ValueError("Invalid host collections.")
            if any(type(value) is not str for value in row["uncertainty"]):
                raise ValueError("Invalid uncertainty.")
            ports = []
            for port in row["ports"]:
                if type(port) is not dict or set(port) != {"protocol", "number", "state", "service", "version"}:
                    raise ValueError("Invalid port row.")
                ports.append(PortFact(**port))
            hosts.append(HostFact(row["key"], row["outcome"], row["origin"],
                                  tuple(ports), _elapsed(row["elapsed_s"]), tuple(row["uncertainty"])))
        if any(type(data[name]) is not str for name in ("scan_id", "scan_state", "classification")):
            raise ValueError("Invalid scan identity.")
        return cls(requested, data["scan_id"], data["scan_state"], tuple(hosts),
                   _elapsed(data["elapsed_s"]), data["classification"])


class ScanClock:
    """Replay fixture outcomes without scheduling work or reading a clock."""

    @staticmethod
    def replay(requested: TargetSet, events: tuple[HostFact, ...], *, scan_id: str = "simulated",
               elapsed_s: float | None = None, cancelled: bool = False) -> ScanFacts:
        if any(event.outcome == "unobserved" for event in events):
            raise ValueError("Events must describe completed or interrupted attempts.")
        known = {event.key: event for event in events}
        if len(known) != len(events) or any(key not in requested.specs for key in known):
            raise ValueError("Event outside requested scope or duplicate host.")
        hosts = tuple(known.get(key, HostFact(key, "unobserved", "unknown", uncertainty=("No result",)))
                      for key in requested.specs)
        state = "cancelled" if cancelled else "incomplete" if any(host.outcome != "observed" for host in hosts) else "complete"
        return ScanFacts(requested, scan_id, state, hosts, _elapsed(elapsed_s))


class ScanLedger:
    @staticmethod
    def by_origin(facts: ScanFacts) -> dict[str, tuple[str, ...]]:
        return {origin: tuple(host.key for host in facts.hosts if host.origin == origin)
                for origin in sorted(_ORIGINS)}


@dataclass(frozen=True)
class ExpectedService:
    host: str
    protocol: str
    port: int
    service: str
    version: str = ""


class InventoryRules:
    @staticmethod
    def check(facts: ScanFacts, expected: tuple[ExpectedService, ...]) -> tuple[str, ...]:
        hosts = {host.key: host for host in facts.hosts}
        findings = []
        for item in expected:
            host = hosts.get(item.host)
            if host is None or host.outcome != "observed":
                findings.append(f"{item.host}: service not observed")
                continue
            port = next((port for port in host.ports if (port.protocol, port.number) == (item.protocol, item.port)), None)
            if port is None or port.state != "open":
                findings.append(f"{item.host}:{item.port}: expected open service not observed")
            elif port.service != item.service or (item.version and port.version != item.version):
                findings.append(f"{item.host}:{item.port}: service or version differs")
        return tuple(findings)


class ScanReport:
    @staticmethod
    def json(facts: ScanFacts) -> str:
        return json.dumps(facts.to_json(), sort_keys=True)

    @staticmethod
    def text(facts: ScanFacts) -> str:
        lines = [f"Scan {facts.scan_id}: {facts.scan_state} ({facts.classification})",
                 f"Requested: {', '.join(facts.requested.specs)}",
                 f"Coverage: {facts.coverage}",
                 f"Elapsed seconds: {facts.elapsed_s if facts.elapsed_s is not None else 'unknown'}"]
        lines.extend(f"{host.key}: {host.outcome} ({host.origin}); "
                     f"elapsed={host.elapsed_s if host.elapsed_s is not None else 'unknown'}; "
                     f"uncertainty={'; '.join(host.uncertainty)}" for host in facts.hosts)
        return "\n".join(lines) + "\n"

    @staticmethod
    def csv(facts: ScanFacts) -> str:
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(("host", "outcome", "origin", "elapsed_s", "uncertainty", "protocol", "port", "state", "service", "version"))
        for host in facts.hosts:
            for port in host.ports or (None,):
                values = (host.key, host.outcome, host.origin, host.elapsed_s if host.elapsed_s is not None else "",
                          "; ".join(host.uncertainty), port.protocol if port else "",
                          port.number if port else "", port.state if port else "",
                          port.service if port else "", port.version if port else "")
                writer.writerow((f"'{value}" if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r", "\n")) else value
                                 for value in values))
        return output.getvalue()

    @staticmethod
    def cc_xml(facts: ScanFacts) -> str:
        root = ET.Element("cc_scan_facts", {"format": "1", "scan_id": facts.scan_id,
                                            "state": facts.scan_state,
                                            "classification": facts.classification,
                                            "elapsed_s": "" if facts.elapsed_s is None else str(facts.elapsed_s)})
        ET.SubElement(root, "coverage", {key: str(value) for key, value in facts.coverage.items()})
        scope = ET.SubElement(root, "requested")
        for spec in facts.requested.specs:
            ET.SubElement(scope, "target").text = spec
        for host in facts.hosts:
            node = ET.SubElement(root, "host", {"key": host.key, "outcome": host.outcome,
                                                 "origin": host.origin,
                                                 "elapsed_s": "" if host.elapsed_s is None else str(host.elapsed_s)})
            for note in host.uncertainty:
                ET.SubElement(node, "uncertainty").text = note
            for port in host.ports:
                ET.SubElement(node, "port", {"protocol": port.protocol, "number": str(port.number),
                                              "state": port.state, "service": port.service,
                                              "version": port.version})
        return ET.tostring(root, encoding="unicode")
