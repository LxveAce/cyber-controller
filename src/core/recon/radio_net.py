"""Scans of the network that a board running ESP32 Marauder has joined.

Four scans, each one command of the firmware (``CommandLine.cpp:1557-1660`` at v1.20.0): a ping
sweep, an ARP sweep, one service's port across the subnet, and every port of one address. The
board works through its own subnet and prints a line for each address that answered and for
each port that took a connection. It prints nothing for an address that did not answer or for a
port that is closed, and nothing when it is finished.

So a result says what answered and never what did not: a port that is not listed is not known
to be closed. And a sweep has no end this app could see. It runs until it is stopped, as a
survey does. Only the ARP sweep has a length that can be worked out, because all of its waits
are in the firmware's own source (``WiFiScan.cpp:11636-11710``). How long a ping or a connect
waits is decided in libraries that are not in that source.

The board prints the names of what it hears byte for byte, and a name with line ends can write
the echo of a command and a start line whole. So a scan begins with stopscan, and its command
goes only once the board has said that it stopped (``CommandLine.cpp:374-392``) and then its
port read no byte for ``QUIET_S``: the rows of whatever the board was running are read before
the command is written, also those behind a stop line that a name in one of them wrote. That
silence does not prove who wrote the stop line: a name that holds it, heard by a board that then
prints nothing, gets the command sent while the board runs what it ran. Only the firmware could
mark its own lines. A start that came after other lines is still read, and the app then leaves
the stop to the person: a stopscan of its own would end whatever else the board runs.

Nothing here ran on a board.
"""
from __future__ import annotations

import ipaddress
import time
from dataclasses import dataclass, field, replace
from typing import Callable

from src.protocols.marauder import _RE_IP_LIST_ROW as _LIST_ROW
from src.protocols.marauder import NET_SERVICES

from .model import Address, Host, Port, Scan, Service
from .radio import (
    NOT_CONFIRMED,
    POLL_S,
    START_WITHIN_S,
    STOP_WITHIN_S,
    STOPPED,
    BoardInfo,
    Boards,
    Link,
    RadioRefused,
)

KINDS = ("ping", "arp", "service", "ports")
#: The services the firmware knows by name, and the TCP port each stands for.
SERVICES = NET_SERVICES
#: How long the board's list is read at most after ``list -i``.
LIST_WITHIN_S = 2.0
#: The board prints its list in one loop with no wait (``CommandLine.cpp:1715-1718``), so the list
#: is over once the port has read no byte for this long after its first byte: five of the job's
#: looks at the port. A row a device in range makes the board print within it is read with the
#: list.
LIST_QUIET_S = 0.5
#: The board prints a line at every thousandth port. After the line for port 65,000 it has 535
#: ports left and prints nothing more. This is how long it is given for them at least. A board
#: that has been slow gets twice what those ports take at the pace it has had.
LAST_PORTS_S = 60.0
#: An ARP sweep with no length is stopped after twice the firmware's own waits, and this.
ARP_MARGIN_S = 5.0
#: How long the board's port has to read no byte after the board said that it stopped before a
#: scan's command goes. Rows that were on their way come behind the stop line, and a name in one
#: of them can write that line. The firmware-shaped model the tests use prints a survey's row
#: every 0.4 s, so this is more than twice the gap between two rows. Each byte in it starts it
#: again.
QUIET_S = 1.0
#: How long that quiet is watched for, from the stop line. Twice the quiet, so that a row that was
#: on its way and comes up to a whole quiet after the stop line still leaves a whole quiet. A
#: board that prints a line every half second never has one, and is sent no scan.
QUIET_WITHIN_S = 2 * QUIET_S
_LAST_LINE_AT = 65000
_PORTS = 65535

NOT_STOPPED = ("This app sent stopscan and read no line from the board that says it stopped "
               f"within {STOP_WITHIN_S:g} s, so the scan was not sent. If the board is busy, send "
               "stopscan from the Console and try again.")
NOT_QUIET = ("This app sent stopscan and read a line from the board that says it stopped, and "
             f"then bytes kept coming from it: within {QUIET_WITHIN_S:g} s of that line it was "
             f"never {QUIET_S:g} s without one. This app sends a scan of the joined network only "
             "after such a quiet, so the scan was not sent. If the board is busy, send stopscan "
             "from the Console and try again.")
STOP_WAS_SENT = ("This app sent stopscan before the scan's command, read a line from the board "
                 f"that says it stopped, and then read no byte from it for {QUIET_S:g} s.")
