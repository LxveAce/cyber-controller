from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from xml.etree.ElementTree import Element, ParseError

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import DefusedXMLParser

from .model import (
    MAX_SCRIPT_DEPTH,
    Address,
    ExtraPorts,
    Hop,
    Host,
    Hostname,
    OsClass,
    OsMatch,
    Port,
    Scan,
    Script,
    Service,
    Trace,
)
from .nmap_command import recorded_line

MAX_HOSTS = 262144
MAX_PORTS = 65536
MAX_SCRIPT_BYTES = 256 * 1024

_CHILDREN = {
    "nmaprun": {"host", "prescript", "postscript", "runstats", "taskprogress"},
    "host": {"status", "address", "hostnames", "ports", "os", "uptime", "distance",
             "trace", "hostscript"},
    "hostnames": {"hostname"}, "ports": {"port", "extraports"},
    "extraports": {"extrareasons"}, "port": {"state", "service", "script"},
    "service": {"cpe"}, "os": {"osmatch", "osfingerprint"},
    "osmatch": {"osclass"}, "osclass": {"cpe"}, "trace": {"hop"},
    "hostscript": {"script"}, "prescript": {"script"}, "postscript": {"script"},
    "script": {"elem", "table"}, "table": {"elem", "table"},
    "runstats": {"finished", "hosts"},
}


class NmapXmlError(ValueError):
    pass


@dataclass(frozen=True)
class Progress:
    task: str = ""
    percent: float | None = None
    remaining_s: float | None = None


def _structured(element: Element):
    if element.tag == "elem":
        return element.text or ""
    children = list(element)
    keys = [child.get("key") for child in children]
    if children and None not in keys and len(set(keys)) == len(keys):
        return {key: _structured(child) for key, child in zip(keys, children)}
    return [{key: _structured(child)} if key is not None else _structured(child)
            for key, child in zip(keys, children)]


def _scripts(element: Element) -> list[Script]:
    return [Script(item.get("id", ""), item.get("output", ""),
                   _structured(item) if len(item) else None)
            for item in element.findall("script")]


