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


def _stated_service(port: int, greeting: bytes, response: bytes, hint: str = "") -> Service | None:
    raw = greeting or response
    text = raw.decode("latin1", "replace")
    name = ""
    if greeting.startswith(b"SSH-"):
        name = "ssh"
    elif response.startswith(b"HTTP/"):
        name = "http"
    elif hint == "mysql" and len(greeting) > 5 and greeting[3] == 0 and greeting[4] == 10:
        name = "mysql"
    elif (hint == "redis" or port == 6379) and response.startswith((b"+PONG", b"-NOAUTH")):
        name = "redis"
    elif greeting.startswith(b"RFB "):
        name = "vnc"
    elif (hint == "telnet" or port == 23) and greeting.startswith(b"\xff"):
        name = "telnet"
    elif hint in {"smtp", "ftp"} and greeting.startswith((b"220 ", b"220-")):
        name = hint
    elif hint == "pop3" and greeting.startswith(b"+OK"):
        name = hint
    elif hint == "imap" and greeting.startswith(b"* OK"):
        name = hint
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
    elif name == "mysql":
        version = greeting[5:].split(b"\x00", 1)[0][:80].decode("ascii", "replace")
    elif name == "vnc":
        version = text[4:11].strip()
    elif name in {"redis", "telnet"}:
        pass
    else:
        match = re.search(r"\b([A-Za-z][\w.-]+)/([\d][\w.-]*)", text[:256])
        if match:
            product, version = match.groups()
    extra = ""
    if name == "http":
        title = re.search(r"(?is)<title[^>]*>(.*?)</title>", text[:4096])
        if title:
            extra = re.sub(r"\s+", " ", title[1]).strip()[:160]
    return Service(name=name, product=product, version=version, extrainfo=extra, method="observed")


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


def _common_name(data: bytes) -> str:
    def walk(raw: bytes, depth: int = 0) -> str:
        if depth > 8:
            return ""
        entries = list(_tlvs(raw))
        for index, (tag, value) in enumerate(entries):
            if tag == 6 and value == b"\x55\x04\x03" and index + 1 < len(entries):
                next_tag, next_value = entries[index + 1]
                if next_tag in {12, 19, 20, 22, 30}:
                    try:
                        return next_value.decode("utf-16-be" if next_tag == 30 else "utf-8")[:253]
                    except UnicodeError:
                        return ""
            if tag & 0x20:
                found = walk(value, depth + 1)
                if found:
                    return found
        return ""
    return walk(data)


def _certificate_details(der: bytes) -> tuple[tuple[str, ...], str, str, str]:
    try:
        certificate = list(_tlvs(der))
        tbs = list(_tlvs(list(_tlvs(certificate[0][1]))[0][1]))
        start = 1 if tbs[0][0] == 0xA0 else 0
        issuer = _common_name(tbs[start + 2][1])
        validity = list(_tlvs(tbs[start + 3][1]))
        subject = _common_name(tbs[start + 4][1])
        dates = [part.decode("ascii", "replace") for tag, part in validity[:2]
                 if tag in {0x17, 0x18}]
        names = (subject,) if subject else ()
        names += tuple(name for name in _certificate_names(der)
                       if name not in {issuer, subject})
        return names[:100], issuer, dates[0] if dates else "", dates[1] if len(dates) > 1 else ""
    except (IndexError, ValueError, UnicodeError):
        return (), "", "", ""
