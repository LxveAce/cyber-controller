"""A radio survey through the real app: the route, the service, the app's gated send, the device
manager, the hub and its Marauder parser, with a simulated board on a simulated port. No real
port is opened."""
from __future__ import annotations

import copy
import threading
import time
from itertools import count
from types import SimpleNamespace

import pytest

pytest.importorskip("flask")

from src.config import settings as app_settings  # noqa: E402
from src.core.cross_comm import EventBus, TargetPool  # noqa: E402
from src.core.cross_comm_hub import CrossCommHub  # noqa: E402
from src.core.device_manager import DeviceManager  # noqa: E402
from src.core.flash_engine import FlashEngine  # noqa: E402
from src.core.recon import radio, radio_net  # noqa: E402
from src.core.recon.scan_store import ScanStore  # noqa: E402
from src.core.recon.service import ReconService  # noqa: E402
from src.core.serial_handler import WriteDisposition  # noqa: E402
from src.models.device import Device  # noqa: E402
from src.security.audit_trail import AuditTrail  # noqa: E402
from src.ui.web import app as webapp  # noqa: E402
from src.ui.web.recon_boards import AppBoards  # noqa: E402
from tests.support.sim_devices import plug  # noqa: E402
from tests.support.sim_gate import Gate  # noqa: E402
from tests.support.sim_marauder import Lan, LanHost, Marauder  # noqa: E402

HDR = {"X-CSRF-Token": "tok"}
WIFI = {"engine": "radio", "board": "SIM7", "mode": "wifi"}
BLUETOOTH = {"engine": "radio", "board": "SIM7", "mode": "bluetooth"}
START_LINE = "Scanning for APs and Stations. Stop with stopscan"
#: The most a test waits for another thread to get somewhere. It ends a test that would hang, and
#: no test is paced by it.
HAND_OVER_LIMIT = 60.0


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    state = copy.deepcopy(app_settings.DEFAULTS)
    state["_disclaimer_ack"] = True
    monkeypatch.setattr(app_settings, "load_settings", lambda: copy.deepcopy(state))


def wait_until(true, seconds: float = HAND_OVER_LIMIT) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if true():
            return
        time.sleep(0.01)
    raise AssertionError("it did not happen in time")


class Bench:
    """The app with boards plugged into simulated ports. A board's clock runs fast, so a scan
    that hears a row every 0.4 seconds takes no time."""

    def __init__(self, tmp_path, monkeypatch, boards: dict, firmware: dict, audit=None) -> None:
        self.conns = plug(boards, monkeypatch.setattr, speed=100)
        self.dm = DeviceManager(identify_on_connect=lambda: False)
        bus = EventBus()
        self.pool = TargetPool(bus)
        self.hub = CrossCommHub(self.dm, bus, self.pool)
        for port in boards:
            self.dm.add_device(Device(port=port, firmware=firmware.get(port, "")))
            self.dm.open_connection(port, owner="web")
        self.app, _socketio = webapp.create_app(
            self.dm, FlashEngine(), bus, self.pool, host_shell_loopback=True, audit=audit,
            recon=lambda start_thread: self._recon(tmp_path, start_thread))
        self.app.config["cc_hub"] = self.hub
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"

    def _recon(self, tmp_path, start_thread):
        self.service = ReconService(ScanStore(tmp_path / "scans"), start_thread=start_thread)
        return self.service

    def post(self, path, body=None):
        return self.client.post(path, json=body or {}, headers=HDR)

    def scan(self, scan_id) -> dict:
        return self.client.get(f"/api/recon/scans/{scan_id}").get_json()

    def begin_close(self) -> None:
        self.closing = True
        self.app.extensions["cc_begin_close"]()

    def close(self) -> None:
        self.service.cancel_all()
        wait_until(lambda: not self.service._live)
        if not getattr(self, "closing", False):
            self.begin_close()
        self.app.extensions["cc_finish_close"]()
        self.hub.close()
        for conn in self.conns.values():
            conn.close()


@pytest.fixture
def bench(tmp_path, monkeypatch):
    made = []

    def bench_(boards=None, firmware=None, audit=None):
        boards = boards if boards is not None else {"SIM7": Marauder()}
        firmware = firmware if firmware is not None else {port: "marauder" for port in boards}
        made.append(Bench(tmp_path, monkeypatch, boards, firmware, audit))
        return made[-1]

    yield bench_
    for one in made:
        one.close()


