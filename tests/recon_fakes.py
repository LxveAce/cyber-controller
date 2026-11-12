"""Stand-ins for the Recon tests: an engine the test steers, and small builders."""
from __future__ import annotations

import threading

from src.core.recon.model import Address, Host, Port, Scan
from src.core.recon.nmap_runner import NmapInfo

NMAP = NmapInfo(r"C:\Program Files (x86)\Nmap\nmap.exe", "7.95")


def host(addr: str, *ports: int) -> Host:
    return Host(status="up", reason="syn-ack", addresses=[Address(addr, "ipv4")],
                ports=[Port(protocol="tcp", port=p, state="open") for p in ports])


class Engine:
    """Stands in for both engines. It reports what the test queued, then waits to be released
    or cancelled, then returns the scan the test gave it (or raises)."""

    def __init__(self, hosts=(), lines=(), progress=None, state="done", error=None, result=None):
        self.hosts, self.lines, self.progress = list(hosts), list(lines), progress
        self.state, self.error, self.result = state, error, result
        self.entered, self.release = threading.Event(), threading.Event()
        self.calls: list[dict] = []

    def _run(self, hooks, **call) -> Scan:
        self.calls.append(call)
        for line in self.lines:
            hooks["on_output"](line)
        for found in self.hosts:
            hooks["on_host"](found)
        if self.progress is not None:
            hooks["on_progress"](self.progress)
        self.entered.set()
        while not self.release.wait(0.01):
            if hooks["should_cancel"]():
                return Scan(state="cancelled", hosts=list(self.hosts))
        if self.error is not None:
            raise self.error
        if self.result is not None:
            return self.result
        return Scan(state=self.state, hosts=list(self.hosts), hosts_up=len(self.hosts),
                    scanner="Engine 1.0", command="what the engine says it ran", elapsed_s=1.5)

    def nmap(self, command, nmap, scan_dir, **hooks) -> Scan:
        return self._run(hooks, command=command, nmap=nmap, scan_dir=scan_dir)

    def builtin(self, targets, options, *, scan_id, **hooks) -> Scan:
        return self._run(hooks, targets=targets, options=options, scan_id=scan_id)


#: A complete, minimal Nmap XML file: one host that is up, no ports.
ONE_HOST_XML = (
    b'<?xml version="1.0"?>'
    b'<nmaprun scanner="nmap" args="nmap -sn 10.0.0.5" version="7.95">'
    b'<host><status state="up" reason="echo-reply"/>'
    b'<address addr="10.0.0.5" addrtype="ipv4"/></host>'
    b'<runstats><finished time="1" elapsed="0.5" exit="success"/>'
    b'<hosts up="1" down="0" total="1"/></runstats></nmaprun>')
