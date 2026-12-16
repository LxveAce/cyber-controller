import csv
import io
import json
from xml.etree import ElementTree as ET

import pytest

from src.core.recon.model import Address, Host, Port, Scan, Service
from src.core.recon.targets import parse_targets
from src.core.toolkit.scan_facts import (
    ExpectedService, HostFact, InventoryRules, PortFact, ScanClock,
    ScanFacts, ScanLedger, ScanReport,
)


def test_two_simulated_hosts_survive_json_with_distinct_port_states():
    requested = parse_targets("192.0.2.10 192.0.2.11")
    facts = ScanClock.replay(requested, (
        HostFact("192.0.2.10", "observed", "observed",
                 (PortFact("tcp", 443, "open", "https", "1.2"),), 0.5),
        HostFact("192.0.2.11", "observed", "observed",
                 (PortFact("tcp", 443, "closed"),), 0.7),
    ), elapsed_s=1.2)
    restored = ScanFacts.from_json(json.loads(ScanReport.json(facts)))
    assert restored == facts
    assert restored.hosts[0].ports[0].state == "open"
    assert restored.hosts[1].ports[0].state == "closed"
    assert restored.coverage == {"cancelled": 0, "observed": 2, "timed_out": 0, "unobserved": 0}
    assert InventoryRules.check(restored, (
        ExpectedService("192.0.2.10", "tcp", 443, "https", "1.2"),
        ExpectedService("192.0.2.11", "tcp", 443, "https"),
    )) == ("192.0.2.11:443: expected open service not observed",)
    assert list(csv.DictReader(io.StringIO(ScanReport.csv(restored))))[1]["state"] == "closed"
    assert ET.fromstring(ScanReport.cc_xml(restored)).findall("host")[1].find("port").get("state") == "closed"


def test_unfinished_outcomes_remain_distinct():
    requested = parse_targets("192.0.2.10 192.0.2.11 192.0.2.12")
    facts = ScanClock.replay(requested, (
        HostFact("192.0.2.10", "timed_out", "unknown", uncertainty=("Deadline",)),
        HostFact("192.0.2.11", "cancelled", "unknown", uncertainty=("Stopped",)),
    ), cancelled=True, elapsed_s=3)
    assert tuple(host.outcome for host in facts.hosts) == ("timed_out", "cancelled", "unobserved")
    assert ScanFacts.from_json(json.loads(ScanReport.json(facts))) == facts
    assert ScanLedger.by_origin(facts)["unknown"] == requested.specs
    assert "192.0.2.12: service not observed" in InventoryRules.check(
        facts, (ExpectedService("192.0.2.12", "tcp", 80, "http"),))


def test_saved_scan_is_composed_without_running_or_resolving(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Network or process use is forbidden")

    monkeypatch.setattr("socket.getaddrinfo", forbidden)
    scan = Scan(id="saved", command="--script vuln", state="cancelled", elapsed_s=2,
                hosts=[Host(addresses=[Address("192.0.2.10", "ipv4")],
                            ports=[Port("tcp", 22, "open", service=Service(name="ssh", version="9"))])])
    facts = ScanFacts.from_scan(scan, parse_targets("192.0.2.10 192.0.2.11"))
    assert facts.classification == "intrusive"
    assert ScanLedger.by_origin(facts)["imported"] == ("192.0.2.10",)
    assert facts.hosts[0].ports[0].version == "9"
    assert facts.coverage["unobserved"] == 1
    assert ET.fromstring(ScanReport.cc_xml(facts)).find("coverage").get("unobserved") == "1"
    scan.hosts[0].ports.append(Port("tcp", None, ""))
    partial = ScanFacts.from_scan(scan, parse_targets("192.0.2.10"))
    assert len(partial.hosts[0].ports) == 1
    assert "A port without a usable identity was omitted" in partial.hosts[0].uncertainty


def test_execution_requests_and_invalid_facts_are_rejected():
    facts = ScanClock.replay(parse_targets("192.0.2.10"), ())
    payload = facts.to_json()
    payload["execute"] = "nmap"
    with pytest.raises(ValueError, match="execution request"):
        ScanFacts.from_json(payload)
    with pytest.raises(ValueError):
        ScanClock.replay(parse_targets("192.0.2.10"),
                         (HostFact("192.0.2.11", "observed", "observed"),))
    with pytest.raises(ValueError):
        HostFact("192.0.2.10", "timed_out", "unknown", (PortFact("tcp", 80, "open"),))
