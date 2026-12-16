"""Declarative checks over saved scan facts, without discovery or execution."""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass

from src.core.toolkit.scan_facts import ScanFacts


_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*\Z")
_HOSTNAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\Z")
_KINDS = frozenset({"expected_service", "approved_version", "evidence_present"})


def _literal_host(value: object) -> bool:
    if type(value) is not str or not value:
        return False
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return bool(_HOSTNAME.fullmatch(value))


@dataclass(frozen=True)
class Rule:
    name: str
    kind: str
    host: str
    protocol: str
    port: int
    values: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if type(self.name) is not str or not _TOKEN.fullmatch(self.name):
            raise ValueError("Rule name must be a literal identifier.")
        if type(self.kind) is not str or self.kind not in _KINDS or not _literal_host(self.host):
            raise ValueError("Invalid rule kind or host reference.")
        if type(self.protocol) is not str or self.protocol not in {"tcp", "udp"} or type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ValueError("Invalid service identity.")
        if type(self.values) is not tuple or any(type(value) is not str or not _TOKEN.fullmatch(value) for value in self.values):
            raise ValueError("Rule values must be literal tokens.")
        if (self.kind == "evidence_present" and self.values) or (self.kind == "expected_service" and len(self.values) != 1) or (self.kind == "approved_version" and not self.values):
            raise ValueError("Wrong values for rule kind.")
        if len(self.values) != len(set(self.values)):
            raise ValueError("Duplicate approved value.")


@dataclass(frozen=True)
class Finding:
    rule: str
    host: str
    status: str
    source: str
    origin: str
    detail: str
    uncertainty: tuple[str, ...]


class InventoryRules:
    """A fixed policy vocabulary evaluated against a saved fact snapshot."""

    def __init__(self, rules: tuple[Rule, ...]):
        if type(rules) is not tuple or any(not isinstance(rule, Rule) for rule in rules):
            raise ValueError("Rules must be a tuple of declarations.")
        if len({rule.name for rule in rules}) != len(rules):
            raise ValueError("Rule names must be unique.")
        self.rules = rules

    @classmethod
    def from_json(cls, data: dict) -> InventoryRules:
        if type(data) is not dict or set(data) != {"format", "rules"} or type(data["format"]) is not int or data["format"] != 1 or type(data["rules"]) is not list:
            raise ValueError("Unsupported policy or external instruction.")
        rules = []
        for row in data["rules"]:
            if type(row) is not dict or set(row) != {"name", "kind", "host", "protocol", "port", "values"} or type(row["values"]) is not list:
                raise ValueError("Rule has unsupported fields or references.")
            rules.append(Rule(row["name"], row["kind"], row["host"], row["protocol"], row["port"], tuple(row["values"])))
        return cls(tuple(rules))

    def check(self, facts: ScanFacts) -> tuple[Finding, ...]:
        if not isinstance(facts, ScanFacts):
            raise TypeError("Checks require saved scan facts.")
        hosts = {host.key: host for host in facts.hosts}
        findings = []
        for rule in self.rules:
            host = hosts.get(rule.host)
            if host is None or host.outcome != "observed":
                detail = "Host evidence is missing" if host is None else f"Host result is {host.outcome}"
                findings.append(Finding(rule.name, rule.host, "unknown", facts.scan_id, "unknown", detail,
                                        () if host is None else host.uncertainty))
                continue
            ports = [port for port in host.ports if (port.protocol, port.number) == (rule.protocol, rule.port)]
            if not ports:
                findings.append(Finding(rule.name, rule.host, "unknown", facts.scan_id, host.origin,
                                        "Port evidence is missing", host.uncertainty))
                continue
            if len(ports) != 1:
                findings.append(Finding(rule.name, rule.host, "unknown", facts.scan_id, host.origin,
                                        "Conflicting port records", host.uncertainty))
                continue
            port = ports[0]
            if rule.kind == "evidence_present":
                status, detail = "compliant", "Port evidence is present"
            elif port.state == "closed":
                status, detail = "changed", "Port is closed"
            elif port.state != "open":
                status, detail = "unknown", f"Port state is {port.state}"
            elif rule.kind == "expected_service":
                status = "unknown" if not port.service else "compliant" if port.service == rule.values[0] else "changed"
                detail = "Service name is missing" if not port.service else f"Observed service: {port.service}"
            else:
                status = "unknown" if not port.version else "compliant" if port.version in rule.values else "changed"
                detail = "Version is missing" if not port.version else f"Observed version: {port.version}"
            findings.append(Finding(rule.name, rule.host, status, facts.scan_id, host.origin, detail, host.uncertainty))
        return tuple(findings)
