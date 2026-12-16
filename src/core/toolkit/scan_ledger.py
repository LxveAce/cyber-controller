"""Offline reconciliation of saved discovery and scan evidence."""

from __future__ import annotations

import csv
import io
import json
from dataclasses import asdict, dataclass
from xml.etree import ElementTree as ET

from src.core.recon.model import Scan, scan_from_json
from src.core.recon.nmap_xml import parse_nmap_xml
from src.core.recon.nmap_command import parse_command
from src.core.toolkit.scan_facts import ScanFacts


@dataclass(frozen=True)
class Claim:
    source: str
    time: str | None
    host: str
    subject: str
    value: str
    origin: str


@dataclass(frozen=True)
class Coverage:
    source: str
    time: str | None
    host: str
    state: str
    detail: str


@dataclass(frozen=True)
class Assessment:
    host: str
    subject: str
    status: str
    claims: tuple[Claim, ...]
    coverage: tuple[Coverage, ...]


@dataclass(frozen=True)
class ExpectedService:
    host: str
    protocol: str
    port: int
    service: str
    version: str = ""

    def __post_init__(self):
        if self.protocol not in {"tcp", "udp"} or type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ValueError("Invalid expected port.")


def _safe_csv(value: object) -> object:
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r", "\n")):
        return "'" + value
    return value


class ScanLedger:
    """A set of attributed claims; adding a run never overwrites another run."""

    def __init__(self):
        self._claims: list[Claim] = []
        self._coverage: list[Coverage] = []
        self._sources: set[str] = set()

    @property
    def claims(self) -> tuple[Claim, ...]:
        return tuple(self._claims)

    @property
    def coverage(self) -> tuple[Coverage, ...]:
        return tuple(self._coverage)

    def add_xml(self, source: str, data: bytes, *, requested: tuple[str, ...] = ()) -> None:
        self.add_scan(source, parse_nmap_xml(data), requested=requested, origin="imported")

    def add_native_json(self, source: str, data: dict, *, requested: tuple[str, ...] = ()) -> None:
        self.add_scan(source, scan_from_json(data), requested=requested, origin="observed")

    def add_facts(self, source: str, facts: ScanFacts) -> None:
        if not source or source in self._sources:
            raise ValueError("Each evidence source needs a unique name.")
        claims = []
        coverage = []
        for host in facts.hosts:
            coverage.append(Coverage(source, None, host.key, host.outcome,
                                     f"Run {facts.scan_state}; " + "; ".join(host.uncertainty)))
            if host.outcome != "observed":
                continue
            for port in host.ports:
                prefix = f"{port.protocol}/{port.number}"
                for suffix, value in (("state", port.state), ("service", port.service),
                                      ("version", port.version)):
                    if value:
                        claims.append(Claim(source, None, host.key, prefix + ":" + suffix,
                                            value, host.origin))
        self._claims.extend(claims)
        self._coverage.extend(coverage)
        self._sources.add(source)

    def add_scan(self, source: str, scan: Scan, *, requested: tuple[str, ...] = (),
                 origin: str = "imported") -> None:
        if not source or source in self._sources or origin not in {"observed", "imported"}:
            raise ValueError("Each evidence source needs a unique name and valid origin.")
        if type(requested) is not tuple or any(type(host) is not str or not host for host in requested):
            raise ValueError("Requested hosts must be explicit names.")
        time = scan.started_at
        claims: list[Claim] = []
        coverage: list[Coverage] = []
        seen: set[str] = set()

        def add(host: str, subject: str, value: object) -> None:
            if value is not None and str(value):
                claims.append(Claim(source, time, host, subject, str(value), origin))

        for host in scan.hosts:
            key = host.key
            if not key:
                continue
            seen.add(key)
            coverage.append(Coverage(source, time, key, "recorded",
                                     f"Host {host.status}; run {scan.state}"))
            add(key, "discovery", host.status)
            for match in host.os_matches:
                add(key, "os_hint", match.name)
            for script in host.scripts:
                add(key, f"host_script:{script.id}", script.output)
            for port in host.ports:
                if port.protocol not in {"tcp", "udp"} or type(port.port) is not int or not 1 <= port.port <= 65535:
                    continue
                prefix = f"{port.protocol}/{port.port}"
                add(key, prefix + ":state", port.state)
                if port.service:
                    add(key, prefix + ":service", port.service.name)
                    add(key, prefix + ":version", port.service.version)
                    add(key, prefix + ":os_hint", port.service.ostype)
                for script in port.scripts:
                    add(key, prefix + f":script:{script.id}", script.output)
        for key in requested:
            if key not in seen:
                coverage.append(Coverage(source, time, key, "unknown", f"No host record; run {scan.state}"))
        if scan.command:
            try:
                classification = parse_command(scan.command).level
            except ValueError:
                classification = "unknown"
            add("", "classification", classification)
        self._claims.extend(claims)
        self._coverage.extend(coverage)
        self._sources.add(source)

    def assess(self, host: str, subject: str) -> Assessment:
        claims = tuple(c for c in self._claims if c.host == host and c.subject == subject)
        coverage = tuple(c for c in self._coverage if c.host == host)
        values = {c.value for c in claims}
        status = "unknown" if not values else "conflict" if len(values) > 1 else "reported"
        return Assessment(host, subject, status, claims, coverage)

    def hosts(self) -> tuple[str, ...]:
        return tuple(sorted({c.host for c in self._coverage} | {c.host for c in self._claims if c.host}))


