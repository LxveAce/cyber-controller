from __future__ import annotations

import asyncio
import json
import secrets
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from src.core import safety
from src.core.recon.model import Address, Host, Scan, new_scan_id
from src.core.recon.neighbours import read_neighbours

from .discovery import _icmp
from .ports import _UDP_PORTS as _UDP_PORTS
from .ports import Options
from .ports import parse_ports as parse_ports
from .probes import _tcp, _udp
from .scope import Scope
from .scope import classify_address as classify_address
from .scope import parse_scope as parse_scope
from .timing import _PROFILES, Control, Progress, _Rate, preview


async def scan(
    scope: Scope,
    options: Options,
    *,
    started_by: str,
    authorized: bool = False,
    on_event: Callable[[dict], None] | None = None,
    control: Control | None = None,
    activity_path: Path | None = None,
    on_record: Callable[[dict], None] | None = None,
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
    result.warnings.append(f"Scope exclusions: {', '.join(scope.exclusions) or 'none'}")
    result.warnings.append(
        f"Started by: {started_by}; danger: {safety.LAB_ONLY}; "
        f"address classes: {json.dumps(scope.classes, sort_keys=True)}"
    )
    neighbours = await asyncio.to_thread(read_neighbours) if options.discover else {}
    rate = _Rate(per_second)
    sem = asyncio.Semaphore(parallel)
    total = len(scope.addresses) * (len(options.ports) + len(options.udp_ports))
    completed = 0

    def emit(kind: str, address: str = "", port: int | None = None, detail: str = "") -> None:
        if on_event:
            on_event(asdict(Progress(kind, address, port, completed, total, detail)))

    async def host_scan(address: str) -> Host:
        nonlocal completed
        await control.checkpoint()
        host = Host(addresses=[Address(addr=address, type="ipv6" if ":" in address else "ipv4")])
        host.started_at = int(time.time())
        learned = []
        if options.discover:
            if address in neighbours:
                learned.append("neighbour-table")
                host.addresses.append(Address(addr=neighbours[address], type="mac"))
            if options.icmp and await _icmp(address, timeout):
                learned.append("icmp-echo")
            for port in (80, 443, 22):
                async with sem:
                    finding = await _tcp(
                        address, port, Options(services=False), rate, control, timeout, 0
                    )
                if finding.state == "open":
                    learned.append(f"tcp-connect:{port}")
                    break

        async def check(protocol: str, port: int) -> None:
            nonlocal completed
            async with sem:
                await control.checkpoint()
                finding = (
                    await _tcp(address, port, options, rate, control, timeout, retries)
                    if protocol == "tcp"
                    else await _udp(address, port, rate, control, timeout)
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
        host.status = (
            "up" if learned or any(port.state == "open" for port in host.ports) else "unknown"
        )
        host.reason = ",".join(dict.fromkeys(learned)) or "no-response"
        host.ended_at = int(time.time())
        emit("host", address, detail=host.status)
        return host

    emit("started", detail=result.command)
    host_slots = asyncio.Semaphore(parallel)

    async def bounded_host(address: str) -> Host:
        async with host_slots:
            return await host_scan(address)

    jobs = [asyncio.create_task(bounded_host(address)) for address in scope.addresses]
    cancel_job = asyncio.create_task(control.wait_cancelled())
    try:
        remaining = set(jobs)
        while remaining:
            done, remaining = await asyncio.wait(
                remaining | {cancel_job}, return_when=asyncio.FIRST_COMPLETED
            )
            if cancel_job in done:
                raise asyncio.CancelledError
            remaining.discard(cancel_job)
            for job in done:
                result.hosts.append(job.result())
        result.state = "done"
    except asyncio.CancelledError:
        result.state = "cancelled"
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
        cancel_job.cancel()
        await asyncio.gather(cancel_job, return_exceptions=True)
        finished = datetime.now(timezone.utc)
        result.finished_at = finished.isoformat()
        result.elapsed_s = (finished - started).total_seconds()
        result.hosts_total = len(result.hosts)
        result.hosts_up = sum(host.status == "up" for host in result.hosts)
        result.hosts_down = sum(host.status == "down" for host in result.hosts)
        emit("finished", detail=result.state)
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
        if on_record is not None:
            on_record(record)
        if activity_path is not None:
            activity_path.parent.mkdir(parents=True, exist_ok=True)
            with activity_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(record, sort_keys=True) + "\n")
    return result
