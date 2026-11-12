from copy import deepcopy

import pytest

from src.core.recon.model import Address, Host, Hostname, OsMatch, Port, Scan, Service


def baseline():
    return Scan(hosts=[Host(
        addresses=[Address("192.0.2.1", "ipv4")], status="up",
        hostnames=[Hostname("one.example.net", "PTR")],
        ports=[Port("tcp", 443, "open", service=Service("https", "Example", "1"))],
        os_matches=[OsMatch("ExampleOS", 95)],
    )])


def test_identical_and_noncompared_details():
    from src.core.recon.compare import compare_scans

    old = baseline()
    new = deepcopy(old)
    new.id = "other"
    new.hosts[0].ports[0].reason = "different reason"
    diff = compare_scans(old, new)
    assert diff.hosts_added == diff.hosts_removed == diff.hosts_changed == []
    assert diff.unchanged_hosts == 1


def test_hosts_added_removed():
    from src.core.recon.compare import compare_scans

    old = baseline()
    new = deepcopy(old)
    new.hosts[0].addresses[0].addr = "192.0.2.2"
    diff = compare_scans(old, new)
    assert diff.hosts_added == new.hosts and diff.hosts_removed == old.hosts
    assert diff.unchanged_hosts == 0


@pytest.mark.parametrize("kind", ["status", "added", "removed", "state", "service", "name", "os"])
def test_each_host_change(kind):
    from src.core.recon.compare import compare_scans

    old = baseline()
    new = deepcopy(old)
    host = new.hosts[0]
    if kind == "status":
        host.status = "down"
    elif kind == "added":
        host.ports.append(Port("udp", 443, "open|filtered"))
    elif kind == "removed":
        host.ports = []
    elif kind == "state":
        host.ports[0].state = "closed"
    elif kind == "service":
        host.ports[0].service.version = "2"
    elif kind == "name":
        host.hostnames[0].name = "two.example.net"
    elif kind == "os":
        host.os_matches.append(OsMatch("ExampleOS 2", 99))
    diff = compare_scans(old, new)
    assert diff.unchanged_hosts == 0 and len(diff.hosts_changed) == 1
    change = diff.hosts_changed[0]
    assert change.key == "192.0.2.1"
    assert change.status_changed == (kind == "status")
    assert bool(change.ports_added) == (kind == "added")
    assert bool(change.ports_removed) == (kind == "removed")
    assert bool(change.ports_changed) == (kind in {"state", "service"})
    assert change.hostnames_changed == (kind == "name")
    assert change.os_changed == (kind == "os")


def test_port_identity_includes_protocol_and_best_os_uses_accuracy():
    from src.core.recon.compare import compare_scans

    old = baseline()
    new = deepcopy(old)
    new.hosts[0].ports[0].protocol = "udp"
    new.hosts[0].os_matches.append(OsMatch("Lower guess", 30))
    change = compare_scans(old, new).hosts_changed[0]
    assert len(change.ports_added) == len(change.ports_removed) == 1
    assert not change.os_changed


def test_anonymous_hosts_never_match_or_collapse():
    from src.core.recon.compare import compare_scans

    old = Scan(hosts=[Host(status="up"), Host(status="down")])
    new = deepcopy(old)
    diff = compare_scans(old, new)
    assert diff.hosts_removed == old.hosts and diff.hosts_added == new.hosts
    assert diff.hosts_changed == [] and diff.unchanged_hosts == 0
