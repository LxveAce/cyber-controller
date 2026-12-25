from __future__ import annotations

import asyncio
import errno
import ipaddress
import math
import re
import socket
import ssl
import threading
import time
import unicodedata
from collections import Counter
from concurrent.futures import Future
from dataclasses import asdict, dataclass
from datetime import datetime, timezone

from cryptography import x509

from src.core.oui import lookup_vendor
from src.version import __version__

from .model import Address, ExtraPorts, Host, Hostname, Port, Scan, Script, Service
from .neighbours import read_neighbours
from .signatures import TlsInfo, identify
from .targets import TargetError, TargetSet, expand

COMMON_PORTS = (
    7, 9, 13, 19, 20, 21, 22, 23, 25, 37, 43, 49, 53, 70, 79, 80, 88, 102, 110, 111, 113, 119,
    135, 139, 143, 161, 179, 194, 389, 427, 443, 445, 465, 502, 512, 513, 514, 515, 548, 554,
    563, 587, 593, 631, 636, 646, 873, 902, 989, 990, 993, 995, 1025, 1080, 1099, 1194, 1352,
    1433, 1434, 1521, 1723, 1883, 1900, 1935, 2000, 2049, 2082, 2083, 2086, 2087, 2181, 2222,
    2375, 2376, 2379, 2380, 2483, 2484, 3000, 3128, 3260, 3268, 3269, 3306, 3389, 3478, 3690,
    4369, 4443, 4505, 4506, 4848, 5000, 5001, 5060, 5061, 5222, 5223, 5269, 5357, 5432, 5555,
    5601, 5671, 5672, 5800, 5900, 5901, 5984, 5985, 5986, 6000, 6001, 6379, 6443, 6514, 6667,
    6697, 7001, 7002, 7199, 7474, 7687, 8000, 8008, 8009, 8010, 8080, 8081, 8082, 8088, 8090,
    8123, 8161, 8200, 8333, 8443, 8500, 8530, 8531, 8883, 8888, 9000, 9001, 9042, 9090, 9092,
    9100, 9200, 9300, 9418, 9999, 10000, 11211, 15672, 25565, 27017, 27018, 28017, 50000
)  # fmt: skip
DISCOVERY_PORTS = (80, 443, 22)
TLS_PORTS = (
    443, 465, 563, 636, 853, 989, 990, 993, 995, 2376, 3269, 5061, 5671, 5986, 6443, 6514,
    6697, 8443, 8531, 8883
)  # fmt: skip
# Ports in COMMON_PORTS where a web server is the usual service. Only these get an unasked
# HTTP request: a raw-print port (9100 to 9107) prints whatever it receives, as some other
# services act on it.
HTTP_PORTS = frozenset((
    80, 443, 591, 2082, 2083, 2086, 2087, 3000, 3128, 4443, 4848, 5000, 5001, 5601, 5800, 5984,
    5985, 5986, 6443, 7001, 7002, 7474, 8000, 8008, 8009, 8010, 8080, 8081, 8082, 8088, 8090,
    8123, 8161, 8200, 8443, 8500, 8530, 8531, 8888, 9000, 9090, 9200, 15672, 28017
))  # fmt: skip
PRINTER_PORTS = range(9100, 9108)
# Silence does not prove a host is down: a host behind a filter is silent too.
SILENT_REASON = "no response, seems down"
_DNS_SLOTS = threading.BoundedSemaphore(4)
_MAX_CERTIFICATE_NAMES = 100
_MAX_CERTIFICATE_NAME_LENGTH = 253


@dataclass(frozen=True)
class BuiltinOptions:
    ports: tuple[int, ...] = COMMON_PORTS
    discovery: bool = True
    services: bool = True
    names: bool = True
    timeout_s: float = 1.0
    concurrency: int = 200
    # Send the HTTP request to every silent open port, as Nmap's --allports does. A network
    # printer on 9100 to 9107 prints the request.
    probe_every_port: bool = False

    def __post_init__(self):
        if not self.ports or any(not 1 <= port <= 65535 for port in self.ports):
            raise ValueError("Choose at least one TCP port between 1 and 65535.")
        if not math.isfinite(self.timeout_s) or self.timeout_s <= 0:
            raise ValueError("The connection timeout must be a positive number.")
        if self.concurrency < 1:
            raise ValueError("The connection limit must be at least one.")