def test_a_wifi_survey_with_a_board_from_start_to_stop(bench):
    rig = bench()
    board = rig.conns["SIM7"].board

    assert rig.client.get("/api/recon/engines").get_json()["radio"] == {
        "available": True, "boards": [{"port": "SIM7", "version": ""}],
        "services": radio_net.SERVICES}
    started = rig.post("/api/recon/scans", WIFI)
    assert started.status_code == 202, started.get_json()
    scan_id = started.get_json()["scan"]["id"]
    wait_until(lambda: len(rig.scan(scan_id)["sightings"]) == 5)
    assert board.scanning is True

    assert rig.post(f"/api/recon/scans/{scan_id}/cancel").status_code == 200
    wait_until(lambda: scan_id not in rig.service._live)
    answer = rig.scan(scan_id)

    assert (answer["scan"]["state"], answer["scan"]["warnings"]) == ("done", [])
    assert answer["scan"]["scanner"] == "ESP32 Marauder on SIM7"
    assert rig.conns["SIM7"].written == ["scanall\n", "stopscan\n"] and board.scanning is False
    assert [(seen["kind"], seen["address"], seen["name"], seen["channel"], seen["rssi"], seen["ap"])
            for seen in answer["sightings"]] == [
        ("ap", "02:00:00:aa:bb:01", "HomeNet", 6, -52, ""),
        ("ap", "02:00:00:aa:bb:02", "Cafe Guest", 11, -61, ""),
        ("station", "02:00:00:cc:dd:01", "", None, None, "02:00:00:aa:bb:01"),
        ("ap", "02:00:00:aa:bb:04", "", 3, -80, ""),
        ("station", "02:00:00:cc:dd:02", "", None, None, "02:00:00:aa:bb:02")]
    output = rig.client.get(f"/api/recon/scans/{scan_id}/output").get_json()["text"]
    assert "#scanall" in output and START_LINE in output and "Stopping WiFi tran/recv" in output
    assert rig.conns["SIM7"].listener_errors == []
    assert rig.pool.count == 5, "the shared target list no longer gets what a board sees"


ORDINARY = {"wifi": (WIFI, "scanall", START_LINE),
            "bluetooth": (BLUETOOTH, "sniffbt", "StartingBluetooth scan. Stop with stopscan")}


@pytest.mark.parametrize("mode", ORDINARY)
def test_a_survey_the_board_starts_and_stops_is_saved_as_done_with_nothing_to_warn_of(
        bench, mode):
    body, command, start = ORDINARY[mode]
    rig = bench({"SIM7": Marauder(screen=True)})

    started = rig.post("/api/recon/scans", body)
    assert started.status_code == 202, started.get_json()
    scan_id = started.get_json()["scan"]["id"]
    output = f"/api/recon/scans/{scan_id}/output"
    wait_until(lambda: start in rig.client.get(output).get_json()["text"])
    assert rig.post(f"/api/recon/scans/{scan_id}/cancel").status_code == 200
    wait_until(lambda: scan_id not in rig.service._live)

    saved = rig.scan(scan_id)["scan"]
    assert (saved["state"], saved["message"], saved["warnings"], saved["command"],
            saved["scanner"]) == ("done", "", [], command, "ESP32 Marauder on SIM7")
    assert rig.conns["SIM7"].written == [command + "\n", "stopscan\n"]
    text = rig.client.get(output).get_json()["text"]
    assert ["#" + command, start, "#stopscan", "Stopping WiFi tran/recv"] == [
        line for line in text.splitlines()
        if line in ("#" + command, start, "#stopscan", "Stopping WiFi tran/recv")]
    assert rig.conns["SIM7"].listener_errors == []


def test_a_survey_does_not_stop_a_scan_that_somebody_else_started(bench, monkeypatch):
    rig = bench()
    board = rig.conns["SIM7"].board
    monkeypatch.setattr(radio, "START_WITHIN_S", 0.3)
    # The board's thread hands its lines on. The survey starts once the app has heard the line
    # of the scan that runs: else it can hear that line as the start of its own.
    heard = threading.Event()
    rig.conns["SIM7"].on_line(lambda line: line == START_LINE and heard.set())
    typed = rig.post("/api/command", {"port": "SIM7", "command": "scanall"})
    assert typed.status_code == 200 and board.scanning is True
    assert heard.wait(HAND_OVER_LIMIT), "the board's start line never reached the app"

    scan_id = rig.post("/api/recon/scans", WIFI).get_json()["scan"]["id"]
    wait_until(lambda: scan_id not in rig.service._live)

    answer = rig.scan(scan_id)["scan"]
    assert answer["state"] == "failed" and answer["message"] == radio.NOT_STARTED
    assert rig.conns["SIM7"].written == ["scanall\n", "scanall\n"]
    assert board.scanning is True, "the survey stopped a scan it had not started"


