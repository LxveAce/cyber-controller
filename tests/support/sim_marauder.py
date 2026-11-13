"""A model of the ESP32 Marauder command line, for tests: enough of it to be identified and to
watch a scan. It transmits nothing and listens to nothing. The air is a list a test gives it.

Written from the firmware source at v1.20.0 (511bb3694d0c4dc064888e762bde44fcc9b7f48a):
``CommandLine.cpp`` (called CL below) and ``WiFiScan.cpp`` (WS). The build modelled has
Bluetooth and no SD card, no GPS and no CSI motion, which decides the lines of ``help``. It
has no screen unless a test asks for one, and a screen changes what reaches the serial port:
a build without one prints a Bluetooth row with no line end (WS:1455-1469).

What it knows: the banner, the echo of each command, the prompt, ``help``, ``scanall``,
``sniffbt`` with no type, ``stopscan``, and the rows those two scans print. On a network a test
gives it (:class:`Lan`) it also knows ``pingscan``, ``arpscan``, ``portscan`` and ``list -i``.
Every other command is echoed and kept in ``unmodelled``, so a test that leaned on one can see
that the model did nothing with it. ``join`` is one of those: a board is on a network from the
start or not at all.

How long the board waits for an address that does not answer a ping, or for a port that takes
no connection, is decided in libraries that are not in the firmware's repository. Here both are
numbers a test gives.
"""
from __future__ import annotations

import ipaddress
from collections.abc import Iterator
from dataclasses import dataclass

from tests.support.sim_gate import Printed

VERSION = "v1.20.0"
# CL:62-66. Each println carries line ends of its own.
BANNER = ("", "", "--------------------------------", "",
          "         ESP32 Marauder      ", "",
          "            " + VERSION, "",
          "       By: justcallmekoko", "",
          "--------------------------------", "", "")
SCANALL_START = "Scanning for APs and Stations. Stop with stopscan"      # CL:985-986
BLUETOOTH_START = "StartingBluetooth scan. Stop with stopscan"           # CL:252-255, 1391
STOP_LINE = "Stopping WiFi tran/recv"                                    # CL:392
# CL:252-255 prints "Starting", the scan's name and ". Stop with stopscan". The names are at
# CL:1560, 1566, 1630 and 1658.
PING_START = "StartingPing Scan. Stop with stopscan"
ARP_START = "StartingARP Scan. Stop with stopscan"
SERVICE_START = "Startingport scan. Stop with stopscan"
PORTS_START = "StartingSelected: {}. Stop with stopscan"
PING_BANNER = "Starting Ping Scan with..."                               # WS:3911
ARP_BANNER = "Starting ARP Scan with..."                                 # WS:3913
PORT_BANNER = "Starting Port Scan with..."                               # WS:3997
SERVICE_PORTS = {"SSH": 22, "TELNET": 23, "SMTP": 25, "DNS": 53, "HTTP": 80, "HTTPS": 443,
                 "RDP": 3389}                                            # WS:11744-11757
MAX_PORT = 65535                                                         # WiFiScan.h:206
ANSWER_SECONDS = 0.01    # an address that answers, or a port that takes a connection
READ_SECONDS = 1.0     # Stream's default timeout: readStringUntil gives up on a line with no LF