def parse_ports(text: str) -> tuple[int, ...]:
    text = text.strip()
    if text == "common":
        return COMMON_PORTS
    if text == "-":
        return tuple(range(1, 65536))
    ports = set()
    for item in text.split(","):
        item = item.strip()
        if not re.fullmatch(r"\d+(?:-\d+)?", item):
            raise ValueError(f"Port entry '{item}' must be a number or a range.")
        ends = [int(value) for value in item.split("-")]
        low, high = ends[0], ends[-1]
        if not 1 <= low <= high <= 65535:
            raise ValueError(f"Port entry '{item}' must be an ascending range within 1 to 65535.")
        ports.update(range(low, high + 1))
    return tuple(sorted(ports))


def estimate(targets: TargetSet, options: BuiltinOptions) -> int:
    return targets.count * (len(options.ports) + (len(DISCOVERY_PORTS) if options.discovery else 0))


def _certificate_names(der: bytes) -> tuple[TlsInfo, bool]:
    certificate = x509.load_der_x509_certificate(der)
    common_name = next(
        (
            attribute.value
            for attribute in certificate.subject
            if attribute.oid == x509.NameOID.COMMON_NAME
        ),
        None,
    )
    candidates = [] if common_name is None else [("cn", common_name)]
    try:
        alternatives = certificate.extensions.get_extension_for_class(
            x509.SubjectAlternativeName
        ).value
    except x509.ExtensionNotFound:
        alternatives = ()
    for name in alternatives:
        if isinstance(name, x509.DNSName):
            candidates.append(("dns", name.value))
        elif isinstance(name, x509.IPAddress):
            candidates.append(("ip", str(name.value)))
        if len(candidates) > _MAX_CERTIFICATE_NAMES:
            break

    changed = len(candidates) > _MAX_CERTIFICATE_NAMES
    names = {"cn": [], "dns": [], "ip": []}
    for kind, value in candidates[:_MAX_CERTIFICATE_NAMES]:
        if len(value) > _MAX_CERTIFICATE_NAME_LENGTH:
            changed = True
            continue
        cleaned = "".join(
            char for char in value if unicodedata.category(char) not in {"Cc", "Cf", "Zl", "Zp"}
        )
        if cleaned != value or not cleaned:
            changed = True
        if cleaned:
            names[kind].append(cleaned)
    return (
        TlsInfo(names["cn"][0] if names["cn"] else "", tuple(names["dns"]), tuple(names["ip"])),
        changed,
    )


async def _lookup(function, *args, timeout, should_cancel, **kwargs):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    slots = _DNS_SLOTS
    while True:
        if should_cancel():
            raise asyncio.CancelledError
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise TimeoutError
        if slots.acquire(blocking=False):
            break
        await asyncio.sleep(min(0.02, remaining))
    result = Future()

    def lookup():
        try:
            result.set_result(function(*args, **kwargs))
        except BaseException as error:
            result.set_exception(error)
        finally:
            slots.release()

    # Timed-out callers leave the slot occupied until the operating-system lookup returns.
    try:
        threading.Thread(target=lookup, name="recon-dns", daemon=True).start()
    except RuntimeError:
        slots.release()
        raise
    while True:
        if should_cancel():
            raise asyncio.CancelledError
        if result.done():
            return result.result()
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise TimeoutError
        await asyncio.sleep(min(0.02, remaining))


async def _reverse_name(address: str, timeout: float, should_cancel=lambda: False) -> str:
    try:
        result = await _lookup(
            socket.gethostbyaddr, address, timeout=timeout, should_cancel=should_cancel
        )
        return result[0]
    except (OSError, TimeoutError, asyncio.CancelledError):
        return ""


class _CloseTimeout(RuntimeError):
    pass