NOT_JOINED = ("The board did not start the scan. It scans only a network it has joined. Join one "
              "from the Console first: join -a <number> -p <password>.")
NOT_LISTED = ("The board does not have {address} in its list of addresses. It tries every port "
              "only of an address in that list, which a ping sweep or an ARP sweep fills. Run a "
              "sweep first.")
LIST_IN_DOUBT = ("The board's list of addresses named {address} or its number twice. A board lists "
                 "each address once, under a number of its own, and a device in range can make "
                 "the board print a line that reads as a row of the list. So the scan was not "
                 "sent. Send list -i from the Console to see the list.")
ON_ANOTHER_ADDRESS = ("The board started on {found}, not on {address}: its list changed in "
                      "between.")
OTHER_ADDRESS = ON_ANOTHER_ADDRESS + " The scan was stopped."
REPLACED = "Another scan was started on the board from outside this one, which ended it."
STOPPED_OUTSIDE = "A stopscan was sent to this board from outside this scan."
SWEEP_END = ("The board does not say when a sweep is finished, so this app cannot tell whether "
             "every address was reached. This sweep was stopped after {seconds}.")
ARP_END = ("The board does not say when a sweep is finished. This one was stopped after "
           "{seconds}: twice as long as the firmware's own waits take for {addresses}, and "
           "{margin} more.")
PORTS_STOPPED = "Stopped at port {port} of 65,535."
PORTS_NOT_REACHED = "Stopped before the board said how far it was."
# A scan whose stopscan this app did not write, because the start may have been a name's or the
# app's send refused it, is told by these and never by the words of a stop.
SWEEP_LEFT = ("The board does not say when a sweep is finished. This app stopped listening after "
              "{seconds}, and the board may still be scanning.")
PORTS_LEFT_AT = ("This app stopped listening at port {port} of 65,535, and the board may still be "
                 "trying ports.")
PORTS_LEFT_EARLY = ("This app stopped listening before the board said how far it was, and the "
                    "board may still be trying ports.")
NO_PORT = "The board reported no open port of {address}."
PORTS_TAIL = ("The board prints nothing when it has tried the last port. The last progress line "
              "said port 65,000, and the board was given {seconds} after it for the 535 ports "
              "left, so this app cannot tell whether every one of them was tried. A port that is "
              "not listed is not known to be closed.")
WAITING = ("The board prints nothing when a sweep is finished. This one is stopped when its "
           "time is up.")
UNSURE_START = ("The start line came after other lines the board printed once the command was "
                "sent, and a name from the air can write such lines. So this app did not send "
                "stopscan by itself: it would end whatever else the board runs. If the board is "
                "still scanning, send stopscan from the Console.")
# Handed on as the scan's progress from its start, so that a page says it while the scan runs.
UNSURE_LIVE = ("The start line came after other lines the board printed once the command was "
               "sent, and a name from the air can write such lines. This app will not send "
               "stopscan by itself when the scan ends: stop the scan here, or send stopscan from "
               "the Console.")


@dataclass(frozen=True)
class NetScan:
    """One scan of the joined network, as it was asked for."""

    kind: str
    #: For ``service``: the name the firmware knows the port by.
    service: str = ""
    #: For ``ports``: the address whose every port is tried.
    address: str = ""

    def __post_init__(self) -> None:
        # The service and the address become part of a command that is sent to a board. A scan
        # that carries anything but one of the firmware's names or one IPv4 address cannot be
        # made, whoever makes it.
        service_ok = self.service in SERVICES if self.kind == "service" else not self.service
        address_ok = bool(_ipv4(self.address)) if self.kind == "ports" else not self.address
        if self.kind not in KINDS or not (service_ok and address_ok):
            raise ValueError(f"not a scan of a joined network: {self!r}")

    @property
    def targets(self) -> list[str]:
        """What the scan is pointed at before the board has said anything: the one address
        whose ports are tried. A sweep covers the board's subnet, which the board prints."""
        return [self.address] if self.kind == "ports" else []

    @property
    def label(self) -> str:
        return {"ping": "Ping sweep", "arp": "ARP sweep",
                "service": f"Service sweep ({self.service})",
                "ports": f"All ports of {self.address}"}[self.kind]

    @property
    def command(self) -> str:
        """What the board is sent. For every port of one address that is not known until the
        board's own list has been read, so it is empty here."""
        return {"ping": "pingscan", "arp": "arpscan", "service": f"portscan -s {self.service}",
                "ports": ""}[self.kind]


