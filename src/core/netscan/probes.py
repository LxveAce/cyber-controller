from __future__ import annotations

import asyncio
import errno
import socket
import ssl
from typing import Callable

from src.core.recon.model import Port, Service

from .ports import _HTTP_PORTS, _TLS_PORTS, _UDP_PORTS, Options
from .service_detection import _certificate_details, _evidence, _stated_service
from .timing import Control, _Rate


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
        writer = None
        try:
            started = asyncio.get_running_loop().time()
            reader, writer = await asyncio.wait_for(asyncio.open_connection(address, port), timeout)
            if on_connect:
                on_connect(asyncio.get_running_loop().time() - started)
            result = Port(protocol="tcp", port=port, state="open", reason="connect")
            if options.services:
                hint = options.service_hints.get(port, "")
                greeting = b""
                response = b""
                try:
                    greeting = await asyncio.wait_for(reader.read(4096), min(timeout, 0.25))
                except (TimeoutError, OSError):
                    pass
                if not greeting and (hint == "http" or port in _HTTP_PORTS - _TLS_PORTS):
                    writer.write(f"GET / HTTP/1.0\r\nHost: {address}\r\n\r\n".encode("ascii"))
                    await asyncio.wait_for(writer.drain(), timeout)
                    try:
                        response = await asyncio.wait_for(reader.read(4096), timeout)
                    except (TimeoutError, OSError):
                        pass
                elif not greeting and (hint == "redis" or port == 6379):
                    writer.write(b"PING\r\n")
                    await asyncio.wait_for(writer.drain(), timeout)
                    try:
                        response = await asyncio.wait_for(reader.read(4096), timeout)
                    except (TimeoutError, OSError):
                        pass
                if greeting or response:
                    result.scripts.append(
                        _evidence("greeting" if greeting else "http-response", greeting or response)
                    )
                    result.service = _stated_service(port, greeting, response, hint)
                elif port in _TLS_PORTS or hint in {"tls", "https"}:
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
                        names, issuer, valid_from, valid_to = _certificate_details(cert)
                        alpn = tls.selected_alpn_protocol() or "none"
                        result.service = Service(
                            name="https" if hint == "https" or port in _HTTP_PORTS else "tls",
                            tunnel="ssl",
                            method="observed",
                            hostname=names[0] if names else "",
                            extrainfo=(f"TLS {tls.version()}, ALPN {alpn}; "
                                       f"certificate names: {', '.join(names)}; "
                                       f"issuer: {issuer}; valid: {valid_from} to {valid_to}"),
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
        return (
            b"M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\n"
            b'MAN: "ssdp:discover"\r\nMX: 1\r\nST: ssdp:all\r\n\r\n'
        )
    return (
        b"\x00\x01\x00\x00\x00\x01\x00\x00\x00\x00\x00\x00"
        b"\x20CKAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\x00\x00\x21\x00\x01"
    )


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
