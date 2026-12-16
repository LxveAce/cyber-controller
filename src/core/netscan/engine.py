from __future__ import annotations

import asyncio
import errno
import ipaddress
import json
import math
import re
import secrets
import socket
import ssl
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from src.core import safety
from src.core.recon.model import Address, Host, Port, Scan, Script, Service, new_scan_id
from src.core.recon.neighbours import read_neighbours
from src.core.recon.targets import expand, parse_targets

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
_PROFILES = {
    "polite": (8, 8.0, 1.5, 1),
    "normal": (32, 40.0, 1.0, 1),
    "fast": (128, 150.0, 0.5, 0),
}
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


@dataclass(frozen=True)
class Progress:
    kind: str
    address: str = ""
    port: int | None = None
    completed: int = 0
    total: int = 0
    detail: str = ""


class Control:
    def __init__(self) -> None:
        self._resume = asyncio.Event()
        self._resume.set()
        self._cancel = asyncio.Event()
        self._cancelled = False

    def pause(self) -> None:
        self._resume.clear()

    def resume(self) -> None:
        self._resume.set()

    def cancel(self) -> None:
        self._cancelled = True
        self._cancel.set()
        self._resume.set()

    async def wait_cancelled(self) -> None:
        await self._cancel.wait()

    async def checkpoint(self) -> None:
        await self._resume.wait()
        if self._cancelled:
            raise asyncio.CancelledError


def preview(scope: Scope, options: Options, started_by: str) -> str:
    parallel, rate, timeout, retries = _PROFILES[options.profile]
    return (
        f"Active inventory scan by {started_by}: {len(scope.addresses)} address(es) "
        f"[{', '.join(sorted(set(scope.classes.values())))}]; "
        f"TCP {','.join(map(str, options.ports)) or 'none'}; "
        f"UDP {','.join(map(str, options.udp_ports)) or 'none'}; "
        f"discovery={options.discover}, ICMP={options.icmp}, services={options.services}; "
        f"profile={options.profile} ({parallel} connections, {rate:g}/s, "
        f"{timeout:g}s timeout, {retries} retry); "
        f"top ports are an estimated order from registered service names; "
        f"excluded={','.join(scope.exclusions) or 'none'}; "
        f"authorization confirmation={'required' if scope.needs_consent else 'not required'}"
    )


class _Rate:
    def __init__(self, per_second: float) -> None:
        self._spacing = 1 / per_second
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def wait(self, control: Control) -> None:
        async with self._lock:
            await control.checkpoint()
            loop = asyncio.get_running_loop()
            delay = max(0.0, self._next - loop.time())
            if delay:
                await asyncio.sleep(delay)
            self._next = loop.time() + self._spacing
            await control.checkpoint()


def _evidence(kind: str, raw: bytes) -> Script:
    return Script(
        id="netscan-evidence",
        output=kind,
        data={"bytes_hex": raw[:4096].hex(), "truncated": len(raw) > 4096},
    )


def _stated_service(port: int, greeting: bytes, response: bytes) -> Service | None:
    raw = greeting or response
    text = raw.decode("latin1", "replace")
    name = ""
    if greeting.startswith(b"SSH-"):
        name = "ssh"
    elif response.startswith(b"HTTP/"):
        name = "http"
    elif port in _GREETING_PORTS and (
        greeting.startswith(b"220 ")
        or greeting.startswith(b"220-")
        or greeting.startswith(b"+OK")
        or greeting.startswith(b"* OK")
    ):
        name = _GREETING_PORTS[port]
    else:
        return None
    product = version = ""
    if name == "ssh":
        match = re.match(r"SSH-\d+\.\d+-([A-Za-z0-9_.-]+)", text)
        if match:
            product, _, version = match[1].partition("_")
    elif name == "http":
        match = re.search(r"(?im)^Server:\s*([^\r\n]+)", text)
        if match:
            product, _, version = match[1].strip().partition("/")
    else:
        match = re.search(r"\b([A-Za-z][\w.-]+)/([\d][\w.-]*)", text[:256])
        if match:
            product, version = match.groups()
    return Service(name=name, product=product, version=version, method="observed")


def _tlvs(data: bytes):
    position = 0
    while position + 2 <= len(data):
        tag = data[position]
        length = data[position + 1]
        start = position + 2
        if length & 0x80:
            size = length & 0x7F
            if size == 0 or size > 4 or start + size > len(data):
                return
            length = int.from_bytes(data[start : start + size])
            start += size
        end = start + length
        if end > len(data):
            return
        yield tag, data[start:end]
        position = end


def _certificate_names(der: bytes) -> tuple[str, ...]:
    names: list[str] = []

    def walk(data: bytes, depth: int = 0) -> None:
        if depth > 12:
            return
        entries = list(_tlvs(data))
        for index, (tag, value) in enumerate(entries):
            if tag == 6 and value == b"\x55\x04\x03" and index + 1 < len(entries):
                next_tag, next_value = entries[index + 1]
                if next_tag in (12, 19, 20, 22, 30):
                    try:
                        name = next_value.decode("utf-16-be" if next_tag == 30 else "utf-8")
                        if 0 < len(name) <= 253 and name.isprintable():
                            names.append(name)
                    except UnicodeError:
                        pass
            if tag == 6 and value == b"\x55\x1d\x11" and index + 1 < len(entries):
                for next_tag, next_value in entries[index + 1 : index + 3]:
                    if next_tag == 4:
                        for sequence_tag, sequence in _tlvs(next_value):
                            if sequence_tag == 0x30:
                                for name_tag, raw in _tlvs(sequence):
                                    if name_tag == 0x82:
                                        try:
                                            name = raw.decode("ascii")
                                            if 0 < len(name) <= 253 and name.isprintable():
                                                names.append(name)
                                        except UnicodeError:
                                            pass
            if tag & 0x20:
                walk(value, depth + 1)

    walk(der[:65536])
    return tuple(dict.fromkeys(names[:100]))