async def _close(writer, timeout, pending=None):
    writer.close()
    closed = asyncio.create_task(writer.wait_closed())
    if pending is not None:
        pending.add(closed)

    def finished(task):
        if pending is not None:
            pending.discard(task)
        if not task.cancelled():
            task.exception()

    closed.add_done_callback(finished)
    try:
        await asyncio.wait_for(asyncio.shield(closed), timeout)
    except (OSError, TimeoutError):
        writer.transport.abort()
        try:
            await asyncio.wait_for(asyncio.shield(closed), timeout)
        except TimeoutError:
            if not closed.done():
                raise _CloseTimeout("A connection did not close after it was aborted.") from None
        except OSError:
            pass
    except asyncio.CancelledError:
        writer.transport.abort()
        raise


async def _read(reader, timeout):
    try:
        return await asyncio.wait_for(reader.read(2048), timeout)
    except (OSError, TimeoutError):
        return b""


def _asks_http(port, greeting, every_port):
    return every_port or port in HTTP_PORTS or greeting.startswith(b"HTTP/")


async def _service(address, port, reader, writer, timeout, warnings, every_port):
    greeting = await _read(reader, min(timeout, 0.2))
    tls, response = None, None
    if not greeting:
        if port in TLS_PORTS:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            await asyncio.wait_for(
                writer.start_tls(context, server_hostname=address, ssl_handshake_timeout=timeout),
                timeout,
            )
            tls = TlsInfo()
            try:
                tls, changed = _certificate_names(
                    writer.get_extra_info("ssl_object").getpeercert(True)
                )
            except Exception:
                warnings.append(f"Could not read certificate names from {address}:{port}.")
            else:
                if changed:
                    warnings.append(
                        f"Certificate names from {address}:{port} were omitted or cleaned."
                    )
        if _asks_http(port, greeting, every_port):
            response = await _http(address, reader, writer, timeout)
    return identify(port, greeting, response, tls), tls


async def _http(address, reader, writer, timeout):
    host_header = f"[{address}]" if ":" in address else address
    response = bytearray()
    try:
        writer.write(f"HEAD / HTTP/1.0\r\nHost: {host_header}\r\n\r\n".encode("ascii"))
        await asyncio.wait_for(writer.drain(), timeout)
        async with asyncio.timeout(timeout):
            while len(response) < 2048 and b"\r\n\r\n" not in response:
                chunk = await reader.read(2048 - len(response))
                if not chunk:
                    break
                response.extend(chunk)
    except (OSError, TimeoutError):
        pass
    return bytes(response)


def _table_service(port):
    try:
        name = socket.getservbyport(port, "tcp")
    except OSError:
        name = ""
    return Service(name=name, method="table")


