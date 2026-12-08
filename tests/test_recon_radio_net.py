"""A simulated board supplies the scan responses. No port opens."""
from __future__ import annotations

import pytest

from src.core.recon import radio, radio_net
from src.core.recon.radio import RadioRefused
from src.core.recon.radio_net import NetScan
from tests.recon_fakes import (
    BOARD,
    OWN_LEASE,
    STOP_LINE,
    Clock,
    FakeBoards,
    echo,
    host_up,
    listed,
    net_started,
    port_open,
    port_progress,
)

PING, ARP = NetScan("ping"), NetScan("arp")
SSH = NetScan("service", service="ssh")
PORTS = NetScan("ports", address="192.168.1.20")


def joined(*commands: tuple[str, str], **more) -> FakeBoards:
    """A board on a network that starts each (command, scan) it is sent."""
    boards = FakeBoards()
    for command, scan in commands or (("pingscan", "ping"), ("arpscan", "arp"),
                                      ("portscan -s ssh", "service")):
        boards.answers[command] = net_started(command, scan, **more)
    return boards


class Job:
    def __init__(self, boards: FakeBoards, plan: NetScan, seconds=None, stop_after=None,
                 clock=None, during=()) -> None:
        self.boards, self.told, self.output, self.progress = boards, [], [], []
        self._stop_after, self._asked = stop_after, 0
        self._during = list(during)
        self.result = radio_net.run_net_scan(
            boards, BOARD, plan, seconds, on_host=self.told.append,
            on_output=self.output.append, on_progress=self.progress.append,
            should_cancel=self._stop, clock=clock or Clock(), poll_s=0)

    def _stop(self) -> bool:
        # A scan asks this at each look, so the count is how long it has gone on.
        self._asked += 1
        assert self._asked < 200_000, "the scan went on and did not end"
        # The board prints what the test queued for the time the scan runs. The scan is
        # stopped once it has handed on as many hosts as the test waits for.
        while self._during:
            step = self._during.pop(0)
            step() if callable(step) else self.boards.hear("SIM7", *step)
        return self._stop_after is not None and len(self.told) >= self._stop_after

    @property
    def hosts(self) -> list[tuple]:
        return [(host.key, host.status, host.reason, [port.port for port in host.ports])
                for host in self.result.hosts]


def test_a_ping_sweep_sends_pingscan_and_each_address_that_answers_is_a_host():
    boards = joined()

    ran = Job(boards, PING, during=[host_up("192.168.1.7"), host_up("192.168.1.20")],
              stop_after=2)

    assert boards.sent == [("SIM7", "stopscan"), ("SIM7", "pingscan"), ("SIM7", "stopscan")]
    assert ran.hosts == [("192.168.1.7", "up", "marauder-ping-success", []),
                         ("192.168.1.20", "up", "marauder-ping-success", [])]
    assert [(address.addr, address.type) for address in ran.result.hosts[0].addresses] == [
        ("192.168.1.7", "ipv4")]
    assert (ran.result.engine, ran.result.label, ran.result.command) == (
        "radio", "Ping sweep", "pingscan")
    assert ran.result.scanner == "ESP32 Marauder v1.20.0 on SIM7"
    assert ran.result.targets == ["192.168.1.0/24"], "the subnet the board printed for itself"
    assert (ran.result.hosts_up, ran.result.hosts_down, ran.result.hosts_total) == (
        None, None, None), "the firmware reports no totals"
    assert ran.output[:4] == ["#stopscan", STOP_LINE, "#pingscan",
                              "StartingPing Scan. Stop with stopscan"]
    assert "192.168.1.7" in ran.output and ran.output[-2:] == ["#stopscan", STOP_LINE]
    assert boards.watched() == 0, "the scan went on watching the port after it ended"


def test_a_sweep_that_was_stopped_is_done_and_says_what_it_cannot_know():
    ran = Job(joined(), PING, during=[host_up("192.168.1.7")], stop_after=1)

    assert (ran.result.state, ran.result.message) == ("done", "")
    (warning,) = ran.result.warnings
    assert warning.startswith("The board does not say when a sweep is finished, so this app "
                              "cannot tell whether every address was reached. This sweep was "
                              "stopped after ")


