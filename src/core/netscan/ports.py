from __future__ import annotations

import re
from dataclasses import dataclass

from .timing import _PROFILES

# Port identities follow the IANA service-name registry. This order is our usage
# estimate, not measured frequency: https://www.iana.org/assignments/service-names-port-numbers/
_RANKED_TCP = (
    80,
    443,
    22,
    21,
    25,
    53,
    110,
    143,
    445,
    3389,
    8080,
    8443,
    587,
    993,
    995,
    23,
    3306,
    5432,
    6379,
    5900,
    8000,
    8081,
    139,
    389,
    636,
    1883,
    8883,
    502,
    554,
    161,
    179,
    5060,
)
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


def parse_ports(spec: str) -> tuple[int, ...]:
    if re.fullmatch(r"top:\d+", spec):
        count = int(spec[4:])
        if not 1 <= count <= len(_RANKED_TCP):
            raise ValueError(f"Top count must be 1 to {len(_RANKED_TCP)}.")
        return _RANKED_TCP[:count]
    ports: set[int] = set()
    for part in spec.split(","):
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

    def __post_init__(self) -> None:
        if self.profile not in _PROFILES:
            raise ValueError("Unknown timing profile.")
        if any(not 1 <= port <= 65535 for port in self.ports):
            raise ValueError("TCP ports must be within 1 to 65535.")
        if any(port not in _UDP_PORTS for port in self.udp_ports):
            raise ValueError("UDP probes are available only for DNS, NTP, mDNS, SSDP and NetBIOS.")