# CL:277-369, with the texts of CommandLine.h:145-235.
HELP = (
    '============ Commands ============',
    'channel [-s <channel>]',
    'settings [-s <setting> enable/disable>]/[-r]',
    'geofence list/set <1-5> <lat> <lon> <0.1-1.0 mi> "<name>"/clear <1-5>',
    'clearlist -a/-c/-s',
    'reboot',
    'update -s/-w',
    'ls <directory>',
    'protocolinfo [--machine <transaction-id>]',
    'led -s <hex color>/-p <rainbow>',
    'gpsdata',
    'gps [-t] [-g] <fix/sat/lon/lat/alt/date/accuracy/text/nmea>',
    '    [-n] <native/all/gps/glonass/galileo/navic/qzss/beidou>',
    '         [-b = use BD vs GB for beidou]',
    'nmea',
    'gpspoi -s/-m/-e',
    'gpstracker -c <start/stop>',
    'recon wifi|ble|status|stop',
    'evilportal [-c start [-w html.html]/sethtml <html.html>]',
    'karma -p <index>',
    'packetcount',
    'pingscan',
    'arpscan [-f]',
    'portscan [-a -t <ip index>]/[-s <ssh/telnet/dns/http/smtp/https/rdp>]',
    ('foxhunt -w <ap>/-s <ap> <station>/-b <ble>/-t <findmy>/-f <flipper>/-p '
     '<pineapple>/-m <multissid>'),
    'scanall',
    'sniffraw',
    'sniffbeacon',
    'sniffprobe',
    'sniffpwn',
    'sniffpinescan',
    'sniffmultissid',
    'sniffdeauth',
    'sniffpmkid [-c <channel>][-d][-l]',
    'sniffsae',
    'remoteid <scan/list/track/clear> [index]',
    'stopscan [-f]',
    'mactrack',
    ('attack -t <quiet/csa/sae/beacon [-l/-r/-a]/deauth [-c]/[-s <src mac>] [-d <dst '
     'mac>]/probe/rickroll/badmsg [-c]/sleep [-c]>'),
    'info [-a <index>]',
    'list -s',
    'list -a',
    'list -c',
    'list -t',
    'list -i',
    'list -p',
    'list -b',
    'list -f',
    'list -x',
    'list -m',
    'select -a/-s/-c <index (comma separated)>/-f "equals <String> or contains <String>"',
    'ssid -a [-g <count>/-n <name>]',
    'ssid -r <index>',
    'save -a/-s',
    'load -a/-s',
    'join -a <index> -p <password>/-s',
    'randapmac',
    'randstamac',
    'cloneapmac [-a <index>]',
    'clonestamac [-s <index>]',
    'add -a -b <mac> [-ch <channel>] [-e <ssid>]',
    'add -c -b <mac> -ap <ap_index>',
    'upload -d <wdg/wigle/both>',
    'sniffbt [-t] <airtag/ibeacon/flipper/flock/meta>',
    'blespam -t <sourapple/applejuice/google/samsung/windows/flipper/all>',
    'findmy -t <index>',
    'spoofat -t <index>',
    'sniffskim',
    'brightness [-c cycle] [-s <0-9>]',
    '==================================',
)


@dataclass(frozen=True)
class AccessPoint:
    """A beacon in the air. *kept* is False when the board has no memory left for it: the row is
    then printed without the two capability bytes and the access point is not put in the list
    (WS:7631-7676)."""

    bssid: str
    name: str
    channel: int
    rssi: int
    capability: tuple[int, int] = (0x11, 0x04)
    kept: bool = True


@dataclass(frozen=True)
class Station:
    """A data frame between a station and an access point. *from_ap* is its direction."""

    mac: str
    ap: str
    from_ap: bool = True


@dataclass(frozen=True)
class Advert:
    """A Bluetooth advertisement. One with no *name* is printed by its address (WS:1443-1452)."""

    address: str
    rssi: int
    name: str = ""


#: What a scan hears when a test gives no air of its own. The addresses are made up.
QUIET_STREET = (
    AccessPoint("02:00:00:aa:bb:01", "HomeNet", 6, -52),
    AccessPoint("02:00:00:aa:bb:02", "Cafe Guest", 11, -61, capability=(0x1A, 0xFF)),
    Station("02:00:00:cc:dd:01", ap="02:00:00:aa:bb:01"),
    AccessPoint("02:00:00:aa:bb:04", "", 3, -80),
    Station("02:00:00:cc:dd:02", ap="02:00:00:aa:bb:02", from_ap=False),
)
#: What a Bluetooth scan hears when a test gives it nothing of its own. The second one has no
#: name, and the third is the first heard again.
NEARBY = (
    Advert("02:00:00:ee:ff:01", -60, "Tracker"),
    Advert("02:00:00:ee:ff:02", -72),
    Advert("02:00:00:ee:ff:01", -58, "Tracker"),
)


@dataclass(frozen=True)
class LanHost:
    """An address on the network that is in use. It answers an ARP request. *ping* is whether
    it answers a ping, and *open_ports* are the TCP ports that take a connection."""

    ip: str
    ping: bool = True
    open_ports: tuple[int, ...] = ()


