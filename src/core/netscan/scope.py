from __future__ import annotations

import asyncio
import ipaddress
from dataclasses import dataclass, field

from src.core.recon.targets import expand, parse_targets

_MAX_TARGETS = 4096
_PRIVATE = tuple(ipaddress.ip_network(value) for value in
                 ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))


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

    @property
    def needs_consent(self) -> bool:
        return any(
            classify_address(address) not in {"loopback", "private"}
            for address in self.addresses
        )


async def parse_scope(targets: str, exclusions: str = "") -> Scope:
    included = parse_targets(targets)
    excluded = parse_targets(exclusions) if exclusions.strip() else None
    if included.count > _MAX_TARGETS or (excluded and excluded.count > _MAX_TARGETS):
        raise ValueError(f"A target set may contain at most {_MAX_TARGETS} addresses.")
    included_addresses = await asyncio.to_thread(lambda: tuple(dict.fromkeys(expand(included))))
    excluded_addresses = (
        set(await asyncio.to_thread(lambda: tuple(expand(excluded)))) if excluded else set()
    )
    addresses = tuple(
        address for address in included_addresses if address not in excluded_addresses
    )
    if not addresses:
        raise ValueError("The exclusions remove every target.")
    return Scope(
        included.specs,
        excluded.specs if excluded else (),
        addresses,
        {address: classify_address(address) for address in addresses},
    )