def test_a_stop_typed_in_the_console_ends_the_survey(bench):
    rig = bench({"SIM7": Marauder(row_seconds=3600)})
    scan_id = rig.post("/api/recon/scans", WIFI).get_json()["scan"]["id"]
    wait_until(lambda: rig.conns["SIM7"].board.scanning)

    assert rig.post("/api/command", {"port": "SIM7", "command": "stopscan"}).status_code == 200
    wait_until(lambda: scan_id not in rig.service._live)

    answer = rig.scan(scan_id)["scan"]
    assert (answer["state"], answer["message"]) == ("done", radio.STOPPED_ELSEWHERE)
    assert rig.conns["SIM7"].written == ["scanall\n", "stopscan\n"], "the stop was sent twice"


def test_a_board_that_is_unplugged_leaves_what_it_saw(bench):
    rig = bench()
    scan_id = rig.post("/api/recon/scans", WIFI).get_json()["scan"]["id"]
    wait_until(lambda: len(rig.scan(scan_id)["sightings"]) >= 2)

    rig.dm.close_connection("SIM7", owner="web")
    wait_until(lambda: scan_id not in rig.service._live)

    answer = rig.scan(scan_id)
    assert answer["scan"]["state"] == "interrupted" and len(answer["sightings"]) >= 2
    assert rig.conns["SIM7"].written == ["scanall\n"]


def test_closing_the_app_stops_a_survey_and_tells_the_board(bench):
    rig = bench({"SIM7": Marauder(row_seconds=3600)})
    board = rig.conns["SIM7"].board
    scan_id = rig.post("/api/recon/scans", WIFI).get_json()["scan"]["id"]
    wait_until(lambda: board.scanning)

    rig.begin_close()
    wait_until(lambda: scan_id not in rig.service._live)

    assert rig.conns["SIM7"].written == ["scanall\n", "stopscan\n"] and board.scanning is False
    assert rig.service.store.load(scan_id).state == "done"


def test_a_password_typed_in_the_console_during_a_survey_is_not_kept_in_its_output(bench):
    rig = bench({"SIM7": Marauder(row_seconds=3600)})
    scan_id = rig.post("/api/recon/scans", WIFI).get_json()["scan"]["id"]
    wait_until(lambda: rig.conns["SIM7"].board.scanning)

    typed = rig.post("/api/command", {"port": "SIM7", "command": "join -a 0 -p hunter2secret"})
    assert typed.status_code == 200, typed.get_json()
    wait_until(lambda: "#join" in rig.client.get(
        f"/api/recon/scans/{scan_id}/output").get_json()["text"])
    rig.post(f"/api/recon/scans/{scan_id}/cancel")
    wait_until(lambda: scan_id not in rig.service._live)

    output = rig.client.get(f"/api/recon/scans/{scan_id}/output").get_json()["text"]
    kept = (rig.service.store.root / scan_id / "output.txt").read_text(encoding="utf-8")
    assert "#join -a 0 -p [removed]" in output and "hunter2secret" not in output
    assert "hunter2secret" not in kept
    assert rig.conns["SIM7"].written[1] == "join -a 0 -p hunter2secret\n", (
        "the board gets the command as it was typed")


def test_a_survey_hears_its_own_board_and_no_other(bench):
    rig = bench({"SIM7": Marauder(row_seconds=3600), "SIM8": Marauder()})
    scan_id = rig.post("/api/recon/scans", WIFI).get_json()["scan"]["id"]
    wait_until(lambda: rig.conns["SIM7"].board.scanning)

    assert rig.post("/api/command", {"port": "SIM8", "command": "scanall"}).status_code == 200
    wait_until(lambda: rig.pool.count == 5)       # the other board's rows have all been read
    time.sleep(0.1)

    output = rig.client.get(f"/api/recon/scans/{scan_id}/output").get_json()["text"]
    assert rig.scan(scan_id)["sightings"] == [] and "HomeNet" not in output


