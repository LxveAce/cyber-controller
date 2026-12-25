from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import time
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Callable

from src.core import safety
from src.core.recon.model import Address, Host, Hostname, Scan, Script, new_scan_id
from src.core.recon.neighbours import read_neighbours
from src.security.audit_trail import note

from .discovery import _icmp
from .ports import _UDP_PORTS as _UDP_PORTS
from .ports import Options
from .ports import parse_ports as parse_ports
from .probes import _tcp, _udp
from .scope import Scope
from .scope import classify_address as classify_address
from .scope import parse_scope as parse_scope
from .timing import _PROFILES, AdaptiveTimeout, Control, Progress, _Rate, preview

# A port in one of these states answered, which proves its host is up.
_ANSWERED = {"open", "closed"}
# Silence does not prove a host is down: a host behind a filter is silent too.
_SILENT_REASON = "no response, seems down"


class _NeighbourTable:
    """The system neighbour table, read again when a host's probes ended after the last read.

    A host the computer has never talked to has no entry until a probe reaches it."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._read_at = float("-inf")
        self._entries: dict[str, str] = {}

    async def lookup(self, address: str, probed_at: float) -> str:
        async with self._lock:
            if self._read_at < probed_at:
                self._read_at = asyncio.get_running_loop().time()
                self._entries = await asyncio.to_thread(read_neighbours)
            return self._entries.get(address, "")


async def scan(
    scope: Scope,
    options: Options,
    *,
    started_by: str,
    authorized: bool = False,
    on_event: Callable[[dict], None] | None = None,
    control: Control | None = None,
    on_record: Callable[[dict], None] | None = None,
    on_host: Callable[[Host], None] | None = None,
    previous: Scan | None = None,
) -> Scan:
    if not started_by.strip():
        raise ValueError("The scan starter must be identified.")
    if (
        scope.needs_consent
        and safety.confirmation_required(safety.LAB_ONLY, None)
        and not authorized
    ):
        raise PermissionError(
            "Confirm authorization for addresses outside private and loopback ranges."
        )
    control = control or Control()
    scope_key = hashlib.sha256(
        json.dumps(
            {
                "targets": scope.targets,
                "exclusions": scope.exclusions,
                "addresses": scope.addresses,
                "options": asdict(options),
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()
    if previous is not None:
        if (
            previous.engine != "netscan"
            or previous.state not in {"cancelled", "interrupted", "failed"}
            or f"Resume key: {scope_key}" not in previous.warnings
        ):
            raise ValueError("Saved scan scope or options do not match the requested scan.")
    parallel, per_second, timeout, retries = _PROFILES[options.profile]
    started = datetime.now(timezone.utc)
    result = Scan(
        id=new_scan_id(started, secrets.token_bytes(2)),
        engine="netscan",
        label="Active inventory scan",
        command=preview(scope, options, started_by),
        targets=list(scope.targets),
        started_at=started.isoformat(),
        scanner="native",
    )
    finished_hosts = (
        {host.key: host for host in previous.hosts if host.ended_at is not None} if previous else {}
    )
    result.hosts.extend(
        host for address in scope.addresses if (host := finished_hosts.get(address)) is not None
    )
    result.warnings.append(f"Scope exclusions: {', '.join(scope.exclusions) or 'none'}")
    result.warnings.append(f"Resume key: {scope_key}")
    result.warnings.append(
        f"Started by: {started_by}; danger: {safety.LAB_ONLY}; "
        f"address classes: {json.dumps(scope.classes, sort_keys=True)}"
    )
    neighbours = _NeighbourTable()
    rate = _Rate(per_second)
    adaptive = AdaptiveTimeout(timeout)
    sem = asyncio.Semaphore(parallel)
    total = len(scope.addresses) * (len(options.ports) + len(options.udp_ports))
    completed = sum(len(host.ports) for host in result.hosts)

    def emit(kind: str, address: str = "", port: int | None = None, detail: str = "") -> None:
        if on_event:
            on_event(asdict(Progress(kind, address, port, completed, total, detail)))

    async def host_scan(address: str) -> Host:
        nonlocal completed
        await control.checkpoint()
        host = Host(addresses=[Address(addr=address, type="ipv6" if ":" in address else "ipv4")])
        for resolved in scope.resolutions.values():
            if address in resolved["addresses"]:
                host.hostnames.append(Hostname(name=str(resolved["name"]), type="user"))
                host.scripts.append(
                    Script(
                        id="netscan-resolution",
                        output="system resolver",
                        data={"resolved_at": resolved["resolved_at"], "address": address},
                    )
                )
        host.started_at = int(time.time())
        learned = []
        if options.discover:
            if options.icmp and await _icmp(address, timeout):
                learned.append("icmp-echo")
            for port in (80, 443, 22):
                async with sem:
                    finding = await _tcp(
                        address,
                        port,
                        Options(services=False),
                        rate,
                        control,
                        adaptive.current,
                        0,
                        adaptive.observe,
                    )
                if finding.state == "open":
                    learned.append(f"tcp-connect:{port}")
                    break
                if finding.state == "closed":
                    learned.append(f"tcp-refused:{port}")
                    break

        async def check(protocol: str, port: int) -> None:
            nonlocal completed
            async with sem:
                await control.checkpoint()
                finding = (
                    await _tcp(
                        address,
                        port,
                        options,
                        rate,
                        control,
                        adaptive.current,
                        retries,
                        adaptive.observe,
                    )
                    if protocol == "tcp"
                    else await _udp(address, port, rate, control, adaptive.current)
                )
            host.ports.append(finding)
            if finding.state == "open" and protocol == "tcp":
                learned.append(f"tcp-connect:{port}")
            completed += 1
            emit("port", address, port, finding.state)

        tasks = [asyncio.create_task(check("tcp", port)) for port in options.ports]
        tasks += [asyncio.create_task(check("udp", port)) for port in options.udp_ports]
        try:
            await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        host.ports.sort(key=lambda item: (item.protocol, item.port or 0))
        if options.discover:
            mac = await neighbours.lookup(address, asyncio.get_running_loop().time())
            if mac:
                learned.append("neighbour-table")
                host.addresses.append(Address(addr=mac, type="mac"))
        answered = next((port for port in host.ports if port.state in _ANSWERED), None)
        if answered is not None and not learned:
            learned.append(f"{answered.protocol}-{answered.reason}:{answered.port}")
        if learned:
            host.status, host.reason = "up", ",".join(dict.fromkeys(learned))
        elif options.discover:
            host.status, host.reason = "down", _SILENT_REASON
        else:
            host.status, host.reason = "unknown", "no-response"
        host.ended_at = int(time.time())
        emit("host", address, detail=host.status)
        if on_host:
            on_host(host)
        return host

    emit("started", detail=result.command)
    host_slots = asyncio.Semaphore(parallel)

    async def bounded_host(address: str) -> Host:
        async with host_slots:
            return await host_scan(address)

    jobs = [
        asyncio.create_task(bounded_host(address))
        for address in scope.addresses
        if address not in finished_hosts
    ]
    cancel_job = asyncio.create_task(control.wait_cancelled())

    def collect() -> None:
        known = {host.key for host in result.hosts}
        for job in jobs:
            if job.done() and not job.cancelled() and job.exception() is None:
                host = job.result()
                if host.key not in known:
                    result.hosts.append(host)
                    known.add(host.key)

    try:
        remaining = set(jobs)
        while remaining:
            done, remaining = await asyncio.wait(
                remaining | {cancel_job}, return_when=asyncio.FIRST_COMPLETED
            )
            remaining.discard(cancel_job)
            collect()
            if cancel_job in done:
                raise asyncio.CancelledError
        result.state = "done"
    except asyncio.CancelledError:
        result.state = "cancelled"
        collect()
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
    except Exception as exc:
        result.state = "failed"
        result.message = str(exc)
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
    finally:
        collect()
        cancel_job.cancel()
        await asyncio.gather(cancel_job, return_exceptions=True)
        finished = datetime.now(timezone.utc)
        result.finished_at = finished.isoformat()
        result.elapsed_s = (finished - started).total_seconds()
        result.hosts_total = len(result.hosts)
        result.hosts_up = sum(host.status == "up" for host in result.hosts)
        result.hosts_down = sum(host.status == "down" for host in result.hosts)
        if result.hosts_down:
            result.warnings.append(
                f"{result.hosts_down} host(s) gave no response and seem down; "
                "a host behind a firewall is silent too."
            )
        record = {
            "kind": "netscan",
            "scope": asdict(scope),
            "options": asdict(options),
            "started_by": started_by,
            "started_at": result.started_at,
            "finished_at": result.finished_at,
            "state": result.state,
            "hosts": result.hosts_total,
            "ports": completed,
        }
        note("recon_netscan_complete", record)
        if on_record is not None:
            on_record(record)
        emit("finished", detail=result.state)
    return result