@dataclass(frozen=True)
class Lan:
    """The network the board has joined: its own lease, and the addresses in use on it."""

    ip: str = "192.168.1.50"
    gateway: str = "192.168.1.1"
    netmask: str = "255.255.255.0"
    mac: str = "02:00:00:11:22:33"
    hosts: tuple[LanHost, ...] = ()

    def addresses(self) -> list[str]:
        """Every host address of the subnet in order, without the board's own
        (utils.h:220-230, WS:11541-11550)."""
        subnet = ipaddress.ip_network(f"{self.ip}/{self.netmask}", strict=False)
        return [str(address) for address in subnet.hosts() if str(address) != self.ip]

    def host(self, ip: str) -> LanHost | None:
        return next((host for host in self.hosts if host.ip == ip), None)


#: A small network for a test that gives none of its own. The addresses are made up.
HOME_LAN = Lan(netmask="255.255.255.224", ip="192.168.1.20", hosts=(
    LanHost("192.168.1.1", open_ports=(53, 80, 443)),
    LanHost("192.168.1.7", open_ports=(22, 8080)),
    LanHost("192.168.1.12", ping=False, open_ports=(80,)),      # answers ARP and no ping
))


class Marauder:
    """The command line, and a scan that hears *air* in order, one sighting every
    *row_seconds*. A Bluetooth scan hears *adverts* instead. ``access_points`` is the board's
    list: a position in it is the number the board's own commands take. *screen* is whether
    the build has one.

    *lan* is the network the board has joined, or None when it has joined none. *ping_seconds*
    is how long it waits for an address that does not answer a ping, and *connect_seconds* how
    long for a port that takes no connection."""

    def __init__(self, air=QUIET_STREET, *, adverts=NEARBY, row_seconds: float = 0.4,
                 screen: bool = False, lan: Lan | None = None, ping_seconds: float = 1.0,
                 connect_seconds: float = 0.1) -> None:
        self.air = tuple(air)
        self.adverts = tuple(adverts)
        self.row_seconds = row_seconds
        self.screen = screen
        self.lan = lan
        self.ping_seconds = ping_seconds
        self.connect_seconds = connect_seconds
        #: The addresses the last ping or ARP sweep found. A position in it is the number
        #: `portscan -a -t` takes.
        self.ip_list: list[str] = []
        self._on_network = False      # the scan that runs is one of the joined network
        self._net: Iterator[tuple[float, list[str]]] | None = None   # its steps still to come
        self._net_step: tuple[float, list[str]] | None = None
        self._net_at = 0.0
        self.access_points: list[AccessPoint] = []
        self.stations: list[Station] = []
        self.ble_devices: list[Advert] = []
        self.scanning = False
        self._bluetooth = False       # the scan that runs is the Bluetooth one
        self._held = ""               # printed with no line end, in front of the next line
        #: Commands that were echoed and otherwise ignored, because the model does not know them.
        self.unmodelled: list[str] = []
        self._line = bytearray()
        self._line_since = 0.0
        self._prompt = False
        self._scan_started = 0.0
        self._heard = 0

    def power_on(self, now: float) -> list[Printed]:
        """Boot. Both lists are in memory only, so they start empty (CL:62-68)."""
        self.access_points, self.stations, self.ble_devices = [], [], []
        self.scanning, self._heard, self._prompt, self._held = False, 0, False, ""
        self.ip_list, self._net, self._net_step, self._on_network = [], None, None, False
        self._line.clear()
        out = [self._print(now, text) for text in BANNER]
        self._prompt = True
        return out

    def write(self, data: bytes, now: float) -> list[Printed]:
        out = self.due(now)
        for byte in data:
            if byte == 0x0A:
                line, self._line = bytes(self._line), bytearray()
                out += self._run(line, now)
            else:
                if not self._line:
                    self._line_since = now
                self._line.append(byte)
        return out

    def due(self, now: float) -> list[Printed]:
        out: list[Printed] = []
        if self._line and now - self._line_since >= READ_SECONDS:
            line, self._line = bytes(self._line), bytearray()
            out += self._run(line, self._line_since + READ_SECONDS)
        while self._net is not None:
            if self._net_step is None:
                self._net_step = next(self._net, None)
                if self._net_step is None:
                    self._net = None        # finished. The firmware prints nothing for it
                    break
            seconds, lines = self._net_step
            if self._net_at + seconds > now:
                break
            self._net_at += seconds
            out += [self._print(self._net_at, line) for line in lines]
            self._net_step = None
        air = () if self._on_network else self.adverts if self._bluetooth else self.air
        while self.scanning and self._heard < len(air):
            at = self._scan_started + (self._heard + 1) * self.row_seconds
            if at > now:
                break
            seen = air[self._heard]
            self._heard += 1
            out += self._hear(seen, at)
        return out

    # ── one command ───────────────────────────────────────────────────

    def _run(self, raw: bytes, at: float) -> list[Printed]:
        text = raw.decode("utf-8", "replace").strip()                # CL:74-78: read to LF, trim
        if not text:
            return []                                                # CL:265, 85: nothing at all
        out = [self._print(at, "#" + text)]                          # CL:270
        command = text.split(" ")[0]
        if command == "help":
            out += [self._print(at, line) for line in HELP]
        elif command == "stopscan":
            self.scanning = self._on_network = False
            self._net = self._net_step = None
            if self.screen:
                out.append(self._print(at, "0"))                     # WS:3352: its buffer's size
            out.append(self._print(at, STOP_LINE))                   # CL:374-392
        elif command == "scanall":
            if not self.scanning:                                    # CL:759: not while one runs
                out.append(self._print(at, SCANALL_START))
                self.access_points = []                              # WS:4410: a new list
                self.scanning, self._scan_started, self._heard = True, at, 0
                self._bluetooth = False
        elif text == "sniffbt":                                      # CL:1363-1391, no -t
            if not self.scanning:
                out.append(self._print(at, BLUETOOTH_START))
                self.scanning, self._scan_started, self._heard = True, at, 0
                self._bluetooth = True
        elif text == "list -i":                                      # CL:1715-1718
            out += [self._print(at, f"[{number}] {address}")
                    for number, address in enumerate(self.ip_list)]
        elif command in ("pingscan", "arpscan", "portscan"):
            out += self._net_scan(command, text.split(" ")[1:], at)
        else:
            self.unmodelled.append(text)
        self._prompt = True                                          # CL:85-86: "> ", no line end
        return out

    # ── a scan of the joined network ─────────────────────────────────────────

    def _net_scan(self, command: str, words: list[str], at: float) -> list[Printed]:
        """CL:1557-1660. A board that has joined no network does nothing with these. One that
        has starts the scan whatever else it was doing."""
        if self.lan is None:
            return []
        if command == "pingscan":
            start, banner, steps = PING_START, PING_BANNER, self._ping_sweep()
            self.ip_list = []                                        # WS:3909
        elif command == "arpscan":
            start, banner, steps = ARP_START, ARP_BANNER, self._arp_sweep()
            self.ip_list = []
        elif "-t" in words:                                          # CL:1622-1633
            number = words[words.index("-t") + 1:][:1]
            at_list = int(number[0]) if number and number[0].isdigit() else 0   # toInt()
            if at_list >= len(self.ip_list) or "-a" not in words:
                return []
            address = self.ip_list[at_list]
            start, banner = PORTS_START.format(address), PORT_BANNER
            steps = self._all_ports(address)
        else:                                                        # CL:1640-1660
            name = (words[words.index("-s") + 1:][:1] or [""])[0].upper() if "-s" in words else ""
            if name not in SERVICE_PORTS:
                return []
            start, banner = SERVICE_START, PORT_BANNER
            steps = self._service_sweep(SERVICE_PORTS[name])
        self.scanning, self._bluetooth, self._on_network = True, False, True
        self._net, self._net_step, self._net_at = steps, None, at
        own = (f"IP address: {self.lan.ip}", f"Gateway: {self.lan.gateway}",
               f"Netmask: {self.lan.netmask}", f"MAC: {self.lan.mac.upper()}")    # WS:2372-2379
        return [self._print(at, line) for line in (start, banner, *own)]

    def _ping_sweep(self) -> Iterator[tuple[float, list[str]]]:
        """WS:11719-11740. One ping for each address, and a line for each that answers."""
        for address in self.lan.addresses():
            host = self.lan.host(address)
            if host is not None and host.ping:
                self.ip_list.append(address)
                yield ANSWER_SECONDS, [address]
            else:
                yield self.ping_seconds, []

    def _arp_sweep(self) -> Iterator[tuple[float, list[str]]]:
        """WS:11636-11710. A request and 100 ms for each address. After every tenth, 250 ms
        more and a line for each of the ten that is there. What is left at the end gets
        250 ms each."""
        ten: list[str] = []
        for address in self.lan.addresses():
            ten.append(address)
            if len(ten) < 10:
                yield 0.1, []
                continue
            there = [one for one in ten if self.lan.host(one) is not None]
            self.ip_list += there
            yield 0.35, there
            ten = []
        for address in ten:
            there = [address] if self.lan.host(address) is not None else []
            self.ip_list += there
            yield 0.25, there

    def _service_sweep(self, port: int) -> Iterator[tuple[float, list[str]]]:
        """WS:11760-11770, 11608-11622. An ARP request and 250 ms for each address. One that
        is there is printed, and then its port is tried."""
        for address in self.lan.addresses():
            host = self.lan.host(address)
            if host is None:
                yield 0.25, []
                continue
            yield 0.25, [address]
            if port in host.open_ports:
                yield ANSWER_SECONDS, [f"{address}: {port}"]
            else:
                yield self.connect_seconds, []

    def _all_ports(self, address: str) -> Iterator[tuple[float, list[str]]]:
        """WS:11780-11801. Every port in order, a progress line at each thousandth, and a line
        for each that takes a connection."""
        host = self.lan.host(address)
        for port in range(1, MAX_PORT + 1):
            lines = [f"Checking IP: {address} Port: {port}"] if port % 1000 == 0 else []
            if host is not None and port in host.open_ports:
                yield ANSWER_SECONDS, [*lines, f"{address}: {port}"]
            else:
                yield self.connect_seconds, lines

    def _print(self, at: float, text: str) -> Printed:
        """One printed line. The prompt has no line end, so it arrives in front of the line
        that follows it."""
        if self._prompt:
            self._prompt, text = False, "> " + text
        self._held, text = "", self._held + text
        return Printed(at, text)

    def _print_open(self, text: str) -> None:
        """Print with no line end. It reaches the reader in front of the next line."""
        if self._prompt:
            self._prompt, text = False, "> " + text
        self._held += text

    # ── one sighting ──────────────────────────────────────────────────

    def _hear(self, seen: AccessPoint | Station | Advert, at: float) -> list[Printed]:
        if isinstance(seen, Advert):
            if any(known.address == seen.address for known in self.ble_devices):
                return []                                            # WS:1404-1414: known, no row
            self.ble_devices.append(seen)
            row = f"{seen.rssi} Device: {seen.name or seen.address}"  # WS:1437-1452
            if self.screen:
                return [self._print(at, row)]                        # WS:1455-1463
            self._print_open(row)
            return []
        if isinstance(seen, AccessPoint):
            if any(ap.bssid == seen.bssid for ap in self.access_points):
                return []                                            # WS:7567-7578: known, no row
            # WS:7582-7620
            row = f"{seen.rssi} Ch: {seen.channel} {seen.bssid} ESSID: {seen.name} "
            if not seen.name:
                row += seen.bssid + " "                              # WS:7626-7629
            if seen.kept:
                self.access_points.append(seen)
                row += "".join(f"{byte:02X} " for byte in seen.capability)  # WS:7655-7663
            return [self._print(at, row)]
        if not any(ap.bssid == seen.ap for ap in self.access_points):
            return []                                                # not a frame of a listed one
        if any(station.mac == seen.mac for station in self.stations):
            return []                                                # WS:7758-7772: known
        if seen.mac == "ff:ff:ff:ff:ff:ff":
            return []
        self.stations.append(seen)                                   # the list outlives a scan
        count = len(self.stations)                                   # WS:7791
        return [self._print(at, f"{count}: ap: {seen.ap} -> sta: {seen.mac}" if seen.from_ap
                            else f"{count}: sta: {seen.mac} -> ap: {seen.ap}")]  # WS:7795-7807