def test_an_arp_sweep_gives_its_hosts_the_reason_that_they_were_in_the_arp_cache():
    boards = joined()

    ran = Job(boards, ARP, during=[host_up("192.168.1.7", "arp")], stop_after=1)

    assert boards.sent[:2] == [("SIM7", "stopscan"), ("SIM7", "arpscan")]
    assert ran.result.label == "ARP sweep"
    assert ran.hosts == [("192.168.1.7", "up", "marauder-arp-cache-hit", [])]


def test_the_board_s_own_address_is_never_a_host():
    ran = Job(joined(), PING, during=[host_up("192.168.1.50"), host_up("192.168.1.7")],
              stop_after=1)

    assert [key for key, *_rest in ran.hosts] == ["192.168.1.7"]


def test_an_address_that_answers_twice_is_one_host_and_is_handed_on_once():
    ran = Job(joined(), PING, during=[host_up("192.168.1.7"), host_up("192.168.1.7"),
                                      host_up("192.168.1.9")], stop_after=2)

    assert [key for key, *_rest in ran.hosts] == ["192.168.1.7", "192.168.1.9"]
    assert [host.key for host in ran.told] == ["192.168.1.7", "192.168.1.9"]


def test_rows_the_board_printed_before_it_stopped_are_hosts_too():
    boards = joined()
    boards.answers["stopscan"] = [host_up("192.168.1.9"), echo("stopscan"),
                                  ("scan_stopped", {}, STOP_LINE)]

    ran = Job(boards, PING, during=[host_up("192.168.1.7")], stop_after=1)

    assert [key for key, *_rest in ran.hosts] == ["192.168.1.7", "192.168.1.9"]
    assert ran.result.warnings[1:] == [], "the board said that it stopped"


@pytest.mark.parametrize("event", [
    ("net_host_up", {"ip": "192.168.1.256", "by": "ping"}, "192.168.1.256"),
    ("net_host_up", {"ip": 7, "by": "ping"}, "7"),
    ("net_host_up", {"by": "ping"}, "?"),
    ("net_host_up", "192.168.1.7", "192.168.1.7"),
    ("net_port_open", {"ip": "192.168.1.7", "port": 0}, "192.168.1.7: 0"),
    ("net_port_open", {"ip": "192.168.1.7", "port": 65536}, "192.168.1.7: 65536"),
    ("net_port_open", {"ip": "192.168.1.7", "port": "22"}, "192.168.1.7: 22"),
    ("net_port_open", {"ip": "192.168.1.7", "port": True}, "192.168.1.7: 1"),
    ("net_port_open", {"port": 22}, ": 22"),
    ("net_progress", {"ip": "192.168.1.7", "port": "1000"}, "Checking"),
    ("ap_found", {"bssid": "02:00:00:aa:bb:01", "ssid": "HomeNet"}, "a row of another scan"),
], ids=["an address that is none", "an address that is a number", "no address",
        "data that is no table", "port nought", "a port too high", "a port that is text",
        "a port that is a truth value", "a port with no address", "progress with text",
        "a row of another scan"])
def test_a_line_that_does_not_hold_what_its_kind_needs_is_no_host(event):
    ran = Job(joined(), SSH, during=[event, host_up("192.168.1.9", "arp")], stop_after=1)

    assert [key for key, *_rest in ran.hosts] == ["192.168.1.9"] and ran.progress == []
    assert event[2] in ran.output, "the line is still in the output"


def test_a_board_that_has_joined_no_network_fails_the_scan_and_gets_no_stop_after_the_command():
    boards = FakeBoards()
    boards.answers["pingscan"] = [echo("pingscan")]

    ran = Job(boards, PING, stop_after=0)

    assert (ran.result.state, ran.result.message) == (
        "failed", f"{radio_net.NOT_JOINED} {radio_net.STOP_WAS_SENT}")
    assert boards.sent == [("SIM7", "stopscan"), ("SIM7", "pingscan")] and ran.result.hosts == []
    assert boards.watched() == 0


@pytest.mark.parametrize("plan, answer", [
    (PING, net_started("pingscan", "arp")),
    (ARP, net_started("arpscan", "service")),
    (SSH, net_started("portscan -s ssh", "ping")),
])
def test_the_start_of_another_scan_is_not_the_start_of_this_one(plan, answer):
    boards = FakeBoards()
    boards.answers[plan.command] = answer

    ran = Job(boards, plan, stop_after=0)

    assert (ran.result.state, ran.result.message) == (
        "failed", f"{radio_net.NOT_JOINED} {radio_net.STOP_WAS_SENT}")


