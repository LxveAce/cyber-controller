"""A radio survey through the real app: the route, the service, the app's gated send, the device
manager, the hub and its Marauder parser, with a simulated board on a simulated port. No real
port is opened."""
from __future__ import annotations

import copy
import time

import pytest

pytest.importorskip("flask")

from src.config import settings as app_settings  # noqa: E402
from src.core.cross_comm import EventBus, TargetPool  # noqa: E402
from src.core.cross_comm_hub import CrossCommHub  # noqa: E402
from src.core.device_manager import DeviceManager  # noqa: E402
from src.core.flash_engine import FlashEngine  # noqa: E402
from src.core.recon import radio  # noqa: E402
from src.core.recon.scan_store import ScanStore  # noqa: E402
from src.core.recon.service import ReconService  # noqa: E402
from src.models.device import Device  # noqa: E402
from src.ui.web import app as webapp  # noqa: E402
from src.ui.web.recon_boards import AppBoards  # noqa: E402
from tests.support.sim_devices import plug  # noqa: E402
from tests.support.sim_gate import Gate  # noqa: E402
from tests.support.sim_marauder import Marauder  # noqa: E402

HDR = {"X-CSRF-Token": "tok"}
WIFI = {"engine": "radio", "board": "SIM7", "mode": "wifi"}
BLUETOOTH = {"engine": "radio", "board": "SIM7", "mode": "bluetooth"}
START_LINE = "Scanning for APs and Stations. Stop with stopscan"


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    state = copy.deepcopy(app_settings.DEFAULTS)
    state["_disclaimer_ack"] = True
    monkeypatch.setattr(app_settings, "load_settings", lambda: copy.deepcopy(state))


def wait_until(true, seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if true():
            return
        time.sleep(0.01)
    raise AssertionError("it did not happen in time")


class Bench:
    """The app with boards plugged into simulated ports. A board's clock runs fast, so a scan
    that hears a row every 0.4 seconds takes no time."""

    def __init__(self, tmp_path, monkeypatch, boards: dict, firmware: dict) -> None:
        self.conns = plug(boards, monkeypatch.setattr, speed=100)
        self.dm = DeviceManager(identify_on_connect=lambda: False)
        bus = EventBus()
        self.pool = TargetPool(bus)
        self.hub = CrossCommHub(self.dm, bus, self.pool)
        for port in boards:
            self.dm.add_device(Device(port=port, firmware=firmware.get(port, "")))
            self.dm.open_connection(port, owner="web")
        self.app, _socketio = webapp.create_app(
            self.dm, FlashEngine(), bus, self.pool, host_shell_loopback=True,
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
        """What the app does first when it is closed."""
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

    def bench_(boards=None, firmware=None):
        boards = boards if boards is not None else {"SIM7": Marauder()}
        firmware = firmware if firmware is not None else {port: "marauder" for port in boards}
        made.append(Bench(tmp_path, monkeypatch, boards, firmware))
        return made[-1]

    yield bench_
    for one in made:
        one.close()


def test_a_wifi_survey_with_a_board_from_start_to_stop(bench):
    rig = bench()
    board = rig.conns["SIM7"].board

    assert rig.client.get("/api/recon/engines").get_json()["radio"] == {
        "available": True, "boards": [{"port": "SIM7", "version": ""}]}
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


def test_a_survey_does_not_stop_a_scan_that_somebody_else_started(bench, monkeypatch):
    rig = bench()
    board = rig.conns["SIM7"].board
    monkeypatch.setattr(radio, "START_WITHIN_S", 0.3)
    typed = rig.post("/api/command", {"port": "SIM7", "command": "scanall"})
    assert typed.status_code == 200 and board.scanning is True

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
    boards = AppBoards(object(), lambda port, command: (200, {}), lambda: None)

    assert boards.list() == []
    with pytest.raises(radio.RadioRefused, match="not reading any board"):
        boards.watch("SIM7", lambda *parsed: None)


def test_a_board_whose_port_is_closed_is_not_offered(bench):
    rig = bench()

    rig.dm.close_connection("SIM7", owner="web")

    assert rig.client.get("/api/recon/engines").get_json()["radio"] == {
        "available": False, "boards": []}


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
