from __future__ import annotations

import re
from dataclasses import dataclass, field

from .registry import SERVICE_PORTS, TOP_TCP, TOP_UDP
from .timing import _PROFILES

# Port identities follow the IANA service-name registry. This order is our usage
# estimate, not measured frequency: https://www.iana.org/assignments/service-names-port-numbers/
_RANKED_TCP = TOP_TCP
_UDP_PORTS = {53: "dns", 123: "ntp", 137: "netbios", 1900: "ssdp", 5353: "mdns"}
_GREETING_PORTS = {
    21: "ftp",
    22: "ssh",
    25: "smtp",
    110: "pop3",
    143: "imap",
    587: "smtp",
    993: "imap",
    995: "pop3",
}
_TLS_PORTS = {443, 465, 636, 853, 993, 995, 8443, 8883}
_HTTP_PORTS = {80, 443, 8000, 8080, 8081, 8443}
_REGISTRY_NAMES = {port: name for name, port in reversed(SERVICE_PORTS.items())}


def port_hint(port: int, hints: dict[int, str]) -> str:
    """The service a port is expected to carry: the caller's hint, else its registered name."""
    return hints.get(port) or _GREETING_PORTS.get(port) or _REGISTRY_NAMES.get(port, "")


def parse_ports(spec: str, protocol: str = "tcp") -> tuple[int, ...]:
    if protocol not in {"tcp", "udp"}:
        raise ValueError("Protocol must be tcp or udp.")
    ranked = TOP_TCP if protocol == "tcp" else TOP_UDP
    if re.fullmatch(r"top:\d+", spec):
        count = int(spec[4:])
        if not 1 <= count <= len(ranked):
            raise ValueError(f"Top count must be 1 to {len(ranked)}.")
        return ranked[:count]
    ports: set[int] = set()
    for part in spec.split(","):
        name = part.strip().lower()
        if name in SERVICE_PORTS:
            ports.add(SERVICE_PORTS[name])
            continue
        match = re.fullmatch(r"(\d+)(?:-(\d+))?", part.strip())
        if match is None:
            raise ValueError(f"Invalid port entry: {part!r}.")
        start = int(match[1])
        end = int(match[2] or match[1])
        if not 1 <= start <= end <= 65535:
            raise ValueError("Ports must be ascending and within 1 to 65535.")
        ports.update(range(start, end + 1))
    return tuple(sorted(ports))


@dataclass(frozen=True)
class Options:
    ports: tuple[int, ...] = _RANKED_TCP[:10]
    udp_ports: tuple[int, ...] = ()
    profile: str = "polite"
    discover: bool = True
    services: bool = True
    icmp: bool = True
    service_hints: dict[int, str] = field(default_factory=dict)
    resolve_all: bool = True

    def __post_init__(self) -> None:
        if self.profile not in _PROFILES:
            raise ValueError("Unknown timing profile.")
        if any(not 1 <= port <= 65535 for port in self.ports):
            raise ValueError("TCP ports must be within 1 to 65535.")
        if any(not 1 <= port <= 65535 for port in self.udp_ports):
            raise ValueError("UDP ports must be within 1 to 65535.")
