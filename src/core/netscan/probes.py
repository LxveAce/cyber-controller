from __future__ import annotations

import asyncio
import errno
import socket
import ssl
from dataclasses import dataclass
from typing import Callable

from src.core.recon.model import Port, Script, Service

from .ports import _HTTP_PORTS, _REGISTRY_NAMES, _TLS_PORTS, _UDP_PORTS, Options, port_hint
from .service_detection import _certificate_details, _evidence, _stated_service
from .timing import Control, _Rate


@dataclass
class _Session:
    """What a service did after the connect completed. None of it makes the port less open."""

    greeting: bytes = b""
    response: bytes = b""
    ended: str = ""
    stage: str = ""
    error: str = ""

    def end(self, stage: str, error: BaseException | None) -> None:
        if self.ended:
            return
        self.stage = stage
        if error is None:
            self.ended = "closed"
        else:
            self.error = type(error).__name__
            if isinstance(error, ConnectionError):
                self.ended = "reset"
            elif isinstance(error, TimeoutError):
                self.ended = "stalled"
            else:
                self.ended = "failed"

    def script(self) -> Script:
        return Script(
            id="netscan-after-connect",
            output=f"connection {self.ended} by the service during {self.stage}",
            data={"ended": self.ended, "stage": self.stage, "error": self.error},
        )


async def _receive(reader, timeout: float, session: _Session, stage: str) -> bytes:
    try:
        data = await asyncio.wait_for(reader.read(4096), timeout)
    except TimeoutError:
        return b""
    except OSError as exc:
        session.end(stage, exc)
        return b""
    if not data:
        session.end(stage, None)
    return data


async def _tcp(
    address: str,
    port: int,
    options: Options,
    rate: _Rate,
    control: Control,
    timeout: float,
    retries: int,
    on_connect: Callable[[float], None] | None = None,
) -> Port:
    last_reason = "timeout"
    for attempt in range(retries + 1):
        await rate.wait(control)
        started = asyncio.get_running_loop().time()
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(address, port), timeout)
        except ConnectionRefusedError:
            return Port(protocol="tcp", port=port, state="closed", reason="connection-refused")
        except (OSError, TimeoutError) as exc:
            if isinstance(exc, OSError) and getattr(exc, "errno", None) in {
                errno.ECONNREFUSED,
                10061,
            }:
                return Port(protocol="tcp", port=port, state="closed", reason="connection-refused")
            last_reason = type(exc).__name__.lower()
            continue
        if on_connect:
            on_connect(asyncio.get_running_loop().time() - started)
        result = Port(protocol="tcp", port=port, state="open", reason="connect")
        try:
            if options.services:
                hint = port_hint(port, options.service_hints)
                session = _Session()
                session.greeting = await _receive(reader, min(timeout, 0.25), session, "greeting")
                request = b""
                if not session.greeting and not session.ended:
                    if hint == "http" or port in _HTTP_PORTS - _TLS_PORTS:
                        request = f"GET / HTTP/1.0\r\nHost: {address}\r\n\r\n".encode("ascii")
                    elif hint == "redis":
                        request = b"PING\r\n"
                if request:
                    try:
                        writer.write(request)
                        await asyncio.wait_for(writer.drain(), timeout)
                    except (OSError, TimeoutError) as exc:
                        session.end("request", exc)
                    else:
                        session.response = await _receive(reader, timeout, session, "response")
                if session.greeting or session.response:
                    result.scripts.append(
                        _evidence(
                            "greeting" if session.greeting else "http-response",
                            session.greeting or session.response,
                        )
                    )
                    result.service = _stated_service(session.greeting, session.response, hint)
                elif not session.ended and (port in _TLS_PORTS or hint in {"tls", "https"}):
                    try:
                        result.service, cert = await _tls(address, port, writer, hint, timeout)
                    except (TimeoutError, OSError) as exc:
                        session.end("tls", exc)
                    else:
                        result.scripts.append(_evidence("tls-certificate-der", cert))
                if session.ended:
                    result.scripts.append(session.script())
        finally:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), timeout)
            except (OSError, TimeoutError):
                writer.transport.abort()
        return result
    return Port(protocol="tcp", port=port, state="filtered", reason=last_reason)


