import csv
import io
import json
from xml.etree import ElementTree as ET

import pytest

from src.core.recon.model import Address, Host, Port, Scan, Service, scan_to_json
from src.core.recon.targets import parse_targets
from src.core.toolkit.scan_facts import HostFact, PortFact, ScanClock
from src.core.toolkit.scan_ledger import ExpectedService, InventoryRules, ScanLedger, ScanReport


XML = b'''<?xml version="1.0"?>
<nmaprun scanner="nmap" start="100" args="nmap --script vuln">
<host><status state="up"/><address addr="192.0.2.10" addrtype="ipv4"/>
<ports><port protocol="tcp" portid="443"><state state="open"/>
<service name="https" version="1"/><script id="note" output="=do-not-execute"/></port></ports>
</host><runstats><finished time="105"/><hosts up="1" total="1"/></runstats></nmaprun>'''


def test_conflicting_sources_keep_claims_and_unknown_coverage(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("An offline ledger must not probe or launch a tool")

    monkeypatch.setattr("socket.getaddrinfo", forbidden)
    scan = Scan(id="native", state="interrupted", started_at="2026-12-16T00:00:00+00:00",
                hosts=[Host(status="up", addresses=[Address("192.0.2.10", "ipv4")],
                            ports=[Port("tcp", 443, "closed", service=Service(name="http", version="2"))])])
    ledger = ScanLedger()
    ledger.add_xml("xml", XML, requested=("192.0.2.10", "192.0.2.11"))
    ledger.add_native_json("native", scan_to_json(scan), requested=("192.0.2.10", "192.0.2.11"))

    state = ledger.assess("192.0.2.10", "tcp/443:state")
    assert state.status == "conflict"
    assert {(claim.source, claim.value, claim.origin) for claim in state.claims} == {
        ("xml", "open", "imported"), ("native", "closed", "observed")}
    assert ledger.assess("192.0.2.10", "tcp/443:service").status == "conflict"
    assert ledger.assess("192.0.2.11", "tcp/443:state").status == "unknown"
    assert all(row.state == "unknown" for row in ledger.assess("192.0.2.11", "discovery").coverage)
    assert ledger.assess("192.0.2.10", "classification").status == "unknown"
    assert any(c.value == "intrusive" for c in ledger.claims if c.subject == "classification")
    assert InventoryRules.check(ledger, (ExpectedService("192.0.2.10", "tcp", 443, "https", "1"),))[0].status == "conflict"

    payload = json.loads(ScanReport.json(ledger))
    assert len(payload["claims"]) == len(ledger.claims)
    assert len(payload["coverage"]) == 4
    assert "192.0.2.11: unknown" in ScanReport.text(ledger)
    assert ET.fromstring(ScanReport.cc_xml(ledger)).findall("claim")
    rows = list(csv.DictReader(io.StringIO(ScanReport.csv(ledger))))
    assert next(row for row in rows if row["subject"] == "tcp/443:script:note")["value"] == "'=do-not-execute"
    assert ledger.assess("192.0.2.10", "tcp/443:script:note").claims[0].value == "=do-not-execute"


def test_missing_port_is_unknown_and_duplicate_source_is_rejected():
    ledger = ScanLedger()
    ledger.add_scan("one", Scan(state="cancelled"), requested=("192.0.2.12",))
    assert ledger.assess("192.0.2.12", "udp/53:state").status == "unknown"
    assert all(item.status == "unknown" for item in InventoryRules.check(
        ledger, (ExpectedService("192.0.2.12", "udp", 53, "domain", "1"),)))
    with pytest.raises(ValueError):
        ledger.add_scan("one", Scan())


def test_replayed_cancellation_preserves_attempt_and_untouched_host():
    facts = ScanClock.replay(parse_targets("192.0.2.20 192.0.2.21"), (
        HostFact("192.0.2.20", "observed", "observed",
                 (PortFact("udp", 53, "open", "domain"),)),
    ), cancelled=True)
    ledger = ScanLedger()
    ledger.add_facts("replay", facts)
    assert ledger.assess("192.0.2.20", "udp/53:state").claims[0].value == "open"
    assert ledger.assess("192.0.2.21", "udp/53:state").status == "unknown"
    assert ledger.assess("192.0.2.21", "discovery").coverage[0].state == "unobserved"