def test_a_survey_that_has_ended_no_longer_hears_the_port(bench):
    rig = bench()
    before = len(rig.hub.ingestor._event_observers)
    scan_id = rig.post("/api/recon/scans", WIFI).get_json()["scan"]["id"]
    wait_until(lambda: rig.conns["SIM7"].board.scanning)
    assert len(rig.hub.ingestor._event_observers) == before + 1

    rig.post(f"/api/recon/scans/{scan_id}/cancel")
    wait_until(lambda: scan_id not in rig.service._live)

    assert len(rig.hub.ingestor._event_observers) == before


def test_only_a_board_known_to_run_marauder_is_offered(bench):
    rig = bench({"SIM7": Marauder(), "SIM8": Marauder(), "SIM9": Marauder()},
                firmware={"SIM7": "marauder", "SIM8": "", "SIM9": "flipper"})

    offered = rig.client.get("/api/recon/engines").get_json()["radio"]["boards"]
    refused = rig.post("/api/recon/scans", {**WIFI, "board": "SIM8"})

    assert [board["port"] for board in offered] == ["SIM7"]
    assert rig.hub.ingestor.parser_for("SIM8").protocol_name == "marauder", (
        "the hub reads a board of unknown firmware as a Marauder, which is why the list must "
        "not go by the parser alone")
    assert refused.status_code == 409 and refused.get_json()["error"] == "board"
    assert rig.conns["SIM8"].written == [] and rig.service.list() == []


def test_a_board_is_given_the_version_it_reported_and_no_other(bench):
    rig = bench({"SIM7": Marauder(), "SIM8": Marauder()})
    first, second = sorted(rig.dm.list_devices(), key=lambda device: device.port)
    first.fw_banner = "ESP32 Marauder v1.20.0 by JustCallMeKoko"
    second.fw_banner = "no version in this line, and 10.0.0.5 is no version"

    offered = rig.client.get("/api/recon/engines").get_json()["radio"]["boards"]
    started = rig.post("/api/recon/scans", WIFI).get_json()["scan"]

    assert sorted(offered, key=lambda board: board["port"]) == [
        {"port": "SIM7", "version": "v1.20.0"}, {"port": "SIM8", "version": ""}]
    assert started["scanner"] == "ESP32 Marauder v1.20.0 on SIM7"


def test_with_no_hub_no_board_is_offered_and_no_port_is_watched():
    # Before the hub is there and after it has gone.
    boards = AppBoards(object(), lambda port, command, confirmed: (200, {}), lambda: None)

    assert boards.list() == []
    with pytest.raises(radio.RadioRefused, match="not reading any board"):
        boards.watch("SIM7", lambda *parsed: None)


def test_a_radio_job_is_told_when_the_port_last_read_bytes_and_none_before_any_came():
    # The serial reader stamps every read that held a byte, a line end or not, and sets the
    # stamp only once bytes came.
    connections = {"SIM7": SimpleNamespace(heard_at=7.5), "SIM8": SimpleNamespace()}
    devices = SimpleNamespace(get_connection=connections.get)
    boards = AppBoards(devices, lambda port, command, confirmed: (200, {}), lambda: None)

    assert [boards.heard_at(port) for port in ("SIM7", "SIM8", "SIM9")] == [7.5, None, None]


def test_a_board_whose_port_is_closed_is_not_offered(bench):
    rig = bench()

    rig.dm.close_connection("SIM7", owner="web")

    assert rig.client.get("/api/recon/engines").get_json()["radio"] == {
        "available": False, "boards": [], "services": radio_net.SERVICES}


def test_a_board_at_its_dead_man_s_switch_prompt_is_sent_nothing(bench):
    gate = Gate("hunter2")
    rig = bench({"SIM7": gate}, firmware={"SIM7": "marauder"})
    rig.conns["SIM7"].power_on()
    wait_until(lambda: rig.dm.gate("SIM7") is not None)

    scan_id = rig.post("/api/recon/scans", WIFI).get_json()["scan"]["id"]
    wait_until(lambda: scan_id not in rig.service._live)

    answer = rig.scan(scan_id)["scan"]
    assert answer["state"] == "failed" and "Dead Man" in answer["message"], answer["message"]
    assert rig.conns["SIM7"].written == [] and gate.attempts_spent == 0


def reports(answer) -> list[tuple]:
    return [(seen["kind"], seen["address"], seen["name"], seen["rssi"], seen["rows"])
            for seen in answer["sightings"]]


