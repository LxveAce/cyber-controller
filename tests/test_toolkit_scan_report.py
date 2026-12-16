import csv
import io
import json
from xml.etree import ElementTree as ET

from src.core.recon.targets import parse_targets
from src.core.toolkit.scan_facts import HostFact, PortFact, ScanClock
from src.core.toolkit.scan_ledger import ExpectedService, ScanLedger
from src.core.toolkit.scan_report import InventoryReport


def test_two_generated_inventories_agree_in_all_four_redacted_formats():
    intended = (
        ExpectedService("192.0.2.10", "tcp", 443, "=web", "1"),
        ExpectedService("192.0.2.11", "udp", 53, "domain", "2"),
    )
    recorded = ScanClock.replay(parse_targets("192.0.2.10 192.0.2.11"), (
        HostFact("192.0.2.10", "observed", "imported",
                 (PortFact("tcp", 443, "open", "=web", "2"),)),
    ), cancelled=True)
    ledger = ScanLedger()
    ledger.add_facts("private-source-identifier", recorded)
    report = InventoryReport.compare(ledger, intended)

    payload = json.loads(report.json())
    csv_rows = list(csv.DictReader(io.StringIO(report.csv())))
    root = ET.fromstring(report.cc_xml())
    xml_rows = root.findall("service")
    assert [row["status"] for row in payload["services"]] == [
        row["status"] for row in csv_rows] == [
        row.get("status") for row in xml_rows] == ["changed_version", "unobserved"]
    assert [row["provenance"] for row in payload["services"]] == [
        row["provenance"] for row in csv_rows] == [
        row.get("provenance") for row in xml_rows] == ["imported", "unknown"]
    assert payload["coverage"] == {"recorded": 1, "unknown": 0, "unfinished": 1}
    assert {key: int(value) for key, value in root.find("coverage").attrib.items()} == payload["coverage"]
    assert "Service 1: changed_version" in report.text()
    assert "Service 2: unobserved" in report.text()
    assert csv_rows[0]["service"] == "'=web"
    for output in (report.text(), report.json(), report.csv(), report.cc_xml()):
        assert "192.0.2." not in output
        assert "private-source-identifier" not in output
        assert "--script" not in output
    assert root.tag == "cc_inventory_report"


def test_recorded_closed_service_is_unobserved_and_conflicts_stay_visible():
    scope = parse_targets("192.0.2.20")
    one = ScanClock.replay(scope, (HostFact("192.0.2.20", "observed", "observed",
                                       (PortFact("tcp", 80, "closed", "http"),)),))
    ledger = ScanLedger()
    ledger.add_facts("first", one)
    expected = (ExpectedService("192.0.2.20", "tcp", 80, "http"),)
    assert InventoryReport.compare(ledger, expected).services[0].status == "unobserved"
    two = ScanClock.replay(scope, (HostFact("192.0.2.20", "observed", "imported",
                                       (PortFact("tcp", 80, "open", "http"),)),))
    ledger.add_facts("second", two)
    result = InventoryReport.compare(ledger, expected).services[0]
    assert (result.status, result.provenance) == ("conflict", "mixed")
