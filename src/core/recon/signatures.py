from __future__ import annotations

import re
from dataclasses import dataclass

from .model import Service


@dataclass(frozen=True)
class TlsInfo:
    common_name: str = ""
    dns_names: tuple[str, ...] = ()
    ip_addresses: tuple[str, ...] = ()


_GREETINGS = (
    ("ssh", re.compile(rb"^SSH-\d+\.\d+-")),
    ("ftp", re.compile(rb"^220[^\r\n]*(?:FTP|vsFTPd|ProFTPD|FileZilla)", re.I)),
    ("smtp", re.compile(rb"^220[^\r\n]*SMTP", re.I)),
    ("pop3", re.compile(rb"^\+OK[^\r\n]*(?:POP3|Dovecot|Cyrus)", re.I)),
    ("imap", re.compile(rb"^\* (?:OK|PREAUTH)\b", re.I)),
    ("vnc", re.compile(rb"^RFB \d{3}\.\d{3}")),
    ("telnet", re.compile(rb"^\xff[\xfb-\xfe].", re.S)),
    ("redis", re.compile(rb"^-(?:DENIED[^\r\n]*Redis|NOAUTH\b)", re.I)),
)
_PRODUCTS = (
    re.compile(r"\b(vsFTPd|ProFTPD|FileZilla|Exim)[ /]([\w.+-]+)", re.I),
    re.compile(r"\b(Postfix|Dovecot|Cyrus)(?:[ /](\d[\w.+-]*))?", re.I),
    re.compile(r"\b(Redis)(?:[ /](\d[\w.+-]*))?", re.I),
)


def identify(port: int, greeting: bytes, http: bytes | None, tls: TlsInfo | None) -> Service | None:
    response = http or greeting
    tunnel = "ssl" if tls is not None else ""
    if re.match(rb"^HTTP/\d(?:\.\d)? \d{3}\b", response):
        service = Service(name="http", method="probed", tunnel=tunnel)
        headers = response.partition(b"\r\n\r\n")[0]
        server = re.search(rb"^Server:[ \t]*([^\r\n]*)", headers, re.I | re.M)
        if server and server[1].strip():
            token = server[1].decode("utf-8", errors="replace").strip().split()[0]
            service.product, _, service.version = token.partition("/")
        return service
    if len(greeting) > 5 and greeting[4] == 10:
        version = greeting[5:].split(b"\0", 1)[0].decode("ascii", errors="replace")
        if re.match(r"\d+\.\d+\.\d+", version):
            service = Service(name="mysql", version=version, method="probed", tunnel=tunnel)
            maria = re.search(r"(?:5\.5\.5-)?(\d+\.\d+\.\d+)[^\s]*-MariaDB", version)
            if maria:
                service.product, service.version = "MariaDB", maria[1]
            return service
    for name, pattern in _GREETINGS:
        if not pattern.search(greeting):
            continue
        if name == "redis" and greeting.startswith(b"-NOAUTH") and port != 6379:
            continue
        service = Service(name=name, method="probed", tunnel=tunnel)
        text = greeting.decode("utf-8", errors="replace")
        if name == "ssh":
            tokens = text.split("-", 2)[2].split()
            software = tokens[0] if tokens else ""
            match = re.match(r"([^_/]+)[_/](.+)", software)
            if match:
                service.product, service.version = match.groups()
            else:
                service.product = software
        elif name == "vnc":
            service.version = text[4:11]
        else:
            for product in _PRODUCTS:
                match = product.search(text)
                if match:
                    service.product = match[1]
                    service.version = match[2] or ""
                    break
        return service
    if tls is not None:
        return Service(name="ssl", tunnel="ssl", method="probed")
    return None