def test_a_bluetooth_survey_on_a_build_with_a_screen(bench):
    rig = bench({"SIM7": Marauder(screen=True)})

    scan_id = rig.post("/api/recon/scans", BLUETOOTH).get_json()["scan"]["id"]
    wait_until(lambda: len(rig.scan(scan_id)["sightings"]) == 2)
    assert rig.scan(scan_id)["scan"]["state"] == "running"
    rig.post(f"/api/recon/scans/{scan_id}/cancel")
    wait_until(lambda: scan_id not in rig.service._live)

    answer = rig.scan(scan_id)
    assert (answer["scan"]["state"], answer["scan"]["warnings"]) == ("done", [])
    assert (answer["scan"]["label"], answer["scan"]["command"]) == ("Bluetooth survey", "sniffbt")
    # A row names a device by its name or else by its address, and does not say which. So an
    # address in that place is a label, and the report has no address of its own.
    assert reports(answer) == [("ble_report", "", "Tracker", -60, 1),
                               ("ble_report", "", "02:00:00:ee:ff:02", -72, 1)]
    assert rig.conns["SIM7"].written == ["sniffbt\n", "stopscan\n"]
    assert rig.conns["SIM7"].listener_errors == []


def test_a_bluetooth_survey_on_a_build_with_no_screen_gets_its_rows_at_the_stop(bench):
    rig = bench({"SIM7": Marauder()})
    board = rig.conns["SIM7"].board

    scan_id = rig.post("/api/recon/scans", BLUETOOTH).get_json()["scan"]["id"]
    wait_until(lambda: len(board.ble_devices) == 2)
    assert rig.scan(scan_id)["sightings"] == [], "rows with no line end were read before one came"
    rig.post(f"/api/recon/scans/{scan_id}/cancel")
    wait_until(lambda: scan_id not in rig.service._live)

    answer = rig.scan(scan_id)
    assert (answer["scan"]["state"], answer["scan"]["warnings"]) == ("done", [radio.LATE_ROWS])
    assert reports(answer) == [("ble_report", "", "Tracker", -60, 1),
                               ("ble_report", "", "02:00:00:ee:ff:02", -72, 1)]
    assert [row["label"] for row in rig.hub.ingestor.ble_observations()] == [
        "Tracker", "02:00:00:ee:ff:02"], "the reports list got the rows as one label"
    assert rig.conns["SIM7"].listener_errors == []


# A /29: the addresses .17 to .22, of which .20 is the board's own.
LAN = Lan(ip="192.168.1.20", netmask="255.255.255.248", hosts=(
    LanHost("192.168.1.17", open_ports=(22, 80)),
    LanHost("192.168.1.19", ping=False),
    LanHost("192.168.1.22", open_ports=(2000,)),
))


def net(mode: str, **more) -> dict:
    return {"engine": "radio", "board": "SIM7", "mode": mode, "confirm": True, **more}


@pytest.mark.parametrize("request_body", [
    net("ping"), net("arp"), net("service", service="ssh"), net("ports", address="192.168.1.17"),
])
def test_network_warning_precedes_the_job_and_every_board_write(bench, request_body):
    rig = bench({"SIM7": Marauder(lan=LAN)})
    body = {key: value for key, value in request_body.items() if key != "confirm"}
    for attempt in (body, {**body, "confirm": 1}, {**body, "confirm": "true"}):
        response = rig.post("/api/recon/scans", attempt)
        assert response.status_code == 409
        refusal = response.get_json()
        assert refusal["error"] == "confirm_required"
        assert "network traffic" in " ".join(refusal["reasons"])
    assert rig.service.list() == []
    assert rig.conns["SIM7"].written == []


def test_one_acknowledgement_applies_to_only_one_matching_write_in_one_job():
    approvals = []

    def send(port, command, confirmed):
        approvals.append(confirmed)
        return 200, {"disposition": WriteDisposition.HOST_WRITE_COMPLETE}

    boards = AppBoards(None, send, lambda: None)
    plan = radio_net.NetScan("ping")
    job = boards.for_job("reviewed", count(1), consent=("SIM7", plan))
    other = boards.for_job("another", count(1))
    other.send("SIM7", plan.command)
    job.send("SIM8", plan.command)
    job.send("SIM7", "arpscan")
    job.send("SIM7", plan.command)
    job.send("SIM7", plan.command)
    assert approvals == [False, False, False, True, False]


