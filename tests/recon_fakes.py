"""Stand-ins for the Recon tests: an engine the test steers, and small builders."""
from __future__ import annotations

import errno
import sys
import threading
from types import SimpleNamespace

import pytest

from src.core.recon import service as service_module
from src.core.recon.model import Address, Host, Port, Scan
from src.core.recon.nmap_runner import NmapInfo
from src.core.recon.radio import BoardInfo, RadioRefused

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


# What a board prints in answer to a command, as the parser hands it on: (event type, data, line).
SCANALL_START = "Scanning for APs and Stations. Stop with stopscan"
BLUETOOTH_START = "StartingBluetooth scan. Stop with stopscan"
STOP_LINE = "Stopping WiFi tran/recv"
BOARD = BoardInfo("SIM7", "v1.20.0")


class Clock:
    """Time that passes a little at each look, so that no wait takes a wait's time."""

    def __init__(self, step: float = 0.01) -> None:
        self.now, self.step, self.looks = 0.0, step, 0

    def __call__(self) -> float:
        self.now += self.step
        self.looks += 1
        assert self.looks < 200_000, "the job went on waiting and did not end"
        return self.now


windows_only = pytest.mark.skipif(sys.platform != "win32",
                                  reason="only Windows refuses to replace a file that is open")


class StoreWrites:
    """Stands between the service and one write of its store, *name*. *measure* is called with
    what each try is handed and says what of it the test looks at: ``handed`` has that for every
    try, ``written`` for the tries the store took. The tries numbered in *refuse* (from 1) are
    refused, for a test that holds no file, with an error of the system or with *error* when
    one is given. *after_try* is called with the number of tries so far once a try is over."""

    def __init__(self, store, name, measure, after_try=None, refuse=(), error=None):
        self.handed, self.written = [], []
        self.after_try, self.refuse, self._measure = after_try, refuse, measure
        self._error = error or OSError(errno.ENOSPC, "There is not enough space on the disk")
        self._write = getattr(store, name)
        setattr(store, name, self)

    def __call__(self, *args, **kwargs):
        what = self._measure(*args, **kwargs)
        self.handed.append(what)
        try:
            if len(self.handed) in self.refuse:
                raise self._error
            self._write(*args, **kwargs)
            self.written.append(what)
        finally:
            if self.after_try:
                self.after_try(len(self.handed))


def waits_not_made(monkeypatch) -> list:
    """The waits the service makes between two tries are noted in the list and not made."""
    made = []
    monkeypatch.setattr(service_module, "time", SimpleNamespace(sleep=made.append))
    return made


def echo(command: str) -> tuple:
    return ("info", {"message": "#" + command}, "#" + command)


def ap_row(bssid="02:00:00:aa:bb:01", name="HomeNet", rssi=-52, channel=6) -> tuple:
    return ("ap_found", {"bssid": bssid, "ssid": name, "rssi": rssi, "channel": channel},
            f"{rssi} Ch: {channel} {bssid} ESSID: {name} 11 04")


def station_row(mac="02:00:00:cc:dd:01", ap="02:00:00:aa:bb:01") -> tuple:
    return ("client_found", {"client_mac": mac, "ap_mac": ap}, f"1: ap: {ap} -> sta: {mac}")


# A scan of the joined network, as the parser hands its lines on.
OWN_LEASE = [("net_self", {"ip": "192.168.1.50"}, "IP address: 192.168.1.50"),
             ("net_self", {"gateway": "192.168.1.1"}, "Gateway: 192.168.1.1"),
             ("net_self", {"netmask": "255.255.255.0"}, "Netmask: 255.255.255.0"),
             ("net_self", {"mac": "02:00:00:11:22:33"}, "MAC: 02:00:00:11:22:33")]
NET_START_LINES = {"ping": "StartingPing Scan. Stop with stopscan",
                   "arp": "StartingARP Scan. Stop with stopscan",
                   "service": "Startingport scan. Stop with stopscan",
                   "ports": "StartingSelected: {address}. Stop with stopscan"}


def net_started(command: str, scan: str, lease=OWN_LEASE, **more) -> list[tuple]:
    """What a joined board prints when it takes *command* and starts *scan*."""
    line = NET_START_LINES[scan].format(**more)
    return [echo(command), ("net_scan_started", {"scan": scan, **more}, line), *lease]


def host_up(ip: str, by: str = "ping") -> tuple:
    return ("net_host_up", {"ip": ip, "by": by}, ip)


def port_open(ip: str, port: int) -> tuple:
    return ("net_port_open", {"ip": ip, "port": port}, f"{ip}: {port}")


def port_progress(ip: str, port: int) -> tuple:
    return ("net_progress", {"ip": ip, "port": port}, f"Checking IP: {ip} Port: {port}")


def listed(index: int, ip: str) -> tuple:
    return ("net_list_row", {"index": index, "ip": ip}, f"[{index}] {ip}")


class FakeBoards:
    """Boards for the radio tests. A command the app sends is answered at once with the lines
    the test gave for it, and the test can make a board print more with :meth:`hear`."""

    def __init__(self, *boards: BoardInfo) -> None:
        self.boards = list(boards) or [BOARD]
        self.sent: list[tuple[str, str]] = []
        self.answers = {
            "scanall": [echo("scanall"),
                        ("ap_list_restarted", {"cause": "scanall"}, SCANALL_START)],
            "sniffbt": [echo("sniffbt"), ("scan_started", {"scan": "bluetooth"}, BLUETOOTH_START)],
            "stopscan": [echo("stopscan"), ("scan_stopped", {}, STOP_LINE)],
        }
        #: Commands the app's gated send refuses, each with the reason it gives.
        self.refuse: dict[str, str] = {}
        self.is_connected = True
        self.asked = 0
        self.watchers: dict[str, list] = {}
        #: The reads of each port that held a byte. Each line the board prints is one.
        self.reads: dict[str, int] = {}

    def list(self) -> list[BoardInfo]:
        return list(self.boards)

    def send(self, port: str, command: str) -> None:
        if command in self.refuse:
            raise RadioRefused(self.refuse[command])
        self.sent.append((port, command))
        for parsed in self.answers.get(command, []):
            self.hear(port, *parsed)

    def watch(self, port: str, heard):
        self.watchers.setdefault(port, []).append(heard)
        return lambda: self.watchers[port].remove(heard)

    def connected(self, port: str) -> bool:
        # Each poll advances the count so a survey that never ends fails instead of hanging.
        self.asked += 1
        assert self.asked < 200_000, "the job went on and did not end"
        return self.is_connected

    def heard_at(self, port: str) -> int | None:
        return self.reads.get(port)

    def hear(self, port: str, event_type: str, data, line: str) -> None:
        """The board on *port* prints *line*, which the parser read as *event_type*."""
        self.reads[port] = self.reads.get(port, 0) + 1
        for heard in list(self.watchers.get(port, [])):
            heard(event_type, data, line)

    def watched(self) -> int:
        return sum(len(heard) for heard in self.watchers.values())
