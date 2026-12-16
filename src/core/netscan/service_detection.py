from __future__ import annotations

import re

from src.core.recon.model import Script, Service

from .ports import _GREETING_PORTS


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