def hosts_of(answer) -> list[tuple]:
    return [(found["addresses"][0]["addr"], found["status"], found["reason"],
             [port["port"] for port in found["ports"]]) for found in answer["scan"]["hosts"]]


def run_to_the_end(rig, body) -> dict:
    """Start a scan, and give its answer once it has ended by itself."""
    scan_id = rig.post("/api/recon/scans", body).get_json()["scan"]["id"]
    wait_until(lambda: scan_id not in rig.service._live, seconds=15)
    return rig.scan(scan_id)


def test_a_ping_sweep_through_the_app_lists_what_answered_and_goes_on_until_it_is_stopped(bench):
    rig = bench({"SIM7": Marauder(lan=LAN, ping_seconds=0.5)})
    board = rig.conns["SIM7"].board

    started = rig.post("/api/recon/scans", net("ping"))
    assert started.status_code == 202, started.get_json()
    scan_id = started.get_json()["scan"]["id"]
    wait_until(lambda: len(rig.scan(scan_id)["scan"]["hosts"]) == 2)
    time.sleep(0.2)       # the board finished its five addresses long ago, and said nothing
    assert rig.scan(scan_id)["scan"]["state"] == "running" and board.scanning is True

    assert rig.post(f"/api/recon/scans/{scan_id}/cancel").status_code == 200
    wait_until(lambda: scan_id not in rig.service._live)
    answer = rig.scan(scan_id)

    assert hosts_of(answer) == [("192.168.1.17", "up", "marauder-ping-success", []),
                                ("192.168.1.22", "up", "marauder-ping-success", [])]
    scan = answer["scan"]
    assert (scan["state"], scan["label"], scan["command"]) == ("done", "Ping sweep", "pingscan")
    assert scan["targets"] == ["192.168.1.16/29"], "the subnet the board printed for itself"
    assert (scan["hosts_up"], scan["hosts_total"]) == (None, None)
    assert len(scan["warnings"]) == 1 and scan["warnings"][0].startswith(
        "The board does not say when a sweep is finished, so this app cannot tell")
    assert rig.conns["SIM7"].written == ["stopscan\n", "pingscan\n", "stopscan\n"]
    assert board.scanning is False
    output = rig.client.get(f"/api/recon/scans/{scan_id}/output").get_json()["text"]
    assert "#pingscan" in output and "IP address: 192.168.1.20" in output
    assert "Netmask: 255.255.255.248" in output and "Stopping WiFi tran/recv" in output
    assert rig.conns["SIM7"].listener_errors == []
    assert rig.pool.count == 0, "an address on a network is no radio target"
    assert answer["sightings"] == []


def test_an_arp_sweep_with_no_length_is_stopped_by_the_app_when_the_firmware_s_waits_are_over(
        bench, monkeypatch):
    monkeypatch.setattr(radio_net, "ARP_MARGIN_S", 0.3)
    one = Lan(ip="192.168.1.2", netmask="255.255.255.252", hosts=(LanHost("192.168.1.1"),))
    rig = bench({"SIM7": Marauder(lan=one)})

    answer = run_to_the_end(rig, net("arp"))

    assert hosts_of(answer) == [("192.168.1.1", "up", "marauder-arp-cache-hit", [])]
    scan = answer["scan"]
    assert (scan["state"], scan["label"], scan["targets"]) == (
        "done", "ARP sweep", ["192.168.1.0/30"])
    assert scan["warnings"] == [
        "The board does not say when a sweep is finished. This one was stopped after 1 s: twice "
        "as long as the firmware's own waits take for 1 address, and 0 s more."]
    assert rig.conns["SIM7"].written == ["stopscan\n", "arpscan\n", "stopscan\n"]
    assert rig.conns["SIM7"].board.scanning is False


def test_a_service_sweep_lists_each_address_that_is_there_and_the_port_where_it_is_open(bench):
    rig = bench({"SIM7": Marauder(lan=LAN)})

    scan_id = rig.post("/api/recon/scans", net("service", service="ssh")).get_json()["scan"]["id"]
    wait_until(lambda: len(rig.scan(scan_id)["scan"]["hosts"]) == 3)
    rig.post(f"/api/recon/scans/{scan_id}/cancel")
    wait_until(lambda: scan_id not in rig.service._live)
    answer = rig.scan(scan_id)

    assert hosts_of(answer) == [("192.168.1.17", "up", "marauder-arp-cache-hit", [22]),
                                ("192.168.1.19", "up", "marauder-arp-cache-hit", []),
                                ("192.168.1.22", "up", "marauder-arp-cache-hit", [])]
    port = answer["scan"]["hosts"][0]["ports"][0]
    assert (port["state"], port["reason"], port["service"]["name"], port["service"]["method"]) == (
        "open", "connect-success", "ssh", "table")
    assert answer["scan"]["command"] == "portscan -s ssh"
    assert rig.conns["SIM7"].written == ["stopscan\n", "portscan -s ssh\n", "stopscan\n"]


