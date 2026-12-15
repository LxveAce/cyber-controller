"""A simulated board can run one job at a time. Compare live host records with the saved scan."""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone

import pytest

from src.core.recon import service as service_module
from src.core.recon.radio import RadioRefused
from src.core.recon.radio_net import NetScan
from src.core.recon.scan_store import ScanStore
from src.core.recon.service import ReconService
from tests.recon_fakes import (
    STOP_LINE,
    FakeBoards,
    StoreWrites,
    echo,
    host_up,
    listed,
    net_started,
    port_open,
    port_progress,
    waits_not_made,
)

NOW = datetime(2026, 11, 12, 20, 0, 0, tzinfo=timezone.utc)
PING = NetScan("ping")
SSH = NetScan("service", service="ssh")
PORTS = NetScan("ports", address="192.168.1.20")


@pytest.fixture
def boards():
    made = FakeBoards()
    made.answers["pingscan"] = net_started("pingscan", "ping")
    made.answers["portscan -s ssh"] = net_started("portscan -s ssh", "service")
    made.answers["list -i"] = [echo("list -i"), listed(0, "192.168.1.7"), listed(1, "192.168.1.20")]
    made.answers["portscan -a -t 1"] = net_started("portscan -a -t 1", "ports",
                                                   address="192.168.1.20")
    return made


@pytest.fixture
def service(tmp_path, boards):
    made = ReconService(ScanStore(tmp_path / "scans"), boards=boards, now=lambda: NOW)
    yield made
    made.cancel_all()
    wait_until(lambda: not made._live)