def test_a_start_that_the_app_s_send_refuses_fails_the_scan_with_the_reason():
    boards = joined()
    boards.refuse["pingscan"] = "This board is at its Dead Man's Switch prompt."

    ran = Job(boards, PING, stop_after=0)

    assert (ran.result.state, ran.result.message) == (
        "failed", f"This board is at its Dead Man's Switch prompt. {radio_net.STOP_WAS_SENT}")
    assert boards.sent == [("SIM7", "stopscan")]


def test_a_port_that_cannot_be_watched_fails_the_scan_and_the_board_is_sent_nothing():
    boards = joined()

    def nobody_reads(port, heard):
        raise RadioRefused("Cyber Controller is not reading any board right now.")

    boards.watch = nobody_reads

    ran = Job(boards, PING, stop_after=0)

    assert (ran.result.state, ran.result.message) == (
        "failed", "Cyber Controller is not reading any board right now.")
    assert boards.sent == []


def test_a_board_that_is_disconnected_ends_the_scan_as_interrupted_with_what_it_found():
    boards = joined()

    def unplug():
        boards.is_connected = False

    ran = Job(boards, PING, during=[host_up("192.168.1.7"), unplug])

    assert ran.result.state == "interrupted"
    assert ran.result.message == ("The board on SIM7 was disconnected. What it had found is "
                                  "kept.")
    assert [key for key, *_rest in ran.hosts] in ([], ["192.168.1.7"])
    assert boards.sent == [("SIM7", "stopscan"), ("SIM7", "pingscan")], (
        "a board that is gone is sent nothing")


def test_what_a_board_had_found_before_it_was_disconnected_is_in_the_result():
    boards = joined()

    class Unplugged(Job):
        def _stop(self) -> bool:
            if self.told:               # the host was handed on, and now the board is gone
                self.boards.is_connected = False
            return super()._stop()

    ran = Unplugged(boards, PING, during=[host_up("192.168.1.7")])

    assert ran.result.state == "interrupted"
    assert ran.hosts == [("192.168.1.7", "up", "marauder-ping-success", [])]


def test_a_stop_from_outside_ends_a_sweep_as_done_and_no_second_stop_is_sent():
    boards = joined()

    ran = Job(boards, PING, during=[host_up("192.168.1.7"), echo("stopscan"),
                                    ("scan_stopped", {}, STOP_LINE)])

    assert (ran.result.state, ran.result.message) == (
        "done", "A stopscan was sent to this board from outside this scan.")
    assert boards.sent == [("SIM7", "stopscan"), ("SIM7", "pingscan")]
    assert [key for key, *_rest in ran.hosts] == ["192.168.1.7"]
    assert len(ran.result.warnings) == 1


def test_another_scan_started_on_the_board_ends_this_one_and_is_not_stopped():
    boards = joined()

    ran = Job(boards, PING, during=[host_up("192.168.1.7"), *net_started("arpscan", "arp")])

    assert (ran.result.state, ran.result.message) == ("interrupted", radio_net.REPLACED)
    assert boards.sent == [("SIM7", "stopscan"), ("SIM7", "pingscan")], (
        "the other scan is somebody else's")
    assert [key for key, *_rest in ran.hosts] == ["192.168.1.7"]


def test_a_board_that_did_not_say_it_stopped_is_said_so():
    boards = joined()

    def no_stop_line() -> None:
        boards.answers["stopscan"] = [echo("stopscan")]

    ran = Job(boards, PING, stop_after=0, during=[no_stop_line])

    assert ran.result.state == "done" and ran.result.warnings[0] == radio.NOT_CONFIRMED


def test_a_stop_that_could_not_be_sent_is_said_so():
    boards = joined()

    def refused() -> None:
        boards.refuse["stopscan"] = "The port is closed."

    ran = Job(boards, PING, stop_after=0, during=[refused])

    assert (ran.result.state, ran.result.message) == (
        "interrupted", radio_net.SWEEP_LEFT.format(seconds="0 s"))
    assert ran.result.warnings == ["The board could not be told to stop: The port is closed."]


def test_a_password_in_the_echo_of_a_command_is_left_out_of_the_output():
    typed = "join -a 0 -p hunter2"

    ran = Job(joined(), PING, during=[echo(typed), host_up("192.168.1.7")], stop_after=1)

    assert "#join -a 0 -p [removed]" in ran.output
    assert not any("hunter2" in line for line in ran.output)


