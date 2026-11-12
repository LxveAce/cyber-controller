from __future__ import annotations

import ipaddress
import math
import re
import socket
from dataclasses import dataclass
from itertools import product
from typing import Iterator

_LOCAL = tuple(
    ipaddress.ip_network(spec)
    for spec in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "192.0.2.0/24",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "fc00::/7",
        "fe80::/10",
        "::1/128",
        "2001:db8::/32",
    )
)
_HOSTNAME = re.compile(
    r"(?=.{1,253}\.?$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}"
    r"[A-Za-z0-9])?\.)*[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.?$"
)


class TargetError(ValueError):
    pass


@dataclass(frozen=True)
class TargetSet:
    specs: tuple[str, ...]
    count: int
    public: bool


def _invalid(spec: str) -> TargetError:
    return TargetError(f"Target '{spec}' is not a valid address or hostname.")


def _parts(text: str) -> Iterator[str]:
    text = re.sub(r"\s*,\s*", ",", text)
    for word in text.split():
        current = ""
        for part in word.split(","):
            if not part:
                raise _invalid(word)
            # A bare octet after a comma continues the last octet of an IPv4 expression.
            if (
                current
                and re.fullmatch(r"[0-9.,-]+", current)
                and re.fullmatch(r"[0-9.-]+", part)
                and (current.count(".") < 3 or "." not in part)
            ):
                current += "," + part
            else:
                if current:
                    yield current
                current = part
        yield current


def _parse(spec: str):
    if "/" in spec:
        address, _, prefix = spec.partition("/")
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as exc:
            raise _invalid(spec) from exc
        limit = ip.max_prefixlen
        if not prefix.isdecimal() or not 0 <= int(prefix) <= limit:
            raise TargetError(f"Target '{spec}' has a prefix outside 0 to {limit}.")
        if ip.version == 6 and int(prefix) < 112:
            raise TargetError(f"Target '{spec}' exceeds the built-in IPv6 limit of /112.")
        return ipaddress.ip_network(spec, strict=False)
    try:
        return ipaddress.ip_address(spec)
    except ValueError:
        pass
    if re.fullmatch(r"[0-9.,-]+", spec):
        octets = spec.split(".")
        if len(octets) != 4:
            raise _invalid(spec)
        values = []
        for octet in octets:
            selected = set()
            for segment in octet.split(","):
                if not re.fullmatch(r"\d+(?:-\d+)?", segment):
                    raise _invalid(spec)
                ends = [int(value) for value in segment.split("-")]
                low, high = ends[0], ends[-1]
                if low > high:
                    raise TargetError(f"Target '{spec}' has a reversed range.")
                if high > 255:
                    raise _invalid(spec)
                selected.update(range(low, high + 1))
            values.append(tuple(sorted(selected)))
        return tuple(values)
    if _HOSTNAME.fullmatch(spec) and not all(c.isdigit() or c == "." for c in spec):
        return spec
    raise _invalid(spec)


def _count(parsed) -> int:
    if isinstance(parsed, str):
        return 1
    if isinstance(parsed, tuple):
        return math.prod(map(len, parsed))
    if isinstance(parsed, (ipaddress.IPv4Network, ipaddress.IPv6Network)):
        skip = 2 if parsed.version == 4 and parsed.prefixlen < 31 else 0
        return parsed.num_addresses - skip
    return 1


def _public(parsed) -> bool:
    if isinstance(parsed, str):
        return True
    if isinstance(parsed, tuple):
        covered = 0
        for network in _LOCAL:
            if network.version != 4:
                continue
            low = network.network_address.packed
            high = network.broadcast_address.packed
            covered += math.prod(
                sum(low[i] <= value <= high[i] for value in octet) for i, octet in enumerate(parsed)
            )
        return covered != _count(parsed)
    if isinstance(parsed, (ipaddress.IPv4Network, ipaddress.IPv6Network)):
        first, last = int(parsed.network_address), int(parsed.broadcast_address)
        covered = sum(
            max(0, min(last, int(net.broadcast_address)) - max(first, int(net.network_address)) + 1)
            for net in _LOCAL
            if net.version == parsed.version
        )
        return covered != parsed.num_addresses
    return not any(parsed in net for net in _LOCAL if net.version == parsed.version)


def parse_targets(text: str) -> TargetSet:
    specs = tuple(_parts(text))
    if not specs:
        raise TargetError("Enter at least one target.")
    parsed = [_parse(spec) for spec in specs]
    counts = [_count(item) for item in parsed]
    count = sum(counts)
    return TargetSet(specs, count, any(_public(item) for item in parsed))


def expand(targets: TargetSet, resolve=socket.getaddrinfo, on_extra=None) -> Iterator[str]:
    for spec in targets.specs:
        parsed = _parse(spec)
        if isinstance(parsed, str):
            try:
                records = resolve(parsed, None, type=socket.SOCK_STREAM)
            except OSError as exc:
                raise TargetError(f"Could not resolve target '{spec}'.") from exc
            addresses = []
            for family, _, _, _, address in records:
                if family in (socket.AF_INET, socket.AF_INET6) and address[0] not in addresses:
                    addresses.append(address[0])
            if not addresses:
                raise TargetError(f"Could not resolve target '{spec}'.")
            selected = next((addr for addr in addresses if ":" not in addr), addresses[0])
            others = [addr for addr in addresses if addr != selected]
            if others and on_extra is not None:
                on_extra(spec, selected, others)
            yield selected
        elif isinstance(parsed, tuple):
            for octets in product(*parsed):
                yield ".".join(map(str, octets))
        elif isinstance(parsed, ipaddress.IPv4Network):
            yield from map(str, parsed.hosts())
        elif isinstance(parsed, ipaddress.IPv6Network):
            yield from map(str, parsed)
        else:
            yield str(parsed)