def wait_until(true, seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if true():
            return
        time.sleep(0.01)
    raise AssertionError("it did not happen in time")


def hosts(service, scan_id) -> list[tuple[str, list[int]]]:
    return [(host.key, [port.port for port in host.ports])
            for host in service.get(scan_id)[0].hosts]


def ended(service, scan_id):
    wait_until(lambda: scan_id not in service._live)
    return service.get(scan_id)[0]


def running(service, boards, plan, seconds=None):
    """A started scan whose board is being watched and has printed its start."""
    started = service.start_radio_net("SIM7", plan, seconds)
    wait_until(lambda: boards.watched() == 1 and len(boards.sent) >= (3 if plan.kind == "ports"
                                                                      else 2))
    return started


def test_a_started_sweep_is_a_running_scan_of_the_radio_engine(service, boards):
    started = service.start_radio_net("SIM7", PING, None)

    assert (started.state, started.engine, started.label, started.command) == (
        "running", "radio", "Ping sweep", "pingscan")
    assert started.scanner == "ESP32 Marauder v1.20.0 on SIM7" and started.targets == []
    wait_until(lambda: boards.sent == [("SIM7", "stopscan"), ("SIM7", "pingscan")])
    assert service.sightings(started.id) == ([], 0), "a scan of hosts has no sightings"


def test_hosts_come_while_the_sweep_runs_and_a_port_adds_to_the_host_it_belongs_to(
        service, boards):
    started = running(service, boards, SSH)

    boards.hear("SIM7", *host_up("192.168.1.7", "arp"))
    boards.hear("SIM7", *host_up("192.168.1.9", "arp"))
    wait_until(lambda: len(hosts(service, started.id)) == 2)
    boards.hear("SIM7", *port_open("192.168.1.7", 22))
    wait_until(lambda: hosts(service, started.id)[0][1] == [22])

    assert hosts(service, started.id) == [("192.168.1.7", [22]), ("192.168.1.9", [])]
    # A host that is not the first takes the place of its own record, and of no other.
    boards.hear("SIM7", *port_open("192.168.1.9", 22))
    wait_until(lambda: hosts(service, started.id)[1][1] == [22])
    assert hosts(service, started.id) == [("192.168.1.7", [22]), ("192.168.1.9", [22])]
    scan, progress = service.get(started.id)
    assert scan.state == "running" and progress is None


def test_a_stopped_sweep_is_done_with_its_hosts_and_the_board_s_subnet_on_disk(
        service, boards, tmp_path):
    started = running(service, boards, PING)
    boards.hear("SIM7", *host_up("192.168.1.7"))
    wait_until(lambda: hosts(service, started.id))

    assert service.cancel(started.id) is True
    scan = ended(service, started.id)

    assert (scan.state, scan.message) == ("done", "")
    assert scan.targets == ["192.168.1.0/24"], "the subnet the board printed for itself"
    assert (scan.hosts_up, scan.hosts_total) == (None, None)
    assert len(scan.warnings) == 1 and scan.warnings[0].startswith(
        "The board does not say when a sweep is finished")
    assert scan.finished_at == NOW.isoformat() and scan.elapsed_s is not None
    assert boards.sent == [("SIM7", "stopscan"), ("SIM7", "pingscan"), ("SIM7", "stopscan")]
    folder = tmp_path / "scans" / started.id
    saved = json.loads((folder / "hosts.json").read_text(encoding="utf-8"))
    assert [host["addresses"][0]["addr"] for host in saved] == ["192.168.1.7"]
    assert not (folder / "sightings.json").exists() or json.loads(
        (folder / "sightings.json").read_text(encoding="utf-8"))["sightings"] == []
    output = (folder / "output.txt").read_text(encoding="utf-8")
    assert output.splitlines()[:4] == ["#stopscan", STOP_LINE, "#pingscan",
                                       "StartingPing Scan. Stop with stopscan"]
    assert "IP address: 192.168.1.50" in output and STOP_LINE in output


def test_every_port_of_an_address_gets_its_command_from_the_board_s_list(service, boards):
    started = service.start_radio_net("SIM7", PORTS, None)
    assert (started.label, started.command) == ("All ports of 192.168.1.20", "")
    assert started.targets == ["192.168.1.20"], "it is pointed at one address from the start"
    wait_until(lambda: len(boards.sent) == 3)

    boards.hear("SIM7", *port_progress("192.168.1.20", 2000))
    boards.hear("SIM7", *port_open("192.168.1.20", 2222))
    wait_until(lambda: hosts(service, started.id) == [("192.168.1.20", [2222])])
    progress = service.get(started.id)[1]
    service.cancel(started.id)
    scan = ended(service, started.id)

    assert boards.sent == [("SIM7", "stopscan"), ("SIM7", "list -i"),
                           ("SIM7", "portscan -a -t 1"), ("SIM7", "stopscan")]
    assert scan.command == "portscan -a -t 1", "the number came from the board's own list"
    assert scan.targets == ["192.168.1.20"], "and not the subnet the board printed"
    assert (scan.state, scan.message) == ("cancelled", "Stopped at port 2,000 of 65,535.")
    assert progress["task"] == "Port 2,000 of 65,535"
    assert progress["percent"] == pytest.approx(2000 * 100 / 65535)
    assert "remaining_s" in progress


def test_a_running_scan_whose_start_came_after_other_lines_says_so_before_it_ends(
        service, boards):
    boards.answers["pingscan"] = net_started("pingscan", "ping", after_other_lines=True)
    started = running(service, boards, PING)

    wait_until(lambda: service.get(started.id)[1] is not None)
    scan, progress = service.get(started.id)

    assert scan.state == "running"
    assert progress["task"] == service_module.radio_net.UNSURE_LIVE


def test_a_sweep_with_a_length_ends_by_itself(service, boards):
    started = service.start_radio_net("SIM7", PING, 0.2)

    scan = ended(service, started.id)

    assert scan.state == "done" and boards.sent[-1] == ("SIM7", "stopscan")


def test_a_board_that_has_joined_no_network_is_a_failed_scan_with_the_reason(
        service, boards, monkeypatch):
    boards.answers["pingscan"] = [echo("pingscan")]
    monkeypatch.setattr(service_module.radio_net, "START_WITHIN_S", 0.2)

    scan = ended(service, service.start_radio_net("SIM7", PING, None).id)

    assert scan.state == "failed" and scan.message.startswith(
        "The board did not start the scan. It scans only a network it has joined.")
    assert boards.sent == [("SIM7", "stopscan"), ("SIM7", "pingscan")]


def test_a_board_has_one_job_at_a_time_whatever_the_job_is(service, boards):
    survey = service.start_radio_survey("SIM7", "wifi", None)
    with pytest.raises(RadioRefused, match="already has a Recon job"):
        service.start_radio_net("SIM7", PING, None)
    service.cancel(survey.id)
    ended(service, survey.id)

    sweep = running(service, boards, PING)
    with pytest.raises(RadioRefused, match="already has a Recon job"):
        service.start_radio_survey("SIM7", "bluetooth", None)
    with pytest.raises(RadioRefused, match="already has a Recon job"):
        service.start_radio_net("SIM7", SSH, None)
    assert {scan.id for scan in service.list()} == {sweep.id, survey.id}, "nothing else was made"


def test_a_port_with_no_board_on_it_starts_nothing(service):
    with pytest.raises(RadioRefused, match="No board that runs Marauder is connected on SIM9"):
        service.start_radio_net("SIM9", PING, None)

    assert service.list() == []


def test_the_hosts_of_a_running_sweep_are_written_to_disk_now_and_then(
        service, boards, tmp_path, monkeypatch):
    monkeypatch.setattr(service_module, "HOSTS_SAVE_INTERVAL_S", 0)
    started = running(service, boards, SSH)

    boards.hear("SIM7", *host_up("192.168.1.7", "arp"))
    boards.hear("SIM7", *port_open("192.168.1.7", 22))
    wait_until(lambda: hosts(service, started.id) == [("192.168.1.7", [22])])

    saved = json.loads((tmp_path / "scans" / started.id / "hosts.json").read_text("utf-8"))
    assert [(host["addresses"][0]["addr"], [port["port"] for port in host["ports"]])
            for host in saved] == [("192.168.1.7", [22])]


def test_a_disk_that_cannot_be_written_while_a_sweep_runs_does_not_end_the_sweep(
        service, boards, monkeypatch):
    """Exhaust all retries for one save so the next save has to recover the missing data."""
    waits_not_made(monkeypatch)
    monkeypatch.setattr(service_module, "HOSTS_SAVE_INTERVAL_S", 0)
    saves = StoreWrites(service.store, "save", lambda scan, output=None: len(scan.hosts),
                        refuse=(1, 2, 3))
    started = running(service, boards, PING)

    boards.hear("SIM7", *host_up("192.168.1.7"))
    boards.hear("SIM7", *host_up("192.168.1.9"))
    wait_until(lambda: len(hosts(service, started.id)) == 2 or started.id not in service._live)
    service.cancel(started.id)
    scan = ended(service, started.id)

    assert scan.state == "done" and scan.message == ""
    assert saves.handed[:4] == [1, 1, 1, 2] and saves.written[:1] == [2]


def test_a_sweep_is_among_the_kept_scans_with_its_hosts(service, boards):
    started = running(service, boards, PING)
    boards.hear("SIM7", *host_up("192.168.1.7"))
    wait_until(lambda: hosts(service, started.id))
    service.cancel(started.id)
    ended(service, started.id)

    kept, unreadable = service.kept()

    assert [(scan.id, [host.key for host in scan.hosts], heard) for scan, heard in kept] == [
        (started.id, ["192.168.1.7"], [])]
    assert unreadable == []