def test_a_sweep_with_a_length_is_stopped_when_its_time_is_up():
    boards = joined()

    ran = Job(boards, PING, seconds=30, clock=Clock(step=0.25))

    assert boards.sent == [("SIM7", "stopscan"), ("SIM7", "pingscan"), ("SIM7", "stopscan")]
    assert ran.result.state == "done"
    assert ran.result.warnings == [radio_net.SWEEP_END.format(seconds="30 s")]


def test_a_sweep_with_no_length_goes_on_until_it_is_stopped():
    clock = Clock(step=0.5)
    looks = iter(range(100_000))

    class Later(Job):
        def _stop(self) -> bool:
            return next(looks) >= 8000

    ran = Later(joined(), PING, clock=clock)

    assert ran.result.state == "done" and clock.now > 3600, "it stopped by itself"


def test_an_arp_sweep_with_no_length_is_given_twice_what_the_firmware_s_waits_take():
    boards = joined()
    clock = Clock(step=0.25)

    ran = Job(boards, ARP, clock=clock)

    # 253 addresses: 25.3 s of requests, 25 waits after a tenth and 3 at the end, 250 ms each.
    assert radio_net.arp_sweep_seconds(253) == pytest.approx(32.3)
    assert boards.sent == [("SIM7", "stopscan"), ("SIM7", "arpscan"), ("SIM7", "stopscan")]
    assert ran.result.state == "done"
    assert ran.result.warnings == [
        "The board does not say when a sweep is finished. This one was stopped after 1 min 10 s: "
        "twice as long as the firmware's own waits take for 253 addresses, and 5 s more."]
    assert 69.6 <= clock.now < 85, "it was stopped when that time was up, and not before"


def test_an_arp_sweep_of_one_address_says_one_address():
    boards = FakeBoards()
    lease = [OWN_LEASE[0], ("net_self", {"netmask": "255.255.255.252"}, "Netmask: 255.255.255.252")]
    boards.answers["arpscan"] = net_started("arpscan", "arp", lease=lease)

    ran = Job(boards, ARP, clock=Clock(step=0.25))

    assert ran.result.targets == ["192.168.1.48/30"]
    assert ran.result.warnings[0].endswith(
        "stopped after 6 s: twice as long as the firmware's own waits take for 1 address, and "
        "5 s more.")


def test_an_arp_sweep_with_a_length_keeps_to_the_length_that_was_asked_for():
    ran = Job(joined(), ARP, seconds=10, clock=Clock(step=0.25))

    assert ran.result.warnings == [radio_net.SWEEP_END.format(seconds="10 s")]


def test_an_arp_sweep_of_a_board_that_printed_no_mask_goes_on_until_it_is_stopped():
    boards = FakeBoards()
    boards.answers["arpscan"] = net_started("arpscan", "arp", lease=OWN_LEASE[:2])

    ran = Job(boards, ARP, during=[host_up("192.168.1.7", "arp")], stop_after=1,
              clock=Clock(step=0.25))

    assert ran.result.targets == [] and ran.result.state == "done"
    assert ran.result.warnings[0].startswith("The board does not say when a sweep is finished, so")


@pytest.mark.parametrize("mask, addresses, seconds", [
    ("255.255.255.0", 253, 32.3), ("255.255.255.252", 1, 0.35), ("255.255.255.248", 5, 1.75),
    ("255.255.255.254", 1, 0.35), ("255.255.255.255", 0, 0.0), ("255.255.0.0", 65533, 8192.3),
])
def test_the_addresses_a_sweep_asks_are_the_hosts_of_the_subnet_without_the_board(
        mask, addresses, seconds):
    subnet = radio_net._subnet({"ip": "192.168.1.50", "netmask": mask})

    assert radio_net._swept(subnet) == addresses
    assert radio_net.arp_sweep_seconds(addresses) == pytest.approx(seconds)


@pytest.mark.parametrize("own", [
    {"ip": "192.168.1.50"}, {"netmask": "255.255.255.0"},
    {"ip": "192.168.1.50", "netmask": "255.0.255.0"}, {"ip": "router", "netmask": "255.255.255.0"},
], ids=["no mask yet", "no address yet", "a mask with a hole in it", "an address that is none"])
def test_a_lease_that_does_not_give_a_subnet_gives_none(own):
    assert radio_net._subnet(own) is None


