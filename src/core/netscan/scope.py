from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from dataclasses import dataclass, field
from datetime import datetime, timezone

from src.core.recon.targets import expand, parse_targets

_MAX_TARGETS = 4096
_PRIVATE = tuple(
    ipaddress.ip_network(value)
    for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)


def address_key(value: str) -> tuple[int, int]:
    """The host an address names, whatever its spelling.

    ``::1`` and ``0:0:0:0:0:0:0:1`` are one host, and so are ``::ffff:10.0.0.1`` and
    ``10.0.0.1``. A zone is left out, so an exclusion without one covers every zone.
    """
    address = ipaddress.ip_address(value)
    if address.version == 6 and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.version, int(address)


def classify_address(value: str) -> str:
    address = ipaddress.ip_address(value)
    if address.is_loopback:
        return "loopback"
    if address.is_link_local:
        return "link-local"
    if any(address in network for network in _PRIVATE if address.version == network.version):
        return "private"
    return "public"


@dataclass(frozen=True)
class Scope:
    targets: tuple[str, ...]
    exclusions: tuple[str, ...] = ()
    addresses: tuple[str, ...] = ()
    classes: dict[str, str] = field(default_factory=dict)
    resolutions: dict[str, dict[str, object]] = field(default_factory=dict)

    @property
    def needs_consent(self) -> bool:
        return any(
            classify_address(address) not in {"loopback", "private"} for address in self.addresses
        )


async def _resolve(spec: str, resolve_all: bool) -> tuple[tuple[str, ...], dict | None]:
    try:
        ipaddress.ip_address(spec)
        return (spec,), None
    except ValueError:
        pass
    if ":" in spec and "-" in spec and "/" not in spec:
        low_text, high_text = spec.split("-", 1)
        low, high = ipaddress.IPv6Address(low_text), ipaddress.IPv6Address(high_text)
        if low.scope_id != high.scope_id or int(high) < int(low):
            raise ValueError("IPv6 range must ascend within one zone.")
        count = int(high) - int(low) + 1
        if count > _MAX_TARGETS:
            raise ValueError("IPv6 range exceeds the target limit.")
        zone = f"%{low.scope_id}" if low.scope_id else ""
        return tuple(
            f"{ipaddress.IPv6Address(value)}{zone}" for value in range(int(low), int(high) + 1)
        ), None
    parsed = parse_targets(spec)
    if re.fullmatch(r"[A-Za-z0-9.-]+", spec) and not re.fullmatch(r"[0-9.,-]+", spec):
        try:
            ipaddress.ip_address(spec)
        except ValueError:

            def lookup():
                return socket.getaddrinfo(spec, None, type=socket.SOCK_STREAM)

            records = await asyncio.to_thread(lookup)
            addresses = tuple(
                dict.fromkeys(
                    row[4][0] for row in records if row[0] in {socket.AF_INET, socket.AF_INET6}
                )
            )
            if not addresses:
                raise ValueError(f"Could not resolve {spec!r}.")
            chosen = addresses if resolve_all else addresses[:1]
            return chosen, {
                "name": spec,
                "addresses": addresses,
                "resolved_at": datetime.now(timezone.utc).isoformat(),
            }
    if parsed.count > _MAX_TARGETS:
        raise ValueError("Target set exceeds the target limit.")
    return tuple(await asyncio.to_thread(lambda: tuple(expand(parsed)))), None


def _specs(text: str) -> tuple[str, ...]:
    return tuple(part for part in re.split(r"[\s,]+", text.strip()) if part)


async def excluded_keys(exclusions: str) -> frozenset[tuple[int, int]]:
    """The hosts *exclusions* name, as :func:`address_key` identities."""
    keys = set()
    for spec in _specs(exclusions):
        addresses, _ = await _resolve(spec, True)
        keys.update(map(address_key, addresses))
    return frozenset(keys)


async def parse_scope(targets: str, exclusions: str = "", *, resolve_all: bool = True) -> Scope:
    specs = _specs(targets)
    if not specs:
        raise ValueError("Enter at least one target.")
    included_addresses = []
    resolutions = {}
    for spec in specs:
        addresses, resolved = await _resolve(spec, resolve_all)
        included_addresses.extend(addresses)
        if resolved:
            resolutions[spec] = resolved
    excluded = await excluded_keys(exclusions)
    addresses = tuple(
        address
        for address in dict.fromkeys(str(ipaddress.ip_address(a)) for a in included_addresses)
        if address_key(address) not in excluded
    )
    if len(addresses) > _MAX_TARGETS:
        raise ValueError("Target set exceeds the target limit.")
    if not addresses:
        raise ValueError("The exclusions remove every target.")
    return Scope(
        specs,
        _specs(exclusions),
        addresses,
        {address: classify_address(address) for address in addresses},
        resolutions,
    )