def test_every_port_of_an_address_the_board_found_runs_to_its_end(bench, monkeypatch):
    monkeypatch.setattr(radio_net, "LAST_PORTS_S", 0.3)
    rig = bench({"SIM7": Marauder(lan=LAN, ping_seconds=0.5, connect_seconds=0.0005)})
    sweep = rig.post("/api/recon/scans", net("ping")).get_json()["scan"]["id"]
    wait_until(lambda: len(rig.scan(sweep)["scan"]["hosts"]) == 2)
    rig.post(f"/api/recon/scans/{sweep}/cancel")
    wait_until(lambda: sweep not in rig.service._live)

    answer = run_to_the_end(rig, net("ports", address="192.168.1.22"))

    scan = answer["scan"]
    assert (scan["state"], scan["message"]) == ("done", "")
    # How long the board was given after port 65,000 goes by this computer's clock.
    (warning,) = scan["warnings"]
    assert warning.startswith(radio_net.PORTS_TAIL.split("{seconds}")[0])
    assert (scan["label"], scan["command"]) == ("All ports of 192.168.1.22", "portscan -a -t 1")
    assert hosts_of(answer) == [("192.168.1.22", "up", "connect-success", [2000])]
    assert answer["scan"]["hosts"][0]["ports"][0]["service"] is None
    assert rig.conns["SIM7"].written == ["stopscan\n", "pingscan\n", "stopscan\n",
                                         "stopscan\n", "list -i\n",
                                         "portscan -a -t 1\n", "stopscan\n"]
    output = rig.client.get(f"/api/recon/scans/{scan['id']}/output").get_json()["text"]
    assert "[1] 192.168.1.22" in output and "Checking IP: 192.168.1.22 Port: 65000" in output


def test_an_address_the_board_has_not_found_is_not_scanned(bench):
    rig = bench({"SIM7": Marauder(lan=LAN)})

    answer = run_to_the_end(rig, net("ports", address="192.168.1.17"))

    assert answer["scan"]["state"] == "failed"
    assert answer["scan"]["message"] == radio_net.NOT_LISTED.format(
        address="192.168.1.17") + f" {radio_net.STOP_WAS_SENT}"
    assert rig.conns["SIM7"].written == ["stopscan\n", "list -i\n"]
    assert rig.conns["SIM7"].board.scanning is False


def test_a_board_that_has_joined_no_network_is_said_so_and_gets_no_stop_after_the_command(
        bench, monkeypatch):
    monkeypatch.setattr(radio_net, "START_WITHIN_S", 0.3)
    rig = bench()

    answer = run_to_the_end(rig, net("ping"))

    assert (answer["scan"]["state"], answer["scan"]["message"]) == (
        "failed", f"{radio_net.NOT_JOINED} {radio_net.STOP_WAS_SENT}")
    assert rig.conns["SIM7"].written == ["stopscan\n", "pingscan\n"]


def test_a_sweep_on_a_board_at_its_dead_man_s_switch_prompt_sends_nothing(bench):
    gate = Gate("hunter2")
    rig = bench({"SIM7": gate}, firmware={"SIM7": "marauder"})
    rig.conns["SIM7"].power_on()
    wait_until(lambda: rig.dm.gate("SIM7") is not None)

    answer = run_to_the_end(rig, net("ping"))

    assert answer["scan"]["state"] == "failed" and "Dead Man" in answer["scan"]["message"]
    assert rig.conns["SIM7"].written == [] and gate.attempts_spent == 0