def test_a_sweep_that_runs_on_a_length_says_how_long_is_left():
    ran = Job(joined(), PING, seconds=30, clock=Clock(step=0.25))

    assert ran.progress and all(told.task == radio_net.WAITING and told.percent is None
                                for told in ran.progress)
    left = [told.remaining_s for told in ran.progress]
    assert left == sorted(left, reverse=True) and 0 <= left[-1] < left[0] <= 30


def test_a_sweep_with_no_length_reports_no_progress():
    ran = Job(joined(), PING, during=[host_up("192.168.1.7")], stop_after=1)

    assert ran.progress == []


@pytest.mark.parametrize("seconds, said", [(0.4, "0 s"), (59.4, "59 s"), (59.6, "1 min 0 s"),
                                           (60, "1 min 0 s"), (125, "2 min 5 s"),
                                           (3599.4, "59 min 59 s"), (3600, "1 h 0 min"),
                                           (3725, "1 h 2 min")])
def test_a_length_is_said_in_seconds_minutes_or_hours(seconds, said):
    assert radio_net._span(seconds) == said


def test_a_service_sweep_names_the_service_and_lists_the_port_where_it_is_open():
    boards = joined()

    ran = Job(boards, SSH, during=[host_up("192.168.1.7", "arp"), port_open("192.168.1.7", 22),
                                   host_up("192.168.1.9", "arp")], stop_after=3)

    assert boards.sent[:2] == [("SIM7", "stopscan"), ("SIM7", "portscan -s ssh")]
    assert (ran.result.label, ran.result.command) == ("Service sweep (ssh)", "portscan -s ssh")
    assert ran.hosts == [("192.168.1.7", "up", "marauder-arp-cache-hit", [22]),
                         ("192.168.1.9", "up", "marauder-arp-cache-hit", [])]
    (port,) = ran.result.hosts[0].ports
    assert (port.protocol, port.state, port.reason) == ("tcp", "open", "connect-success")
    assert (port.service.name, port.service.method, port.service.product) == ("ssh", "table", "")


def test_a_host_is_handed_on_again_when_one_of_its_ports_is_found_open():
    ran = Job(joined(), SSH, during=[host_up("192.168.1.7", "arp"),
                                     port_open("192.168.1.7", 22)], stop_after=2)

    assert [(host.key, [port.port for port in host.ports]) for host in ran.told] == [
        ("192.168.1.7", []), ("192.168.1.7", [22])]
    assert ran.told[0] is not ran.told[1], "a record that was handed on is not changed afterwards"


def test_a_port_of_an_address_that_was_not_seen_first_makes_a_host_of_it():
    ran = Job(joined(), SSH, during=[port_open("192.168.1.7", 22)], stop_after=1)

    assert ran.hosts == [("192.168.1.7", "up", "connect-success", [22])]


def test_the_same_port_twice_is_listed_once():
    ran = Job(joined(), SSH, during=[port_open("192.168.1.7", 22), port_open("192.168.1.7", 22),
                                     port_open("192.168.1.9", 22)], stop_after=2)

    assert ran.hosts == [("192.168.1.7", "up", "connect-success", [22]),
                         ("192.168.1.9", "up", "connect-success", [22])]
    assert len(ran.told) == 2


@pytest.mark.parametrize("made", [
    lambda: NetScan("sweep"),
    lambda: NetScan(""),
    lambda: NetScan("service"),
    lambda: NetScan("service", service="ftp"),
    lambda: NetScan("service", service="SSH"),
    lambda: NetScan("service", service="ssh -a -t 0"),
    lambda: NetScan("service", service="ssh\nreboot"),
    lambda: NetScan("service", service="ssh", address="192.168.1.20"),
    lambda: NetScan("ports"),
    lambda: NetScan("ports", address="192.168.1"),
    lambda: NetScan("ports", address="192.168.1.20 -s ssh"),
    lambda: NetScan("ports", address="192.168.1.20\nreboot"),
    lambda: NetScan("ports", address=" 192.168.1.20"),
    lambda: NetScan("ports", address="192.168.001.020"),
    lambda: NetScan("ports", address="fe80::1"),
    lambda: NetScan("ports", address="192.168.1.20", service="ssh"),
    lambda: NetScan("ping", service="ssh"),
    lambda: NetScan("ping", address="192.168.1.20"),
    lambda: NetScan("arp", service="ssh"),
    lambda: NetScan("arp", address="192.168.1.20"),
])
def test_a_scan_that_would_put_anything_else_into_a_command_cannot_be_made(made):
    with pytest.raises(ValueError, match="not a scan of a joined network"):
        made()


