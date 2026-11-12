from __future__ import annotations

from dataclasses import dataclass, field

from .model import Host, Port, Scan


@dataclass
class PortDiff:
    old: Port
    new: Port


@dataclass
class HostDiff:
    key: str
    old: Host
    new: Host
    status_changed: bool = False
    ports_added: list[Port] = field(default_factory=list)
    ports_removed: list[Port] = field(default_factory=list)
    ports_changed: list[PortDiff] = field(default_factory=list)
    hostnames_changed: bool = False
    os_changed: bool = False


@dataclass
class ScanDiff:
    hosts_added: list[Host] = field(default_factory=list)
    hosts_removed: list[Host] = field(default_factory=list)
    hosts_changed: list[HostDiff] = field(default_factory=list)
    unchanged_hosts: int = 0


def _service(port: Port):
    service = port.service
    return (service.name, service.product, service.version) if service else None


def _best_os(host: Host):
    return max(host.os_matches, key=lambda match: match.accuracy
               if match.accuracy is not None else -1, default=None)


def _compare_host(old: Host, new: Host) -> HostDiff:
    change = HostDiff(new.key, old, new, status_changed=old.status != new.status)
    old_ports = {(port.protocol, port.port): port for port in old.ports}
    new_ports = {(port.protocol, port.port): port for port in new.ports}
    change.ports_added = [port for key, port in new_ports.items() if key not in old_ports]
    change.ports_removed = [port for key, port in old_ports.items() if key not in new_ports]
    change.ports_changed = [PortDiff(old_ports[key], port) for key, port in new_ports.items()
                            if key in old_ports and (
                                old_ports[key].state != port.state
                                or _service(old_ports[key]) != _service(port)
                            )]
    change.hostnames_changed = sorted((name.name, name.type) for name in old.hostnames) != sorted(
        (name.name, name.type) for name in new.hostnames
    )
    change.os_changed = _best_os(old) != _best_os(new)
    return change


def compare_scans(old: Scan, new: Scan) -> ScanDiff:
    old_hosts = {host.key: host for host in old.hosts if host.key}
    new_hosts = {host.key: host for host in new.hosts if host.key}
    diff = ScanDiff(
        hosts_added=[host for host in new.hosts if not host.key or host.key not in old_hosts],
        hosts_removed=[host for host in old.hosts if not host.key or host.key not in new_hosts],
    )
    for key, host in new_hosts.items():
        if key not in old_hosts:
            continue
        change = _compare_host(old_hosts[key], host)
        if any((change.status_changed, change.ports_added, change.ports_removed,
                change.ports_changed, change.hostnames_changed, change.os_changed)):
            diff.hosts_changed.append(change)
        else:
            diff.unchanged_hosts += 1
    return diff