class InventoryRules:
    @staticmethod
    def check(ledger: ScanLedger, expected: tuple[ExpectedService, ...]) -> tuple[Assessment, ...]:
        results = []
        for item in expected:
            prefix = f"{item.protocol}/{item.port}"
            for subject in (prefix + ":state", prefix + ":service", prefix + ":version"):
                if subject.endswith(":version") and not item.version:
                    continue
                assessment = ledger.assess(item.host, subject)
                wanted = "open" if subject.endswith(":state") else item.version if subject.endswith(":version") else item.service
                if assessment.status == "reported" and assessment.claims[0].value != wanted:
                    assessment = Assessment(item.host, subject, "mismatch", assessment.claims, assessment.coverage)
                results.append(assessment)
        return tuple(results)


class ScanReport:
    @staticmethod
    def json(ledger: ScanLedger) -> str:
        return json.dumps({"format": 1, "claims": [asdict(c) for c in ledger.claims],
                           "coverage": [asdict(c) for c in ledger.coverage]}, sort_keys=True)

    @staticmethod
    def text(ledger: ScanLedger) -> str:
        lines = [f"{c.source}@{c.time or 'unknown'} {c.subject}: {c.value}"
                 for c in ledger.claims if not c.host]
        for host in ledger.hosts():
            subjects = sorted({c.subject for c in ledger.claims if c.host == host})
            if not subjects:
                lines.append(f"{host}: unknown")
            for subject in subjects:
                result = ledger.assess(host, subject)
                values = "; ".join(f"{c.source}@{c.time or 'unknown'}={c.value}" for c in result.claims)
                lines.append(f"{host} {subject}: {result.status}; {values}")
        return "\n".join(lines) + ("\n" if lines else "")

    @staticmethod
    def csv(ledger: ScanLedger) -> str:
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(("source", "time", "host", "subject", "value", "origin"))
        for claim in ledger.claims:
            writer.writerow(_safe_csv(value) for value in (claim.source, claim.time or "", claim.host,
                                                           claim.subject, claim.value, claim.origin))
        return output.getvalue()

    @staticmethod
    def cc_xml(ledger: ScanLedger) -> str:
        root = ET.Element("cc_scan_ledger", {"format": "1"})
        for item in ledger.coverage:
            ET.SubElement(root, "coverage", {key: "" if value is None else str(value)
                                             for key, value in asdict(item).items()})
        for item in ledger.claims:
            node = ET.SubElement(root, "claim", {"source": item.source, "time": item.time or "",
                                                  "host": item.host, "subject": item.subject,
                                                  "origin": item.origin})
            node.text = item.value
        return ET.tostring(root, encoding="unicode")