def test_closing_the_app_stops_a_sweep_and_tells_the_board(bench):
    rig = bench({"SIM7": Marauder(lan=LAN, ping_seconds=3600)})
    board = rig.conns["SIM7"].board
    scan_id = rig.post("/api/recon/scans", net("ping")).get_json()["scan"]["id"]
    wait_until(lambda: len(rig.service.get(scan_id)[0].hosts) == 1)

    rig.begin_close()
    wait_until(lambda: scan_id not in rig.service._live)

    assert rig.conns["SIM7"].written == ["stopscan\n", "pingscan\n", "stopscan\n"]
    assert board.scanning is False
    assert rig.service.store.load(scan_id).state == "done"


def test_a_board_listens_again_after_a_sweep_of_its_network_was_stopped(bench):
    rig = bench({"SIM7": Marauder(lan=LAN)})
    sweep = rig.post("/api/recon/scans", net("arp", seconds=5)).get_json()["scan"]["id"]
    wait_until(lambda: len(rig.scan(sweep)["scan"]["hosts"]) == 3)
    busy = rig.post("/api/recon/scans", WIFI)
    rig.post(f"/api/recon/scans/{sweep}/cancel")
    wait_until(lambda: sweep not in rig.service._live)

    survey = rig.post("/api/recon/scans", WIFI).get_json()["scan"]["id"]
    wait_until(lambda: len(rig.scan(survey)["sightings"]) == 5)
    rig.post(f"/api/recon/scans/{survey}/cancel")
    wait_until(lambda: survey not in rig.service._live)

    assert busy.status_code == 409 and busy.get_json()["error"] == "board"
    assert rig.scan(survey)["scan"]["state"] == "done" and rig.scan(sweep)["sightings"] == []
    written = rig.conns["SIM7"].written
    assert written[0] == "stopscan\n", "the board is made quiet before the sweep"
    assert written[1:] == ["arpscan\n", "stopscan\n", "scanall\n", "stopscan\n"]


def test_each_board_job_numbers_its_own_lines_in_the_activity_log(bench):
    trail = AuditTrail()
    rig = bench({"SIM7": Marauder(), "SIM8": Marauder(lan=LAN)}, audit=trail)
    rig.client.get("/api/recon/engines")
    rig.client.get("/api/recon/scans")
    assert not trail.entries

    survey = rig.post("/api/recon/scans", WIFI).get_json()["scan"]["id"]
    wait_until(lambda: rig.scan(survey)["sightings"])
    sweep = rig.post("/api/recon/scans", {**net("ping"), "board": "SIM8"}).get_json()["scan"]["id"]
    wait_until(lambda: rig.scan(sweep)["scan"]["hosts"])
    for scan_id in (survey, sweep):
        rig.post(f"/api/recon/scans/{scan_id}/cancel")
        wait_until(lambda: scan_id not in rig.service._live)

    expected = [{"scan": job, "line": line, "port": port, "disposition": "HOST_WRITE_COMPLETE"}
                for job, line, port in [(survey, 1, "SIM7"), (sweep, 1, "SIM8"), (sweep, 2, "SIM8"),
                                        (survey, 2, "SIM7"), (sweep, 3, "SIM8")]]
    shown = rig.client.get("/api/activity-log").get_json()["records"]
    assert [r["details"] for r in reversed(shown) if r["action"] == "recon_board_line"] == expected
    assert [e.details for e in trail.entries if e.action == "recon_board_line"] == expected


@pytest.mark.parametrize("status, disposition, expected", [
    (409, WriteDisposition.DEFINITELY_NOT_WRITTEN, "DEFINITELY_NOT_WRITTEN"),
    (502, WriteDisposition.DELIVERY_UNCERTAIN, "DELIVERY_UNCERTAIN"),
    (200, "host_write_complete", "UNKNOWN"),
    (500, WriteDisposition.HOST_WRITE_COMPLETE, "UNKNOWN"),
    (500, None, "UNKNOWN"),
    (None, None, "UNKNOWN"),
])
def test_an_unsuccessful_board_write_records_only_its_receipt(bench, status, disposition, expected):
    trail = AuditTrail()
    rig = bench(boards={}, audit=trail)

    def send(port, command, confirmed):
        assert not confirmed
        if status is None:
            raise OSError("test failure")
        return status, {"error": command, "disposition": disposition}

    with rig.app.app_context():
        job = AppBoards(None, send, lambda: None).for_job("job", count(1))
    with pytest.raises(OSError if status is None else radio.RadioRefused):
        job.send("SIM7", "private text")
    entry, = trail.entries
    assert entry.action == "recon_board_line"
    assert entry.details == {"scan": "job", "line": 1, "port": "SIM7", "disposition": expected}