def test_only_every_port_of_one_address_is_pointed_at_something_before_the_board_answers():
    assert PORTS.targets == ["192.168.1.20"]
    assert [plan.targets for plan in (PING, ARP, SSH)] == [[], [], []]


@pytest.mark.parametrize("service", sorted(radio_net.SERVICES))
def test_every_service_the_firmware_knows_has_its_command_and_label(service):
    plan = NetScan("service", service=service)

    assert plan.command == f"portscan -s {service}" and plan.label == f"Service sweep ({service})"


def scanning_ports(boards: FakeBoards, index: int = 1, address: str = "192.168.1.20") -> None:
    boards.answers["list -i"] = [echo("list -i"), listed(0, "192.168.1.7"),
                                 listed(1, "192.168.1.20")]
    command = f"portscan -a -t {index}"
    boards.answers[command] = net_started(command, "ports", address=address)


def test_every_port_of_an_address_reads_the_board_s_list_and_sends_the_number_at_once():
    boards = FakeBoards()
    scanning_ports(boards)

    ran = Job(boards, PORTS, during=[port_open("192.168.1.20", 22), port_open("192.168.1.20", 80)],
              stop_after=2)

    assert boards.sent[:3] == [("SIM7", "stopscan"), ("SIM7", "list -i"),
                               ("SIM7", "portscan -a -t 1")]
    assert (ran.result.label, ran.result.command) == ("All ports of 192.168.1.20",
                                                      "portscan -a -t 1")
    assert ran.hosts == [("192.168.1.20", "up", "connect-success", [22, 80])]
    assert ran.result.hosts[0].ports[0].service is None, "the firmware names no service here"


def test_an_address_the_board_does_not_list_is_refused_and_nothing_is_scanned():
    boards = FakeBoards()
    boards.answers["list -i"] = [echo("list -i"), listed(0, "192.168.1.7")]

    ran = Job(boards, PORTS, stop_after=0, clock=Clock(step=0.1))

    assert (ran.result.state, ran.result.message) == (
        "failed",
        f"{radio_net.NOT_LISTED.format(address='192.168.1.20')} {radio_net.STOP_WAS_SENT}")
    assert boards.sent == [("SIM7", "stopscan"), ("SIM7", "list -i")]


def test_a_list_row_with_no_number_is_not_used():
    boards = FakeBoards()
    boards.answers["list -i"] = [echo("list -i"),
                                 ("net_list_row", {"ip": "192.168.1.20"}, "[?] 192.168.1.20")]

    ran = Job(boards, PORTS, stop_after=0, clock=Clock(step=0.1))

    assert ran.result.state == "failed"
    assert boards.sent == [("SIM7", "stopscan"), ("SIM7", "list -i")]


def test_a_board_that_started_on_another_address_is_stopped_and_the_scan_fails():
    boards = FakeBoards()
    scanning_ports(boards, address="192.168.1.99")

    ran = Job(boards, PORTS, stop_after=0)

    assert (ran.result.state, ran.result.message) == ("failed", radio_net.OTHER_ADDRESS.format(
        found="192.168.1.99", address="192.168.1.20") + f" {radio_net.STOP_WAS_SENT}")
    assert boards.sent == [("SIM7", "stopscan"), ("SIM7", "list -i"),
                           ("SIM7", "portscan -a -t 1"), ("SIM7", "stopscan")]
    assert ran.result.hosts == []


def test_a_port_another_address_printed_before_the_board_stopped_is_no_host_of_the_scan():
    boards = FakeBoards()
    scanning_ports(boards, address="192.168.1.99")
    boards.answers["stopscan"] = [port_open("192.168.1.99", 22), echo("stopscan"),
                                  ("scan_stopped", {}, STOP_LINE)]

    ran = Job(boards, PORTS, stop_after=0)

    assert ran.result.state == "failed"
    assert boards.sent[-1] == ("SIM7", "stopscan")
    assert ran.result.hosts == []


def test_a_list_that_cannot_be_asked_for_fails_the_scan():
    boards = FakeBoards()
    boards.refuse["list -i"] = "The port is closed."

    ran = Job(boards, PORTS, stop_after=0)

    assert (ran.result.state, ran.result.message) == (
        "failed", f"The port is closed. {radio_net.STOP_WAS_SENT}")


