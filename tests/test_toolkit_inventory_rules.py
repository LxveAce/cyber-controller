"""Policy checks use saved facts and never execute a rule or probe a host."""

import socket
import subprocess

import pytest

from src.core.recon.targets import parse_targets
from src.core.toolkit.inventory_rules import InventoryRules, Rule
from src.core.toolkit.scan_facts import HostFact, PortFact, ScanClock


def test_generated_hosts_have_compliant_changed_and_unknown_results(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Offline policy attempted external work")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    names = tuple(f"192.0.2.{n}" for n in range(10, 14))
    facts = ScanClock.replay(parse_targets(" ".join(names)), (
        HostFact(names[0], "observed", "imported", (PortFact("tcp", 443, "open", "https", "1.2"),)),
        HostFact(names[1], "observed", "observed", (PortFact("tcp", 443, "open", "https", "2.0"),)),
        HostFact(names[2], "timed_out", "unknown", uncertainty=("Deadline",)),
    ), scan_id="saved", cancelled=True)
    policy = InventoryRules((
        Rule("service", "expected_service", names[0], "tcp", 443, ("https",)),
        Rule("version", "approved_version", names[1], "tcp", 443, ("1.2", "1.3")),
        Rule("timeout", "evidence_present", names[2], "tcp", 443),
        Rule("unfinished", "expected_service", names[3], "tcp", 443, ("https",)),
    ))
    found = policy.check(facts)
    assert tuple(row.status for row in found) == ("compliant", "changed", "unknown", "unknown")
    assert tuple(row.origin for row in found) == ("imported", "observed", "unknown", "unknown")
    assert found[2].uncertainty == ("Deadline",)
    assert all(row.source == "saved" for row in found)


def test_observed_absence_is_unknown_and_closed_is_changed():
    names = ("192.0.2.20", "192.0.2.21", "192.0.2.22")
    facts = ScanClock.replay(parse_targets(" ".join(names)), (
        HostFact(names[0], "observed", "observed"),
        HostFact(names[1], "observed", "observed", (PortFact("tcp", 80, "closed"),)),
        HostFact(names[2], "observed", "observed", (PortFact("tcp", 80, "open", "http"),)),
    ))
    policy = InventoryRules(tuple(Rule(str(i), "expected_service", name, "tcp", 80, ("http",))
                                  for i, name in enumerate(names)))
    assert tuple(row.status for row in policy.check(facts)) == ("unknown", "changed", "compliant")
    version = InventoryRules((Rule("v", "approved_version", names[2], "tcp", 80, ("1.0",)),))
    assert version.check(facts)[0].status == "unknown"


@pytest.mark.parametrize("extra", [
    {"execute": "python"}, {"script": "print(1)"}, {"include": "https://example.invalid/rules"},
])
def test_executable_rules_and_external_references_are_rejected(extra):
    row = {"name": "web", "kind": "expected_service", "host": "192.0.2.10",
           "protocol": "tcp", "port": 443, "values": ["https"]}
    with pytest.raises(ValueError):
        InventoryRules.from_json({"format": 1, "rules": [row | extra]})


def test_policy_vocabulary_rejects_expressions_and_urls():
    row = {"name": "web", "kind": "expected_service", "host": "192.0.2.10",
           "protocol": "tcp", "port": 443, "values": ["https"]}
    for change in ({"kind": "python"}, {"host": "https://example.invalid"},
                   {"host": "file:rules"}, {"values": ["$(whoami)"]},
                   {"values": ["https://example.invalid"]}, {"kind": ["expected_service"]}):
        with pytest.raises(ValueError):
            InventoryRules.from_json({"format": 1, "rules": [row | change]})