async def _tcp(
    address: str,
    port: int,
    options: Options,
    rate: _Rate,
    control: Control,
    timeout: float,
    retries: int,
) -> Port:
    last_reason = "timeout"
    for attempt in range(retries + 1):
        await rate.wait(control)
        writer = None
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(address, port), timeout)
            result = Port(protocol="tcp", port=port, state="open", reason="connect")
            if options.services:
                greeting = b""
                response = b""
                try:
                    greeting = await asyncio.wait_for(reader.read(4096), min(timeout, 0.25))
                except (TimeoutError, OSError):
                    pass
                if not greeting and port in _HTTP_PORTS - _TLS_PORTS:
                    writer.write(f"GET / HTTP/1.0\r\nHost: {address}\r\n\r\n".encode("ascii"))
                    await asyncio.wait_for(writer.drain(), timeout)
                    try:
                        response = await asyncio.wait_for(reader.read(4096), timeout)
                    except (TimeoutError, OSError):
                        pass
                if greeting or response:
                    result.scripts.append(
                        _evidence("greeting" if greeting else "http-response", greeting or response)
                    )
                    result.service = _stated_service(port, greeting, response)
                elif port in _TLS_PORTS:
                    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                    context.check_hostname = False
                    context.verify_mode = ssl.CERT_NONE
                    context.set_alpn_protocols(["h2", "http/1.1"])
                    try:
                        await asyncio.wait_for(
                            writer.start_tls(
                                context, server_hostname=address, ssl_handshake_timeout=timeout
                            ),
                            timeout,
                        )
                        tls = writer.get_extra_info("ssl_object")
                        cert = tls.getpeercert(binary_form=True) or b""
                        names = _certificate_names(cert)
                        alpn = tls.selected_alpn_protocol() or "none"
                        result.service = Service(
                            name="https" if port in _HTTP_PORTS else "tls",
                            tunnel="ssl",
                            method="observed",
                            hostname=names[0] if names else "",
                            extrainfo=f"TLS {tls.version()}, ALPN {alpn}; "
                            f"certificate names: {', '.join(names)}",
                        )
                        result.scripts.append(_evidence("tls-certificate-der", cert))
                    except (TimeoutError, OSError, ssl.SSLError):
                        pass
            return result
        except ConnectionRefusedError:
            return Port(protocol="tcp", port=port, state="closed", reason="connection-refused")
        except (OSError, TimeoutError) as exc:
            if isinstance(exc, OSError) and getattr(exc, "errno", None) in {
                errno.ECONNREFUSED,
                10061,
            }:
                return Port(protocol="tcp", port=port, state="closed", reason="connection-refused")
            last_reason = type(exc).__name__.lower()
        finally:
            if writer is not None:
                writer.close()
                try:
                    await asyncio.wait_for(writer.wait_closed(), timeout)
                except (OSError, TimeoutError):
                    writer.transport.abort()
    return Port(protocol="tcp", port=port, state="filtered", reason=last_reason)


def _udp_payload(port: int) -> bytes:
    # Request layouts: RFC 5905 (NTP), RFC 1035 (DNS), RFC 6762 (mDNS),
    # UPnP Device Architecture 2.0 section 1.3 (SSDP), RFC 1002 (NetBIOS).
    if port == 123:
        return bytes([0x23]) + bytes(47)
    if port in {53, 5353}:
        identifier = b"\x00\x00" if port == 5353 else b"\x12\x34"
        flags = b"\x00\x00" if port == 5353 else b"\x01\x00"
        return identifier + flags + b"\x00\x01\x00\x00\x00\x00\x00\x00\x00\x00\x01\x00\x01"
    if port == 1900:
        return (b"M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\n"
                b'MAN: "ssdp:discover"\r\nMX: 1\r\nST: ssdp:all\r\n\r\n')
    return (b"\x00\x01\x00\x00\x00\x01\x00\x00\x00\x00\x00\x00"
            b"\x20CKAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\x00\x00\x21\x00\x01")


async def _udp(address: str, port: int, rate: _Rate, control: Control, timeout: float) -> Port:
    await rate.wait(control)
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_DGRAM)
    sock.setblocking(False)
    try:
        loop = asyncio.get_running_loop()
        await loop.sock_connect(sock, (address, port))
        await loop.sock_sendall(sock, _udp_payload(port))
        try:
            reply = await asyncio.wait_for(loop.sock_recv(sock, 4096), timeout)
        except (TimeoutError, ConnectionRefusedError):
            return Port(protocol="udp", port=port, state="open|filtered", reason="no-response")
        result = Port(
            protocol="udp",
            port=port,
            state="open",
            reason="response",
            service=Service(name=_UDP_PORTS[port], method="table"),
        )
        result.scripts.append(_evidence("udp-response", reply))
        return result
    except OSError as exc:
        return Port(protocol="udp", port=port, state="filtered", reason=type(exc).__name__.lower())
    finally:
        sock.close()


async def _icmp(address: str, timeout: float) -> bool:
    if sys.platform == "win32":
        args = ["ping", "-n", "1", "-w", str(max(1, int(timeout * 1000))), address]
    else:
        args = ["ping", "-c", "1", "-W", str(max(1, math.ceil(timeout))), address]
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        return await asyncio.wait_for(proc.wait(), timeout + 1) == 0
    except (OSError, TimeoutError):
        return False
    finally:
        if proc is not None and proc.returncode is None:
            proc.kill()
            await proc.wait()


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