def test_the_board_s_progress_through_the_ports_is_handed_on_with_what_is_left():
    boards = FakeBoards()
    scanning_ports(boards)
    clock = Clock(step=0.25)

    ran = Job(boards, PORTS, clock=clock, stop_after=1,
              during=[port_progress("192.168.1.20", 1000), port_progress("192.168.1.20", 2000),
                      port_open("192.168.1.20", 2222)])

    first, second = ran.progress
    assert (first.task, second.task) == ("Port 1,000 of 65,535", "Port 2,000 of 65,535")
    assert first.percent == pytest.approx(1000 * 100 / 65535)
    assert second.percent == pytest.approx(2000 * 100 / 65535)
    assert first.remaining_s > 0 and second.remaining_s > 0


def test_progress_with_no_time_spent_yet_gives_nothing_for_what_is_left():
    boards = FakeBoards()
    scanning_ports(boards)
    # Time passes while the board goes quiet and its list is read, and stands still from the
    # scan's command on.
    clock = Clock(step=0.25)
    send = boards.send

    def still_from_the_command(port: str, command: str) -> None:
        if command.startswith("portscan"):
            clock.step = 0
        send(port, command)

    boards.send = still_from_the_command

    ran = Job(boards, PORTS, clock=clock, stop_after=1,
              during=[port_progress("192.168.1.20", 1000), port_open("192.168.1.20", 22)])

    assert [(told.task, told.remaining_s) for told in ran.progress] == [
        ("Port 1,000 of 65,535", None)]


def test_every_port_is_done_a_minute_after_the_line_for_port_65000():
    boards = FakeBoards()
    scanning_ports(boards)
    clock = Clock(step=0.25)

    ran = Job(boards, PORTS, clock=clock,
              during=[port_open("192.168.1.20", 22), port_progress("192.168.1.20", 64000),
                      port_progress("192.168.1.20", 65000)])

    assert (ran.result.state, ran.result.message, ran.result.warnings) == (
        "done", "", [radio_net.PORTS_TAIL.format(seconds="1 min 0 s")])
    assert boards.sent[-1] == ("SIM7", "stopscan")
    assert ran.hosts == [("192.168.1.20", "up", "connect-success", [22])]


def told_to_stop_at(boards: FakeBoards, clock: Clock) -> list[float]:
    """The times, by *clock*, at which the board was told to stop once the scan's command was
    sent."""
    at: list[float] = []
    send = boards.send

    def stamped(port: str, command: str) -> None:
        if command == "stopscan" and any(sent != "stopscan" for _port, sent in boards.sent):
            at.append(clock.now)
        send(port, command)

    boards.send = stamped
    return at


def test_a_quick_board_gets_a_minute_for_the_ports_after_its_last_line():
    boards = FakeBoards()
    scanning_ports(boards)
    clock = Clock(step=0.25)
    stops, line = told_to_stop_at(boards, clock), []

    ran = Job(boards, PORTS, clock=clock, during=[
        port_progress("192.168.1.20", 65000), lambda: line.append(clock.now)])

    assert ran.result.state == "done"
    assert 60 <= stops[0] - line[0] < 62, "a minute, counted from the line for port 65,000"
    assert len(stops) == 1


def test_a_slow_board_gets_twice_what_its_last_ports_take_at_the_pace_it_has_had():
    boards = FakeBoards()
    scanning_ports(boards)
    clock = Clock(step=0.25)
    stops, line = told_to_stop_at(boards, clock), []

    def the_board_takes_its_time() -> None:
        clock.now += 13_000             # 0.2 s for each of the 65,000 ports so far

    ran = Job(boards, PORTS, clock=clock, during=[
        the_board_takes_its_time, port_progress("192.168.1.20", 65000),
        lambda: line.append(clock.now)])

    assert ran.result.state == "done"
    # 535 ports are left. At 0.2 s each they take 107 s, and the board gets twice that. A
    # minute would have stopped it with 235 ports untried.
    assert 214 <= stops[0] - line[0] < 217


def test_a_slow_board_is_said_to_have_had_the_time_it_was_given_for_the_last_ports():
    boards = FakeBoards()
    scanning_ports(boards)
    clock = Clock(step=0.25)

    def the_board_takes_its_time() -> None:
        clock.now += 13_000             # 0.2 s for each of the 65,000 ports so far

    ran = Job(boards, PORTS, clock=clock, during=[
        the_board_takes_its_time, port_progress("192.168.1.20", 65000)])

    # Twice what 535 ports take at 0.2 s each.
    assert ran.result.warnings == [radio_net.PORTS_TAIL.format(seconds="3 min 34 s")]


