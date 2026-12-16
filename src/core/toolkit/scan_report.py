"""Redacted, offline comparison of an intended inventory with scan evidence.

The CC XML format is ``cc_inventory_report`` version 1. Its ``coverage`` element
holds counts by evidence state. Each ``service`` element has a report-local row
number, status, coverage, provenance, and intended service/version. The
``recorded`` attributes hold observed service/version values when available. This is a CC export,
not Nmap XML; Nmap XML remains an input to the separate scan ledger importer.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import asdict, dataclass
from xml.etree import ElementTree as ET

from src.core.toolkit.scan_ledger import ExpectedService, ScanLedger


def _csv_field(value: object) -> object:
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    if isinstance(value, str) and value.startswith(("\t", "\r", "\n")):
        return "'" + value
    return value


@dataclass(frozen=True)
class ServiceResult:
    row: int
    status: str
    coverage: str
    provenance: str
    service: str
    version: str
    recorded_service: str = ""
    recorded_version: str = ""


@dataclass(frozen=True)
class InventoryReport:
    coverage: dict[str, int]
    services: tuple[ServiceResult, ...]

    @classmethod
    def compare(cls, ledger: ScanLedger, expected: tuple[ExpectedService, ...]) -> InventoryReport:
        if not isinstance(ledger, ScanLedger) or type(expected) is not tuple or any(
                not isinstance(item, ExpectedService) for item in expected):
            raise ValueError("A ledger and intended services are required.")
        rows = []
        coverage = {"recorded": 0, "unknown": 0, "unfinished": 0}
        for number, item in enumerate(expected, 1):
            host_coverage = tuple(c for c in ledger.coverage if c.host == item.host)
            observed = any(c.state in {"recorded", "observed"} for c in host_coverage)
            unfinished = any(c.state in {"cancelled", "timed_out", "unobserved"} for c in host_coverage)
            state = "recorded" if observed else "unfinished" if unfinished else "unknown"
            coverage[state] += 1
            prefix = f"{item.protocol}/{item.port}:"
            states = ledger.assess(item.host, prefix + "state").claims
            services = ledger.assess(item.host, prefix + "service").claims
            versions = ledger.assess(item.host, prefix + "version").claims
            origins = {claim.origin for claim in (*states, *services, *versions)}
            provenance = "mixed" if len(origins) > 1 else next(iter(origins), "unknown")
            port_states = {claim.value for claim in states}
            names = {claim.value for claim in services}
            releases = {claim.value for claim in versions}
            if len(port_states) > 1 or len(names) > 1 or len(releases) > 1:
                status = "conflict"
            elif state != "recorded" or not states or port_states != {"open"} or not names:
                status = "unobserved"
            elif names != {item.service}:
                status = "changed_service"
            elif item.version and releases != {item.version}:
                status = "changed_version" if releases else "unknown_version"
            else:
                status = "match"
            rows.append(ServiceResult(number, status, state, provenance, item.service,
                                      item.version, next(iter(names), ""), next(iter(releases), "")))
        return cls(coverage, tuple(rows))

    def to_dict(self) -> dict:
        return {"format": "cc-inventory-report/1", "coverage": self.coverage,
                "services": [asdict(row) for row in self.services]}

    def json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True)

    def text(self) -> str:
        lines = ["CC inventory report, format 1", "Coverage: " + ", ".join(
            f"{key}={value}" for key, value in self.coverage.items())]
        for row in self.services:
            lines.append(f"Service {row.row}: {row.status}; coverage={row.coverage}; "
                         f"provenance={row.provenance}; intended={row.service} {row.version}; "
                         f"recorded={row.recorded_service} {row.recorded_version}")
        return "\n".join(lines) + "\n"

    def csv(self) -> str:
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        columns = tuple(ServiceResult.__dataclass_fields__)
        writer.writerow(("format", "coverage_recorded", "coverage_unknown", "coverage_unfinished", *columns))
        for row in self.services:
            writer.writerow((_csv_field("cc-inventory-report/1"), self.coverage["recorded"],
                             self.coverage["unknown"], self.coverage["unfinished"],
                             *(_csv_field(value) for value in asdict(row).values())))
        return output.getvalue()

    def cc_xml(self) -> str:
        root = ET.Element("cc_inventory_report", {"format": "1"})
        ET.SubElement(root, "coverage", {key: str(value) for key, value in self.coverage.items()})
        for row in self.services:
            ET.SubElement(root, "service", {
                "row": str(row.row), "status": row.status, "coverage": row.coverage,
                "provenance": row.provenance, "intended_service": row.service,
                "intended_version": row.version, "recorded_service": row.recorded_service,
                "recorded_version": row.recorded_version,
            })
        return ET.tostring(root, encoding="unicode")