class NmapXmlFeed:
    def __init__(self):
        self._scan = Scan()
        self._progress: Progress | None = None
        self._stack: list[Element | None] = []
        self._root_seen = False
        self._root_done = False
        self._broken = False
        self._closed = False
        self._ports = 0
        self._hosts_not_kept = 0
        self._script_bytes: int | None = None
        self._script_depth = 0
        self._parser = DefusedXMLParser(target=self, forbid_entities=True, forbid_external=True)

    @property
    def progress(self) -> Progress | None:
        return self._progress

    def _warn(self, message: str):
        if message not in self._scan.warnings:
            self._scan.warnings.append(message)

    def _number(self, element: Element, attr: str, convert=int):
        value = element.get(attr)
        if value is None:
            return None
        try:
            number = convert(value)
            if convert is float and not math.isfinite(number):
                raise ValueError
            return number
        except (ValueError, OverflowError):
            self._warn(f"Invalid number in {element.tag}.{attr}: {value[:80]!r}.")
            return None

    def _timestamp(self, element: Element, attr: str):
        value = self._number(element, attr, float)
        if value is None:
            return None
        try:
            return datetime.fromtimestamp(value, timezone.utc).isoformat()
        except (ValueError, OverflowError, OSError):
            self._warn(f"Timestamp outside the supported range in {element.tag}.{attr}.")
            return None

    def _text(self, value: str) -> str:
        if self._script_bytes is None:
            return value
        encoded = value.encode("utf-8")
        remaining = MAX_SCRIPT_BYTES - self._script_bytes
        if len(encoded) > remaining:
            self._warn(f"The script text limit of {MAX_SCRIPT_BYTES} bytes was reached.")
            value = encoded[:remaining].decode("utf-8", errors="ignore")
            self._script_bytes = MAX_SCRIPT_BYTES
        else:
            self._script_bytes += len(encoded)
        return value

    def start(self, tag: str, attrs: dict):
        if not self._stack:
            if self._root_seen or tag != "nmaprun":
                raise NmapXmlError("This file does not have an Nmap XML root.")
            self._root_seen = True
            element = Element(tag, attrs)
            self._scan.command = recorded_line(element.get("args", ""))
            self._scan.scanner = " ".join(filter(None, (
                element.get("scanner", ""), element.get("version", ""),
            )))
            self._scan.started_at = self._timestamp(element, "start")
        else:
            parent = self._stack[-1]
            if parent is None or tag not in _CHILDREN.get(parent.tag, set()):
                self._stack.append(None)
                return
            if tag == "host":
                # The hosts are the answer to what the person asked: the first ones stay, and
                # a host that comes when the list is full is counted, also one a file cuts off.
                if len(self._scan.hosts) >= MAX_HOSTS:
                    self._hosts_not_kept += 1
                    self._stack.append(None)
                    return
                self._ports = 0
            if tag == "port":
                if self._ports >= MAX_PORTS:
                    self._warn(f"The port limit of {MAX_PORTS} per host was reached.")
                    self._stack.append(None)
                    return
                self._ports += 1
            if tag == "script":
                self._script_bytes = 0
                attrs = {**attrs, "output": self._text(attrs.get("output", ""))}
            elif tag in {"table", "elem"}:
                if self._script_depth >= MAX_SCRIPT_DEPTH:
                    self._warn(
                        f"Script output nested deeper than {MAX_SCRIPT_DEPTH} levels was cut.",
                    )
                    self._stack.append(None)
                    return
                self._script_depth += 1
                if "key" in attrs:
                    attrs = {**attrs, "key": self._text(attrs["key"])}
            element = Element(tag, attrs)
            parent.append(element)
        self._stack.append(element)

    def data(self, value: str):
        if self._stack and (element := self._stack[-1]) is not None:
            if element.tag in {"elem", "cpe"}:
                element.text = (element.text or "") + self._text(value)

    def end(self, tag: str):
        element = self._stack.pop()
        if element is None:
            return
        if tag == "host":
            self._scan.hosts.append(self._host(element))
        elif tag == "prescript":
            self._scan.pre_scripts.extend(_scripts(element))
        elif tag == "postscript":
            self._scan.post_scripts.extend(_scripts(element))
        elif tag == "taskprogress":
            self._progress = Progress(element.get("task", ""),
                                      self._number(element, "percent", float),
                                      self._number(element, "remaining", float))
        elif tag == "runstats":
            self._stats(element)
        elif tag == "script":
            self._script_bytes = None
        elif tag in {"table", "elem"}:
            self._script_depth -= 1
        elif tag == "nmaprun":
            self._root_done = True
        if self._stack and self._stack[-1] is not None and self._stack[-1].tag == "nmaprun":
            self._stack[-1].remove(element)

    def _host(self, element: Element) -> Host:
        host = Host(started_at=self._number(element, "starttime"),
                    ended_at=self._number(element, "endtime"))
        for item in element:
            if item.tag == "status":
                host.status, host.reason = item.get("state", "unknown"), item.get("reason", "")
            elif item.tag == "address":
                host.addresses.append(Address(item.get("addr", ""), item.get("addrtype", ""),
                                              item.get("vendor", "")))
            elif item.tag == "hostnames":
                host.hostnames = [Hostname(child.get("name", ""), child.get("type", ""))
                                  for child in item]
            elif item.tag == "ports":
                host.ports = [self._port(child) for child in item.findall("port")]
                host.extraports = [ExtraPorts(
                    child.get("state", ""), self._number(child, "count"),
                    [{"reason": reason.get("reason", ""), "count": self._number(reason, "count")}
                     for reason in child],
                ) for child in item.findall("extraports")]
            elif item.tag == "os":
                host.os_matches = [OsMatch(
                    match.get("name", ""), self._number(match, "accuracy"),
                    [OsClass(cls.get("type", ""), cls.get("vendor", ""), cls.get("osfamily", ""),
                             cls.get("osgen", ""), self._number(cls, "accuracy"),
                             [cpe.text or "" for cpe in cls]) for cls in match],
                ) for match in item.findall("osmatch")]
                fingerprint = item.find("osfingerprint")
                if fingerprint is not None:
                    host.os_fingerprint = fingerprint.get("fingerprint", "")
            elif item.tag == "uptime":
                host.uptime_s = self._number(item, "seconds")
                host.last_boot = item.get("lastboot", "")
            elif item.tag == "distance":
                host.distance = self._number(item, "value")
            elif item.tag == "trace":
                host.trace = Trace(item.get("proto", ""), self._number(item, "port"), [
                    Hop(self._number(hop, "ttl"), hop.get("ipaddr", ""),
                        self._number(hop, "rtt", float), hop.get("host", "")) for hop in item
                ])
            elif item.tag == "hostscript":
                host.scripts = _scripts(item)
        return host

    def _port(self, element: Element) -> Port:
        port = Port(protocol=element.get("protocol", ""), port=self._number(element, "portid"))
        state = element.find("state")
        if state is not None:
            port.state, port.reason = state.get("state", ""), state.get("reason", "")
            port.reason_ttl = self._number(state, "reason_ttl")
        service = element.find("service")
        if service is not None:
            port.service = Service(**{name: service.get(name, "") for name in (
                "name", "product", "version", "extrainfo", "ostype", "hostname", "devicetype",
                "tunnel", "method",
            )}, conf=self._number(service, "conf"), cpe=[cpe.text or "" for cpe in service])
        port.scripts = _scripts(element)
        return port

    def _stats(self, element: Element):
        finished = element.find("finished")
        if finished is not None:
            self._scan.state = "failed" if finished.get("exit") == "error" else "done"
            self._scan.message = finished.get("errormsg", "")
            self._scan.finished_at = self._timestamp(finished, "time")
            self._scan.elapsed_s = self._number(finished, "elapsed", float)
        hosts = element.find("hosts")
        if hosts is not None:
            for attr in ("up", "down", "total"):
                setattr(self._scan, f"hosts_{attr}", self._number(hosts, attr))

    def feed(self, data: bytes) -> list[Host]:
        if self._closed:
            raise NmapXmlError("The Nmap XML reader has already been closed.")
        count = len(self._scan.hosts)
        if not self._broken:
            try:
                self._parser.feed(data)
            except DefusedXmlException as error:
                raise NmapXmlError(
                    "Nmap XML containing entities or external references is refused.",
                ) from error
            except ParseError as error:
                if not self._root_seen:
                    raise NmapXmlError("This file is not readable Nmap XML.") from error
                self._broken = True
        return self._scan.hosts[count:]

    def close(self) -> Scan:
        if self._closed:
            return self._scan
        self._closed = True
        try:
            if not self._broken:
                self._parser.close()
        except DefusedXmlException as error:
            raise NmapXmlError(
                "Nmap XML containing entities or external references is refused.",
            ) from error
        except ParseError:
            self._broken = True
        if not self._root_seen:
            raise NmapXmlError("This file is not readable Nmap XML.")
        if self._broken or not self._root_done or self._scan.state == "running":
            self._scan.state = "interrupted"
            self._warn("The Nmap XML output ended early; completed hosts were kept.")
        if self._hosts_not_kept:
            self._warn(f"The host limit of {MAX_HOSTS:,} was reached. The first {MAX_HOSTS:,} "
                       f"hosts are kept. Hosts not kept: {self._hosts_not_kept:,}.")
        self._stack.clear()
        return self._scan


def parse_nmap_xml(data: bytes) -> Scan:
    feed = NmapXmlFeed()
    for offset in range(0, len(data), 65536):
        feed.feed(data[offset:offset + 65536])
    return feed.close()