@dataclass(frozen=True)
class Progress:
    task: str
    percent: float | None
    remaining_s: float | None


def arp_sweep_seconds(addresses: int) -> float:
    """What the firmware's own waits add up to for an ARP sweep of *addresses*: 100 ms for
    each, 250 ms more after every tenth, and 250 ms for each that is left over at the end
    (``WiFiScan.cpp:11636-11710``)."""
    return addresses * 0.1 + (addresses // 10 + addresses % 10) * 0.25


def _subnet(own: dict[str, str]) -> ipaddress.IPv4Network | None:
    """The board's subnet from the address and the mask it printed, or None before it has
    printed both, and for a mask that is none."""
    try:
        return ipaddress.IPv4Network(f"{own['ip']}/{own['netmask']}", strict=False)
    except (KeyError, ValueError):
        return None


def _swept(subnet: ipaddress.IPv4Network) -> int:
    """How many addresses a sweep of *subnet* asks: every host address but the board's own."""
    hosts = subnet.num_addresses - 2 if subnet.prefixlen <= 30 else subnet.num_addresses
    return max(0, hosts - 1)


def _span(seconds: float) -> str:
    whole = max(0, round(seconds))
    if whole < 60:
        return f"{whole} s"
    if whole < 3600:
        return f"{whole // 60} min {whole % 60} s"
    return f"{whole // 3600} h {whole % 3600 // 60} min"


def _ipv4(value: object) -> str:
    """*value* as the board prints an IPv4 address, or "" when it is not one."""
    try:
        return str(ipaddress.IPv4Address(value)) if isinstance(value, str) else ""
    except ValueError:
        return ""


def _port(data: dict) -> int | None:
    value = data.get("port")
    return value if type(value) is int and 1 <= value <= _PORTS else None


class _Found:
    """The hosts of one scan, by address. The board reports an address first and its open
    ports later, so each change is handed on as a new record of the whole host."""

    _ANSWERED = {"ping": "marauder-ping-success", "arp": "marauder-arp-cache-hit"}

    def __init__(self, service: str, tell: Callable[[Host], None]) -> None:
        self._hosts: dict[str, Host] = {}
        self._service = service
        self._tell = tell

    def hosts(self) -> list[Host]:
        return list(self._hosts.values())

    def _put(self, ip: str, host: Host) -> None:
        self._hosts[ip] = host
        self._tell(host)

    def up(self, ip: str, by: str) -> None:
        """*ip* answered a ping or an ARP request, and *by* says which."""
        if ip not in self._hosts:
            self._put(ip, Host(status="up", reason=self._ANSWERED.get(by, ""),
                               addresses=[Address(ip, "ipv4")]))

    def port(self, ip: str, port: int) -> None:
        """A TCP port of *ip* took a connection. The service is the one the command named,
        from the firmware's table. Nothing was asked of the port."""
        host = self._hosts.get(ip) or Host(addresses=[Address(ip, "ipv4")])
        if any(known.port == port for known in host.ports):
            return
        named = Service(name=self._service, method="table") if self._service else None
        self._put(ip, replace(
            host, status="up", reason=host.reason or "connect-success",
            ports=[*host.ports, Port(protocol="tcp", port=port, state="open",
                                     reason="connect-success", service=named)]))


def _ended(result: Scan, state: str, message: str) -> Scan:
    result.state, result.message = state, message
    return result


def run_net_scan(boards: Boards, board: BoardInfo, plan: NetScan, seconds: float | None, *,
                 on_host: Callable[[Host], None], on_output: Callable[[str], None],
                 on_progress: Callable[[Progress], None], should_cancel: Callable[[], bool],
                 clock: Callable[[], float] = time.monotonic, poll_s: float = POLL_S) -> Scan:
    """Have *board* scan the network it has joined.

    The scan begins with stopscan, which ends whatever else the board was doing, and its own
    command goes only once the board has said that it stopped, within ``STOP_WITHIN_S``, and its
    port then read no byte for ``QUIET_S``, within ``QUIET_WITHIN_S`` of that line. A board that
    has not done so is sent nothing more, and the scan fails with words that say which of the two
    did not happen. Any other failure after that stop says that the stop was sent.

    *on_host* is given a host each time the board says something new of it: when its address
    answers, and again for each of its ports that is open. *seconds* is how long a sweep is
    left to run. With none it runs until it is stopped, and an ARP sweep until twice the time
    the firmware's own waits take and a margin. Every port of one address ends after the
    board's line for port 65,000, once the board has had time for the ports that are left: a
    minute, or twice what they take at the pace it has had when that is longer.

    A sweep that was stopped is ``done``: being stopped is how a sweep finishes, and its
    warning says that the app cannot know whether every address was reached. Every port of one
    address that ended after its last progress line is ``done`` too, and its warning says the
    same of the ports after port 65,000. One that was stopped early is ``cancelled``.

    A start line that came after other lines the board printed may have been written by a name
    from the air. On such a start the app sends no stopscan by itself: not when the time is up,
    not after the last ports and not when the board started on another address. The job ends
    there all the same, keeps what it found and says why. The person's stop still sends one.
    A scan whose stopscan the app held back or could not send is ``interrupted``, and its
    message says that the app stopped listening and that the board may still be scanning.
    """
    result = Scan(engine="radio", label=plan.label, command=plan.command, scanner=board.scanner,
                  targets=plan.targets)
    link = Link(boards, board, on_output, clock, poll_s)
    try:
        link.open()
    except RadioRefused as refused:
        return _ended(result, "failed", str(refused))
    try:
        # Whatever the board was printing ends first, and every line it printed before it went
        # quiet is read here, so no name in those lines is taken for the scan's echo, start or list.
        try:
            link.send("stopscan")
        except RadioRefused as refused:
            return _ended(result, "failed", str(refused))
        not_quiet = _quiet(link)
        if not_quiet:
            return _ended(result, "failed", not_quiet)
        scanned = _scan(link, plan, seconds, result, on_host, on_progress, should_cancel)
        if scanned.state == "failed":
            # The board was told to stop for a scan that then did not run.
            scanned.message = f"{scanned.message} {STOP_WAS_SENT}"
        return scanned
    finally:
        link.close()


def _quiet(link: Link) -> str:
    """Read the board's lines until it has said that it stopped, within ``STOP_WITHIN_S``, and
    then its port read no byte for ``QUIET_S``, within ``QUIET_WITHIN_S`` of the stop line. Each
    line goes to the output and is nothing more. Returns "" when that happened, and otherwise the
    words that say which of the two did not."""
    if link.wait_for(STOPPED, STOP_WITHIN_S) is None:
        return NOT_STOPPED
    link.heard()                     # the bytes up to the stop line are behind it
    return "" if _until_quiet(link, QUIET_S, QUIET_WITHIN_S, since=link.clock()) else NOT_QUIET


def _until_quiet(link: Link, span: float, within_s: float, *, since: float | None = None,
                 take: Callable[[tuple[str, dict]], object] = lambda event: None) -> bool:
    """Read the port until it has read no byte for *span*, counted from *since*, or from its
    first byte with None. Each line goes to the output and to *take*. False when *within_s* is
    up first."""
    deadline = link.clock() + within_s
    while True:
        now = link.clock()
        if since is not None and now - since >= span:
            return True
        if now >= deadline:
            return False
        event = link.one(min(link.poll_s, deadline - now))
        if event is not None:
            take(event)
        # Any byte starts the span again, also a line end on its own and a piece of a line,
        # which make no line.
        if link.heard() or event is not None:
            since = link.clock()


def _list_row(event: tuple[str, dict]) -> tuple[object, object] | None:
    """The number and the address of a line of the board's list, or None for another line.

    The parser reads rows only behind the echo of the ``list -i`` the app wrote, and a name that
    writes that echo first takes it: the board's own rows behind it are then plain lines. A line
    that has the form of a row is a row all the same."""
    kind, data = event
    if kind == "net_list_row":
        return data.get("index"), data.get("ip")
    if kind in ("info", "status"):
        row = _LIST_ROW.fullmatch(str(data.get("message", "")))
        return (int(row.group(1)), row.group(2)) if row else None
    return None


def _number(rows: list[tuple[object, object]], address: str) -> int | str:
    """The number of *address* in the board's list, or the words of why none is used. A board
    lists each address once, each under a number of its own (CommandLine.cpp:1715-1718), so a
    list that names the address or its number twice is not one the board printed alone."""
    its = [number for number, ip in rows if ip == address]
    if not its or type(its[0]) is not int:
        return NOT_LISTED.format(address=address)
    if len(its) > 1 or [number for number, _ip in rows].count(its[0]) > 1:
        return LIST_IN_DOUBT.format(address=address)
    return its[0]


@dataclass
class _Run:
    """What is known of a scan while it runs."""

    began: float
    #: The length that was asked for, or what an ARP sweep's own waits take. None: no length.
    limit: float | None
    swept: int = 0                       # ARP: the addresses that length was worked out for
    reached: int = 0                     # ports: the last port the board said it had got to
    last_line_at: float | None = None    # ports: when it said it was at port 65,000
    last_wait: float = 0.0               # ports: how long it gets for the ports after that
    own: dict[str, str] = field(default_factory=dict)    # the board's own lease, as printed


@dataclass(frozen=True)
class _End:
    """How a scan that started came to an end, and what became of the stopscan the job owed the
    board then."""

    #: "stopped" by the person or the app's close, "time" when its length was up, "finished"
    #: after the last ports, "address" when the board started on another address, "elsewhere"
    #: on a stopscan from outside, "replaced" when another scan was started.
    how: str
    #: "written"; "held" on a start that came after other lines; "refused" by the app's send;
    #: "" when the job owed none.
    stop: str
    #: How long the scan ran before it ended.
    spent: float
    #: For "address": the address the board started on.
    started_on: str


def _scan(link: Link, plan: NetScan, seconds: float | None, result: Scan,
          on_host: Callable[[Host], None], on_progress: Callable[[Progress], None],
          should_cancel: Callable[[], bool]) -> Scan:
    clock = link.clock
    try:
        if plan.kind == "ports":
            # The number is used as soon as the list is read. A sweep started in between would
            # change it.
            link.send("list -i")
            lines: list[tuple[str, dict]] = []
            _until_quiet(link, LIST_QUIET_S, LIST_WITHIN_S, take=lines.append)
            number = _number([row for row in map(_list_row, lines) if row], plan.address)
            if isinstance(number, str):
                return _ended(result, "failed", number)
            result.command = f"portscan -a -t {number}"
        link.send(result.command)
    except RadioRefused as refused:
        return _ended(result, "failed", str(refused))
    started = link.wait_for(("net_scan_started", "scan", plan.kind), START_WITHIN_S)
    if started is None:
        # Nothing was started, so nothing is stopped: a scan that runs is somebody else's.
        return _ended(result, "failed", NOT_JOINED)

    found = _Found(plan.service, on_host)
    run = _Run(began=clock(), limit=seconds)
    # The start came after other lines the board printed, and a name from the air can write it.
    # A stopscan the app sends by itself would then end whatever else the board runs, so only
    # the person's Stop sends one.
    unsure = started.get("after_other_lines") is True

    def tell(task: str, percent: float | None, left: float | None) -> None:
        """Hand on the scan's progress. On a marked start each says that the stop is left to
        the person, so that the person reads it while the scan runs."""
        on_progress(Progress(f"{task.rstrip('.')}. {UNSURE_LIVE}" if unsure else task, percent,
                             left))

    if unsure:
        on_progress(Progress(UNSURE_LIVE, None, None))

    def take(event: tuple[str, dict]) -> str:
        """What one line of the board means. Returns how the scan ended when the line ended
        it, and "" otherwise."""
        kind, data = event
        if kind == "scan_stopped":
            return "elsewhere"
        if kind == "net_scan_started":
            return "replaced"
        if kind == "net_self":
            run.own.update({key: value for key, value in data.items() if isinstance(value, str)})
            subnet = _subnet(run.own)
            if subnet is not None and plan.kind != "ports":     # that one has its address
                result.targets = [str(subnet)]
                if plan.kind == "arp" and seconds is None:
                    run.swept = _swept(subnet)
                    run.limit = 2 * arp_sweep_seconds(run.swept) + ARP_MARGIN_S
        elif kind == "net_host_up":
            ip = _ipv4(data.get("ip"))
            # The board's own address is the scan's and never a host of it.
            if ip and ip != run.own.get("ip"):
                found.up(ip, str(data.get("by", "")))
        elif kind == "net_port_open":
            ip, port = _ipv4(data.get("ip")), _port(data)
            if ip and port is not None:
                found.port(ip, port)
        elif kind == "net_progress":
            port = _port(data)
            if port is not None:
                run.reached = port
                spent = clock() - run.began
                # What is left is worked out from this computer's clock. With no time spent
                # yet there is nothing to work it out from.
                left = spent / port * (_PORTS - port) if spent > 0 else None
                tell(f"Port {port:,} of 65,535", port * 100 / _PORTS, left)
                if port >= _LAST_LINE_AT and run.last_line_at is None:
                    # The board prints nothing more. It gets a minute for the ports that are
                    # left, and a slow board twice what they take at the pace it has had.
                    run.last_line_at = clock()
                    run.last_wait = max(LAST_PORTS_S, 2 * (left or 0.0))
        return ""

    # The board's list changed between the two commands, and it started on another address.
    how = "address" if plan.kind == "ports" and started.get("address") != plan.address else ""
    told_at = run.began
    while not how:
        now = clock()
        if should_cancel():
            how = "stopped"
        elif run.limit is not None and now - run.began >= run.limit:
            how = "time"
        elif run.last_line_at is not None and now - run.last_line_at >= run.last_wait:
            how = "finished"
        elif not link.connected():
            result.hosts = found.hosts()
            return _ended(result, "interrupted", f"The board on {link.board.port} was "
                          "disconnected. What it had found is kept.")
        else:
            if run.limit is not None and now - told_at >= 1:
                told_at = now
                tell(WAITING, None, max(0.0, run.limit - (now - run.began)))
            event = link.one(link.poll_s)
            how = take(event) if event is not None else ""

    spent = clock() - run.began      # before the board is told to stop and waited for
    if how in ("elsewhere", "replaced"):
        stop = ""                    # the board's scan was ended from outside this job
    elif unsure and how != "stopped":
        stop = "held"
    else:
        # The lines of another address are no hosts of this scan: they are read up to the board's
        # stop line and taken for nothing, so the page is told none of them.
        stop = "written" if _stop(link, result, None if how == "address" else take) else "refused"
    result.hosts = found.hosts()
    return _told(result, _End(how, stop, spent, started.get("address") or "another address"),
                 plan, run, seconds)


def _told(result: Scan, end: _End, plan: NetScan, run: _Run, seconds: float | None) -> Scan:
    """*result* with the state, the message and the warnings that *end* calls for, after the
    warnings the stop added. Only a scan whose stopscan this job wrote is said to have been
    stopped by it."""
    left = end.stop in ("held", "refused")          # the board may still be scanning
    if end.how == "replaced":
        state, message = "interrupted", REPLACED
    elif end.how == "address":
        words = ON_ANOTHER_ADDRESS if left else OTHER_ADDRESS
        state, message = "failed", words.format(found=end.started_on, address=plan.address)
    elif plan.kind == "ports":
        if end.how == "finished":
            result.warnings.append(PORTS_TAIL.format(seconds=_span(run.last_wait)))
        if left:
            state = "interrupted"
            message = (PORTS_LEFT_AT.format(port=f"{run.reached:,}") if run.reached
                       else PORTS_LEFT_EARLY)
        elif end.how == "finished":
            # Done, as a sweep the app ended is, with a warning of what it cannot know.
            state, message = "done", "" if result.hosts else NO_PORT.format(address=plan.address)
        else:
            where = (PORTS_STOPPED.format(port=f"{run.reached:,}") if run.reached
                     else PORTS_NOT_REACHED)
            state = "cancelled"
            message = f"{STOPPED_OUTSIDE} {where}" if end.how == "elsewhere" else where
    elif left:
        state, message = "interrupted", SWEEP_LEFT.format(seconds=_span(end.spent))
    else:
        # A sweep this app or somebody else stopped. Being stopped is how it finishes.
        if end.how == "time" and plan.kind == "arp" and seconds is None:
            result.warnings.append(ARP_END.format(
                seconds=_span(run.limit or 0), margin=_span(ARP_MARGIN_S),
                addresses=f"{run.swept:,} address" + ("" if run.swept == 1 else "es")))
        else:
            result.warnings.append(SWEEP_END.format(seconds=_span(end.spent)))
        state, message = "done", STOPPED_OUTSIDE if end.how == "elsewhere" else ""
    if end.stop == "held":
        result.warnings.append(UNSURE_START)
    return _ended(result, state, message)


def _stop(link: Link, result: Scan, take: Callable[[tuple[str, dict]], object] | None) -> bool:
    """Tell the board to stop, and wait for it to say that it did. Lines it printed before it
    stopped go to *take*, like the ones before them, or only to the output with None. Returns
    whether the stopscan was written: not when the app's send refused it."""
    try:
        link.send("stopscan")
    except RadioRefused as refused:
        result.warnings.append(f"The board could not be told to stop: {refused}")
        return False
    if link.wait_for(STOPPED, STOP_WITHIN_S, take) is None:
        result.warnings.append(NOT_CONFIRMED)
    return True