async def _tls(address: str, port: int, writer, hint: str, timeout: float) -> tuple[Service, bytes]:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    context.set_alpn_protocols(["h2", "http/1.1"])
    await asyncio.wait_for(
        writer.start_tls(context, server_hostname=address, ssl_handshake_timeout=timeout),
        timeout,
    )
    tls = writer.get_extra_info("ssl_object")
    cert = tls.getpeercert(binary_form=True) or b""
    names, issuer, valid_from, valid_to = _certificate_details(cert)
    alpn = tls.selected_alpn_protocol() or "none"
    service = Service(
        name="https" if hint == "https" or port in _HTTP_PORTS else "tls",
        tunnel="ssl",
        method="observed",
        hostname=names[0] if names else "",
        extrainfo=(f"TLS {tls.version()}, ALPN {alpn}; "
                   f"certificate names: {', '.join(names)}; "
                   f"issuer: {issuer}; valid: {valid_from} to {valid_to}"),
    )
    return service, cert


def _udp_probe(port: int) -> tuple[str, bytes]:
    """The probe a UDP port gets: a service request where one is known, else an empty datagram."""
    # Request layouts: RFC 5905 (NTP), RFC 1035 (DNS), RFC 6762 (mDNS),
    # UPnP Device Architecture 2.0 section 1.3 (SSDP), RFC 1002 (NetBIOS).
    name = _UDP_PORTS.get(port)
    if name is None:
        return "empty", b""
    if name == "ntp":
        return name, bytes([0x23]) + bytes(47)
    if name in {"dns", "mdns"}:
        identifier = b"\x00\x00" if name == "mdns" else b"\x12\x34"
        flags = b"\x00\x00" if name == "mdns" else b"\x01\x00"
        question = b"\x00\x01\x00\x00\x00\x00\x00\x00\x00\x00\x01\x00\x01"
        return name, identifier + flags + question
    if name == "ssdp":
        return name, (
            b"M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\n"
            b'MAN: "ssdp:discover"\r\nMX: 1\r\nST: ssdp:all\r\n\r\n'
        )
    return name, (
        b"\x00\x01\x00\x00\x00\x01\x00\x00\x00\x00\x00\x00"
        b"\x20CKAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\x00\x00\x21\x00\x01"
    )


async def _udp(address: str, port: int, rate: _Rate, control: Control, timeout: float) -> Port:
    await rate.wait(control)
    probe, payload = _udp_probe(port)
    result = Port(protocol="udp", port=port)
    result.scripts.append(
        Script(
            id="netscan-udp-probe",
            output=f"{probe} probe, {len(payload)} bytes",
            data={"probe": probe, "bytes_sent": len(payload)},
        )
    )
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_DGRAM)
    sock.setblocking(False)
    try:
        loop = asyncio.get_running_loop()
        await loop.sock_connect(sock, (address, port))
        await loop.sock_sendall(sock, payload)
        reply = await asyncio.wait_for(loop.sock_recv(sock, 4096), timeout)
    except TimeoutError:
        result.state, result.reason = "open|filtered", "no-response"
        return result
    except (ConnectionRefusedError, ConnectionResetError):
        # A connected UDP socket reports the ICMP port-unreachable reply this way;
        # Windows raises ConnectionResetError for it.
        result.state, result.reason = "closed", "port-unreach"
        return result
    except OSError as exc:
        result.state, result.reason = "filtered", type(exc).__name__.lower()
        return result
    finally:
        sock.close()
    result.state, result.reason = "open", "response"
    name = _UDP_PORTS.get(port) or _REGISTRY_NAMES.get(port, "")
    result.service = Service(name=name, method="table") if name else None
    result.scripts.append(_evidence("udp-response", reply))
    return result