def run_scan(
    targets,
    options,
    *,
    on_output,
    on_host,
    on_progress,
    should_cancel,
    scan_id: str,
    now=time.time,
    open_connection=asyncio.open_connection,
) -> Scan:
    started = now()
    if options.ports == COMMON_PORTS:
        ports_text = "common"
    elif len(options.ports) == 65535 and options.ports == tuple(range(1, 65536)):
        ports_text = "-"
    else:
        ports_text = ",".join(map(str, options.ports))
    result = Scan(
        id=scan_id,
        engine="builtin",
        label="Built-in TCP scan",
        # -Pn, as in Nmap: every target is treated as up and its ports are tried.
        command=(f"builtin{'' if options.discovery else ' -Pn'}"
                 f"{' --allports' if options.probe_every_port else ''} -p {ports_text} "
                 f"{' '.join(targets.specs)}"),
        targets=list(targets.specs),
        started_at=datetime.fromtimestamp(started, timezone.utc).isoformat(),
        scanner=f"Cyber Controller {__version__}",
    )
    if options.services and options.probe_every_port:
        result.warnings.append(
            "This scan sends an HTTP request to every silent open port (--allports); a network "
            f"printer on {PRINTER_PORTS.start} to {PRINTER_PORTS.stop - 1} prints it."
        )
    resolution_failed = False
    closing = set()

    def stopped():
        return should_cancel() or result.state == "failed"

    async def close_connection(writer):
        try:
            await _close(writer, options.timeout_s, closing)
        except _CloseTimeout as error:
            result.state, result.message = "failed", str(error)
            raise

    def extra_addresses(name, selected, others):
        unused = ", ".join(f"{address} (not scanned)" for address in others)
        on_output(f"{name} resolves to {selected}; {unused}.")

    async def resolved_targets():
        nonlocal resolution_failed
        for spec in targets.specs:
            if stopped():
                return
            name = spec if re.search(r"[a-zA-Z]", spec) and ":" not in spec else ""
            try:
                if name:
                    records = await _lookup(
                        socket.getaddrinfo,
                        name,
                        None,
                        type=socket.SOCK_STREAM,
                        timeout=options.timeout_s,
                        should_cancel=stopped,
                    )
                for address in expand(
                    TargetSet((spec,), 1, targets.public),
                    resolve=lambda *args, **kwargs: records,
                    on_extra=extra_addresses,
                ):
                    yield address, name
            except asyncio.CancelledError:
                return
            except TimeoutError:
                resolution_failed = True
                message = f"Could not resolve target '{spec}' before the deadline."
                result.warnings.append(message)
                on_output(message)
            except OSError:
                resolution_failed = True
                message = f"Could not resolve target '{spec}'."
                result.warnings.append(message)
                on_output(message)
            except TargetError as exc:
                resolution_failed = True
                result.warnings.append(str(exc))
                on_output(str(exc))

    async def scan_all():
        semaphore = asyncio.Semaphore(options.concurrency)

        async def probe(address, port, services):
            async with semaphore:
                if stopped():
                    return None
                found = Port(protocol="tcp", port=port)
                try:
                    reader, writer = await asyncio.wait_for(
                        open_connection(address, port), options.timeout_s
                    )
                except OSError as exc:
                    refused = isinstance(exc, ConnectionRefusedError) or exc.errno in (
                        errno.ECONNREFUSED,
                        10061,
                    )
                    found.state = "closed" if refused else "filtered"
                    found.reason = "conn-refused" if refused else "no-response"
                    return found
                found.state, found.reason = "open", "syn-ack"
                found.service = _table_service(port)
                try:
                    if services and not stopped():
                        try:
                            service, tls = await _service(
                                address,
                                port,
                                reader,
                                writer,
                                options.timeout_s,
                                result.warnings,
                                options.probe_every_port,
                            )
                        except (ssl.SSLError, TimeoutError) as error:
                            original, writer = writer, None
                            await close_connection(original)
                            if stopped():
                                return found
                            if not _asks_http(port, b"", options.probe_every_port):
                                result.warnings.append(
                                    f"TLS handshake failed on {address}:{port} "
                                    f"({type(error).__name__})."
                                )
                                return found
                            reader, writer = await asyncio.wait_for(
                                open_connection(address, port), options.timeout_s
                            )
                            response = await _http(address, reader, writer, options.timeout_s)
                            service, tls = identify(port, b"", response, None), None
                        found.service = service or found.service
                        if tls is not None:
                            data = asdict(tls)
                            data["dns_names"] = list(tls.dns_names)
                            data["ip_addresses"] = list(tls.ip_addresses)
                            names = [tls.common_name, *tls.dns_names, *tls.ip_addresses]
                            found.scripts.append(
                                Script(
                                    id="ssl-cert",
                                    output="\n".join(name for name in names if name),
                                    data=data,
                                )
                            )
                except (OSError, TimeoutError):
                    result.warnings.append(f"Service probing did not finish on {address}:{port}.")
                finally:
                    if writer is not None:
                        await close_connection(writer)
                return found

        async def scan_ports(address, ports, services):
            pending = iter(ports)
            found = []

            async def worker():
                while not stopped():
                    port = next(pending, None)
                    if port is None:
                        return
                    item = await probe(address, port, services)
                    if item is not None:
                        found.append(item)

            workers = [
                asyncio.create_task(worker()) for _ in range(min(len(ports), options.concurrency))
            ]
            try:
                await asyncio.gather(*workers)
            finally:
                for task in workers:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*workers, return_exceptions=True)
            return sorted(found, key=lambda item: item.port)

        async def scan_host(address, name):
            if stopped():
                return
            host = Host(
                status="up",
                reason="user-set",
                started_at=int(now()),
                addresses=[
                    Address(addr=address, type=f"ipv{ipaddress.ip_address(address).version}")
                ],
                hostnames=[Hostname(name=name, type="user")] if name else [],
            )
            if options.discovery:
                discovered = await scan_ports(address, DISCOVERY_PORTS, False)
                if len(discovered) != len(DISCOVERY_PORTS):
                    return
                answered = next((port for port in discovered if port.state == "open"), None)
                answered = answered or next((p for p in discovered if p.state == "closed"), None)
                host.status = "up" if answered else "down"
                host.reason = answered.reason if answered else SILENT_REASON
            if host.status == "up":
                ports = await scan_ports(address, options.ports, options.services)
                if len(ports) != len(options.ports):
                    return
                for state in ("closed", "filtered"):
                    group = [port for port in ports if port.state == state]
                    if len(group) > 10:
                        host.extraports.append(
                            ExtraPorts(
                                state=state,
                                count=len(group),
                                reasons=[
                                    {"reason": reason, "count": count}
                                    for reason, count in Counter(
                                        port.reason for port in group
                                    ).items()
                                ],
                            )
                        )
                        ports = [port for port in ports if port.state != state]
                host.ports = ports
                seen_names = {name.name for name in host.hostnames}
                for port in ports:
                    for script in port.scripts:
                        data = script.data
                        names = [data["common_name"], *data["dns_names"], *data["ip_addresses"]]
                        for name in names:
                            if name and "*" not in name and name not in seen_names:
                                seen_names.add(name)
                                host.hostnames.append(Hostname(name=name))
                if options.names and not stopped():
                    name = await _reverse_name(address, options.timeout_s, stopped)
                    if name:
                        host.hostnames.append(Hostname(name=name, type="PTR"))
            host.ended_at = int(now())
            result.hosts.append(host)
            if host.status == "down":
                on_output(f"{address} seems down (no response).")
            else:
                on_output(f"{address} is {host.status} ({host.reason}).")
            on_host(host)
            if targets.count:
                on_progress(min(99, len(result.hosts) * 100 // targets.count))

        hosts = set()
        try:
            async for address, name in resolved_targets():
                if len(hosts) >= 64:
                    completed, _ = await asyncio.wait(hosts, return_when=asyncio.FIRST_COMPLETED)
                    await asyncio.gather(*completed)
                    hosts.difference_update(completed)
                if stopped():
                    break
                hosts.add(asyncio.create_task(scan_host(address, name)))
            await asyncio.gather(*hosts)
        finally:
            for task in hosts:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*hosts, return_exceptions=True)

    async def scan_and_close():
        try:
            await scan_all()
        finally:
            # No worker can reuse a writer after scan_all has drained its workers.
            pending = tuple(closing)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    on_output(result.command)
    on_progress(0)
    try:
        asyncio.run(scan_and_close())
    except _CloseTimeout:
        pass
    if result.state != "failed":
        result.state = "cancelled" if should_cancel() else "done"
    if result.state == "done" and not result.hosts and resolution_failed:
        result.state, result.message = "failed", "No targets could be resolved."
    result.hosts.sort(
        key=lambda host: (
            ipaddress.ip_address(host.addresses[0].addr).version,
            int(ipaddress.ip_address(host.addresses[0].addr)),
        )
    )
    neighbours = read_neighbours()
    for host in result.hosts:
        mac = neighbours.get(host.addresses[0].addr)
        if mac:
            host.addresses.append(Address(addr=mac, type="mac", vendor=lookup_vendor(mac)))
    finished = now()
    result.finished_at = datetime.fromtimestamp(finished, timezone.utc).isoformat()
    result.elapsed_s = max(0.0, finished - started)
    result.hosts_up = sum(host.status == "up" for host in result.hosts)
    result.hosts_down = sum(host.status == "down" for host in result.hosts)
    result.hosts_total = len(result.hosts)
    if result.state == "done":
        on_progress(100)
    if result.hosts_down:
        result.warnings.append(
            f"{result.hosts_down} host(s) gave no response and seem down; "
            "a host behind a firewall is silent too."
        )
    on_output(
        f"Scan {result.state}: {result.hosts_up} up, "
        f"{result.hosts_down} seem down (no response)."
    )
    return result