def test_every_port_of_one_address_stays_pointed_at_it_when_the_board_prints_its_subnet():
    boards = FakeBoards()
    scanning_ports(boards)

    ran = Job(boards, PORTS, clock=Clock(step=0.25),
              during=[port_progress("192.168.1.20", 65000)])

    assert ran.result.state == "done"
    assert ran.result.targets == ["192.168.1.20"], "the subnet took the place of the address"


def test_every_port_of_an_address_the_board_does_not_list_is_still_pointed_at_it():
    boards = FakeBoards()
    boards.answers["list -i"] = [echo("list -i"), listed(0, "192.168.1.7")]

    ran = Job(boards, PORTS)

    assert (ran.result.state, ran.result.targets) == ("failed", ["192.168.1.20"])


def test_a_minute_is_counted_from_the_line_for_port_65000_and_not_from_an_earlier_one():
    boards = FakeBoards()
    scanning_ports(boards)
    looks = iter(range(100_000))

    class Later(Job):
        def _stop(self) -> bool:
            super()._stop()
            return next(looks) >= 400

    ran = Later(boards, PORTS, clock=Clock(step=0.25),
                during=[port_progress("192.168.1.20", 64000)])

    assert ran.result.state == "cancelled", "the line for port 64,000 ended the scan"


def test_every_port_with_none_reported_open_leaves_the_last_ports_unknown():
    # The board prints nothing when it has tried the last port, so a quiet board after its line
    # for port 65,000 may not have tried the 535 ports after it.
    boards = FakeBoards()
    scanning_ports(boards)

    ran = Job(boards, PORTS, clock=Clock(step=0.25),
              during=[port_progress("192.168.1.20", 65000)])

    assert (ran.result.state, ran.result.message, ran.result.warnings, ran.result.hosts) == (
        "done", "The board reported no open port of 192.168.1.20.", [
            "The board prints nothing when it has tried the last port. The last progress line "
            "said port 65,000, and the board was given 1 min 0 s after it for the 535 ports "
            "left, so this app cannot tell whether every one of them was tried. A port that is "
            "not listed is not known to be closed."], [])


def test_the_last_ports_are_said_to_have_had_the_time_the_board_was_given():
    # The app looks again only a while after the minute was over. The board was given a minute.
    boards = FakeBoards()
    scanning_ports(boards)
    clock, late = Clock(step=0.25), []

    class LookedLate(Job):
        def _stop(self) -> bool:
            if self.progress and not late:
                late.append(clock.now)
                clock.now += 63
            return super()._stop()

    ran = LookedLate(boards, PORTS, clock=clock, during=[port_progress("192.168.1.20", 65000)])

    assert late and ran.result.warnings == [radio_net.PORTS_TAIL.format(seconds="1 min 0 s")]


def test_every_port_that_was_stopped_early_is_cancelled_and_says_how_far_the_board_was():
    boards = FakeBoards()
    scanning_ports(boards)

    ran = Job(boards, PORTS, stop_after=1,
              during=[port_progress("192.168.1.20", 12000), port_open("192.168.1.20", 12345)])

    assert (ran.result.state, ran.result.message) == ("cancelled",
                                                      "Stopped at port 12,000 of 65,535.")
    assert ran.result.warnings == [] and ran.hosts[0][3] == [12345]


def test_every_port_that_was_stopped_before_any_progress_says_so():
    boards = FakeBoards()
    scanning_ports(boards)

    ran = Job(boards, PORTS, stop_after=0)

    assert (ran.result.state, ran.result.message) == ("cancelled",
                                                      radio_net.PORTS_NOT_REACHED)


def test_every_port_that_was_stopped_from_outside_is_cancelled_and_says_both():
    boards = FakeBoards()
    scanning_ports(boards)

    ran = Job(boards, PORTS, during=[port_progress("192.168.1.20", 3000), echo("stopscan"),
                                     ("scan_stopped", {}, STOP_LINE)])

    assert ran.result.state == "cancelled"
    assert ran.result.message == ("A stopscan was sent to this board from outside this scan. "
                                  "Stopped at port 3,000 of 65,535.")
    assert boards.sent[-1] == ("SIM7", "portscan -a -t 1"), "no second stop is sent"


def test_a_length_is_not_what_ends_every_port_of_an_address():
    # The routes give this scan no length. If one came, the board's own progress still decides.
    assert PORTS.command == "", "the number is not known until the board's list is read"
