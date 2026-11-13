"""Everything Recon has kept, as one view: the hosts of every scan, the sightings of every
radio survey, and a link where a host and a sighting carry the same hardware address.

A host is the same host in two scans when it has the same identity: its first IP address, else
its hardware address, else its first name. The view shows it as its newest scan found it. Ports
of different scans are not mixed: two scans may have looked at different ports at different
times, and a union would describe a host that no scan ever saw.

The link is an inference. Two records with one hardware address are probably one device. An
address can also be random, shared or copied, so the link is marked and nothing is merged.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from .model import Host, Scan
from .radio_model import Sighting, merged


@dataclass
class KnownHost:
    key: str
    host: Host                     # as the newest scan that found it has it
    #: The scans it was found in, newest first.
    scans: list[str] = field(default_factory=list)
    first_seen: str | None = None  # when the oldest of those scans started
    last_seen: str | None = None
    #: Every hardware address any of those scans gave it, lower case.
    macs: list[str] = field(default_factory=list)


@dataclass
class KnownSighting:
    sighting: Sighting             # merged over the surveys it was in
    scans: list[str] = field(default_factory=list)


@dataclass
class Link:
    host: str                      # the host's key
    kind: str                      # the sighting's kind and address
    address: str
    by: str = "mac"


@dataclass
class Inventory:
    hosts: list[KnownHost] = field(default_factory=list)
    sightings: list[KnownSighting] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)


def _macs(host: Host) -> list[str]:
    return [address.addr.lower() for address in host.addresses
            if address.type == "mac" and address.addr]


def build(kept: Iterable[tuple[Scan, list[Sighting]]]) -> Inventory:
    """The inventory of *kept*: each scan with its hosts, and the sightings of its survey.

    A host with no identity (no address and no name) cannot be told from another and is left
    out. The order of *kept* does not matter: scans are taken by their IDs, which sort by the
    time they started.
    """
    hosts: dict[str, KnownHost] = {}
    sightings: dict[tuple[str, str, str], KnownSighting] = {}
    for scan, seen in sorted(kept, key=lambda pair: pair[0].id, reverse=True):
        for host in scan.hosts:
            if not host.key:
                continue
            known = hosts.setdefault(host.key, KnownHost(host.key, host, last_seen=scan.started_at))
            known.scans.append(scan.id)
            known.first_seen = scan.started_at
            known.macs += [mac for mac in _macs(host) if mac not in known.macs]
        for one in seen:
            known_sighting = sightings.get(one.key)
            if known_sighting is None:
                sightings[one.key] = KnownSighting(one, [scan.id])
            else:
                known_sighting.sighting = merged(known_sighting.sighting, one)
                known_sighting.scans.append(scan.id)
    links = [Link(known.key, seen.sighting.kind, seen.sighting.address)
             for known in hosts.values() for seen in sightings.values()
             if seen.sighting.address and seen.sighting.address in known.macs]
    return Inventory(list(hosts.values()), list(sightings.values()), links)
