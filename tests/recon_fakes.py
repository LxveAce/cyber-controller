"""Stand-ins for the Recon tests: an engine the test steers, and small builders."""
from __future__ import annotations

import threading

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


def echo(command: str) -> tuple:
    return ("info", {"message": "#" + command}, "#" + command)


def ap_row(bssid="02:00:00:aa:bb:01", name="HomeNet", rssi=-52, channel=6) -> tuple:
    return ("ap_found", {"bssid": bssid, "ssid": name, "rssi": rssi, "channel": channel},
            f"{rssi} Ch: {channel} {bssid} ESSID: {name} 11 04")


def station_row(mac="02:00:00:cc:dd:01", ap="02:00:00:aa:bb:01") -> tuple:
    return ("client_found", {"client_mac": mac, "ap_mac": ap}, f"1: ap: {ap} -> sta: {mac}")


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
        # A survey asks this at each look at its board, so the count is how long it has gone
        # on. One that never ends fails here and does not leave its test waiting for ever.
        self.asked += 1
        assert self.asked < 200_000, "the survey went on listening and did not end"
        return self.is_connected

    def hear(self, port: str, event_type: str, data, line: str) -> None:
        """The board on *port* prints *line*, which the parser read as *event_type*."""
        for heard in list(self.watchers.get(port, [])):
            heard(event_type, data, line)

    def watched(self) -> int:
        return sum(len(heard) for heard in self.watchers.values())
