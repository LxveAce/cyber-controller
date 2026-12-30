"""Wi-Fi surveys through the signed-in app and its simulated serial boards."""

import time
from contextlib import contextmanager
from threading import Event
from unittest.mock import patch

import pytest

from src.core.ble_history_policy import decide_ble_history_policy
from src.core.cross_comm import EventBus, TargetPool
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.observe.store import Kind
from src.core.port_arbitration import PortArbiter
from src.core.recon.model import Scan
from src.core.recon.radio import MODES
from src.core.recon.scan_store import ScanStore
from src.core.recon.service import ReconService
from src.models.device import Device
from src.ui.web.app import create_app
from src.ui.web.ble_history_runtime import BleHistoryRuntime
from src.ui.web.workspace.handlers.wire_wifi_survey import survey_port
from tests.support.sim_devices import plug
from tests.support.sim_marauder import AccessPoint, Marauder, Station
from tests.workspace.test_dispatch import COMMANDS, INVOKE, OfflineField, bootstrap, sign_in

PAGE = "/work/scan/wifi"
AIR = (AccessPoint("02:00:00:aa:bb:01", "Bench AP", 6, -52),
       Station("02:00:00:cc:dd:01", ap="02:00:00:aa:bb:01"))


class ObservedSurveys(ReconService):
    def __init__(self, store, start_thread):
        super().__init__(store, start_thread=start_thread)
        self.heard = {}
        self.ended = {}

    def _launch(self, live, engine):
        self.heard[live.scan.id] = Event()
        self.ended[live.scan.id] = Event()
        return super()._launch(live, engine)

    def _take(self, live, event_type, data):
        kept = super()._take(live, event_type, data)
        if kept and event_type in {"client_found", "ble_observation"}:
            self.heard[live.scan.id].set()
        return kept

    def _finish(self, live, result, message):
        super()._finish(live, result, message)
        self.ended[live.scan.id].set()


class SurveyPage:
    def __init__(self, app, boards, page_path):
        self.app, self.boards = app, boards
        self.service = app.extensions["cc_recon"]
        self.client, self.headers = sign_in(app)
        self.boot = bootstrap(self.client, page_path)[1]

    def invoke(self, command, decision=None, **request):
        body = dict(id=command, request=request, documentId=self.boot["documentId"],
                    revision=self.boot["revision"],
                    registryRevision=self.client.get(COMMANDS).json["revision"])
        extra = {"X-Workspace-Decision": decision,
                 "X-Workspace-Confirm": "true"} if decision else {}
        return self.client.post(INVOKE, json=body, headers=self.headers | extra)

    def review(self, port):
        reply = self.invoke("wifi.start", port=port)
        assert reply.status_code == 428, reply.json
        return reply.json["decision"]

    def wait_for_row(self, run_id):
        assert self.service.heard[run_id].wait(60), f"No sighting for survey {run_id}"
        scan, _ = self.service.get(run_id)
        if scan.command == MODES["bluetooth"].command:
            self.wait_for_report(survey_port(scan))

    def wait_for_report(self, port):
        """The survey hears a row before the row is published, so its own event says nothing of
        what the live store holds."""
        hub = self.app.config["cc_hub"]
        until = time.monotonic() + 60
        while not any(row.port == port for row in hub.store.table(Kind.BLE_REPORT).rows):
            assert time.monotonic() < until, f"No live report from {port}"
            time.sleep(0.01)
        assert hub.feed.idle(10)

    def wait_for_end(self, run_id):
        assert self.service.ended[run_id].wait(60), f"Survey {run_id} did not finish"

    def start(self, port="COM7"):
        reply = self.invoke("wifi.start", self.review(port), port=port)
        assert reply.status_code == 200, reply.json
        result = reply.json["result"]
        assert result["kind"] == "wifiStart" and result["port"] == port
        self.wait_for_row(result["runId"])
        return result["runId"]

    def stop(self, run_id):
        reply = self.invoke("wifi.stop", runId=run_id)
        assert reply.status_code == 200, reply.json
        assert reply.json["result"] == {"kind": "wifiStop", "runId": run_id}
        self.wait_for_end(run_id)

    def refresh(self, run_id=""):
        reply = self.invoke("wifi.refresh", runId=run_id)
        assert reply.status_code == 200, reply.json
        assert reply.json["result"]["kind"] == "wifiSurvey"
        return reply.json["result"]


@contextmanager
def desktop(tmp_path, *, page_path=PAGE, history_mode=None):
    def recon(start_thread):
        return ObservedSurveys(ScanStore(tmp_path / "scans"), start_thread)

    with pytest.MonkeyPatch.context() as changes:
        changes.setenv("CC_WEB_USER", "admin")
        changes.setenv("CC_WEB_PASS", "offline-test-only")
        screen = page_path == "/work/scan/ble"
        boards = plug({port: Marauder(AIR, screen=screen) for port in ("COM7", "COM8")},
                      changes.setattr, speed=100)
        dm = DeviceManager(identify_on_connect=lambda: False, arbiter=PortArbiter())
        bus = EventBus()
        pool = TargetPool(bus)
        hub = CrossCommHub(dm, bus, pool)
        history = None
        try:
            if history_mode:
                policy = decide_ble_history_policy({"ble_history": {
                    "mode": history_mode, "plaintext_ack": history_mode == "persistent"}})
                history = BleHistoryRuntime(policy, persist_path=str(tmp_path / "ble-history"))
                history.start()
            for port in boards:
                dm.add_device(Device(port=port, firmware="marauder"))
                dm.open_connection(port, owner="web")
            with patch("src.security.win_acl._run_icacls", return_value=False):
                app, _ = create_app(dm, FlashEngine(), bus, pool, recon=recon, field=OfflineField,
                                    analyzer_ingestor=hub.ingestor, desktop_token="one-use",
                                    host_shell_loopback=True, ble_history=history,
                                    observed=hub.store)
            app.config.update(WORKSPACE_ENABLED=True, cc_hub=hub)
            try:
                yield SurveyPage(app, boards, page_path)
            finally:
                app.extensions["cc_begin_close"]()
                app.extensions["cc_finish_close"]()
        finally:
            hub.close()
            if history:
                history.close()
            for conn in boards.values():
                conn.close()


@pytest.fixture
def page(tmp_path):
    with desktop(tmp_path) as workspace:
        yield workspace


def test_survey_on_one_board_is_live_and_saved_after_stop(page):
    initial = page.refresh()
    assert sorted(initial["boards"]) == ["COM7", "COM8"]
    assert not initial["runs"] and not initial["rows"]
    run_id = page.start("COM8")
    live = page.refresh(run_id)
    assert live["runs"][0]["state"] == "running" and live["runId"] == run_id
    assert live["channels"] == [{"channel": 6, "count": 1}]
    ap, station = live["rows"]
    assert (ap["kind"], ap["address"], ap["name"], ap["channel"], ap["rssi"]) == (
        "ap", AIR[0].bssid, "Bench AP", 6, -52)
    assert (station["kind"], station["address"], station["ap"]) == (
        "station", AIR[1].mac, AIR[0].bssid)
    for row in (ap, station):
        assert row["first_seen"] and row["last_seen"] and row["port"] == "COM8"
        assert row["security"] is None
    assert station["rssi"] is None and station["channel"] is None
    assert ap["id"] != station["id"]
    busy = page.invoke("wifi.start", page.review("COM8"), port="COM8")
    assert busy.status_code == 409 and "already has" in busy.json["error"]
    page.stop(run_id)
    assert page.boards["COM7"].written == []
    assert page.boards["COM8"].written == ["scanall\n", "stopscan\n"]
    saved = page.refresh(run_id)
    assert saved["runs"][0]["state"] == "done" and saved["runs"][0]["saved"]
    assert saved["rows"] == live["rows"]
    assert page.invoke("wifi.stop", runId=run_id).status_code == 409


def test_quiet_surveys_survive_an_interruption_before_stop(page, monkeypatch):
    # The simulated boards report exactly two rows each, then fall silent.
    monkeypatch.setattr("src.core.recon.service.HOSTS_SAVE_INTERVAL_S", 0.5)
    store = page.service.store
    saved = Event()
    written = set()
    write = store.save_sightings

    def observe(run_id, rows, dropped):
        write(run_id, rows, dropped)
        if len(rows) == 2:
            written.add(run_id)
            if len(written) == len(page.boards):
                saved.set()

    monkeypatch.setattr(store, "save_sightings", observe)
    runs = {port: page.start(port) for port in page.boards}
    try:
        assert saved.wait(4)
        assert written == set(runs.values())
        # A fresh store sees only the files a crash would have left, without the
        # original service's live records or its final save.
        recovered = ScanStore(store.root)
        for port, run_id in runs.items():
            current = page.refresh(run_id)
            assert {row["port"] for row in current["rows"]} == {port}
            assert all(run["state"] == "running" for run in current["runs"])
            assert recovered.load(run_id).state == "interrupted"
            rows, dropped = recovered.load_sightings(run_id)
            assert [row.kind for row in rows] == ["ap", "station"]
            assert dropped == 0
    finally:
        for run_id in runs.values():
            page.stop(run_id)
    assert all(store.load(run_id).state == "done" for run_id in runs.values())


def test_simultaneous_wifi_surveys_keep_their_board_in_history(page):
    runs = {page.start(port): port for port in page.boards}
    live = page.refresh()
    for run_id, port in runs.items():
        page.stop(run_id)
        assert not page.boards[port].board.scanning
    assert {run["runId"]: run["port"] for run in live["runs"]} == runs
    for run_id, port in runs.items():
        saved = page.refresh(run_id)
        assert {run["runId"]: run["port"] for run in saved["runs"]} == runs
        assert {row["port"] for row in saved["rows"]} == {port}


def test_workspace_stop_all_ends_the_survey_on_its_board(page):
    run_id = page.start()
    reply = page.invoke("stop-all")
    assert reply.status_code == 200, reply.json
    page.wait_for_end(run_id)
    assert page.boards["COM7"].written == ["scanall\n", "stopscan\n"]
    assert not page.boards["COM7"].board.scanning
    assert page.refresh(run_id)["runs"][0]["state"] == "done"


def test_approval_is_bound_to_the_board_and_revision(page):
    decision = page.review("COM7")
    assert page.invoke("wifi.start", decision, port="COM8").status_code == 403
    assert page.invoke("wifi.start", decision, port="COM7").status_code == 403
    decision = page.review("COM8")
    page.boot["revision"] += 1
    stale = page.invoke("wifi.start", decision, port="COM8")
    assert stale.status_code == 409 and stale.json["stale"]
    assert not page.service.list()


def test_only_wifi_surveys_and_known_boards_are_accepted(page):
    assert page.invoke("wifi.start", port="COM7", mode="other").status_code == 409
    assert page.invoke("wifi.start", port="other").status_code == 403
    for command in ("wifi.stop", "wifi.refresh"):
        for run_id in ("../", "20260101-123000-0001"):
            assert page.invoke(command, runId=run_id).status_code in {400, 403, 404}
    assert not page.service.list()
    assert not any(conn.written for conn in page.boards.values())


def test_different_radio_jobs_cannot_be_opened_or_stopped(page):
    other = Scan(id="20260201-123000-abcd", engine="radio", command="other", state="done")
    page.service.store.create(other)
    assert page.refresh()["runs"] == []
    with patch.object(page.service, "cancel") as cancel:
        for command in ("wifi.stop", "wifi.refresh"):
            assert page.invoke(command, runId=other.id).status_code == 404
        cancel.assert_not_called()


def test_missing_csrf_prevents_dispatch(page):
    page.headers.clear()
    assert page.invoke("wifi.start", port="COM7").status_code == 403
    assert not page.service.list()


def test_saved_rows_mask_sensitive_names_and_keep_missing_data_explicit(page):
    run_id = page.start()
    page.stop(run_id)
    store = page.service.store
    rows, _ = store.load_sightings(run_id)
    rows[0].name = "password=withholdthis"
    store.save_sightings(run_id, rows, 3)
    report = page.refresh(run_id)
    assert report["dropped"] == 3 and "withholdthis" not in report["rows"][0]["name"]
    with patch.object(store, "load_sightings", side_effect=ValueError):
        missing = page.refresh(run_id)
    assert missing["warnings"] and missing["rows"] == []


@pytest.mark.parametrize("port", ["COM12", "/dev/ttyUSB0", "/dev/cu.usbserial-0001"])
def test_disconnected_survey_preserves_only_its_own_port(page, port):
    scan = Scan(id="20260201-123000-abcd", engine="radio", command=MODES["wifi"].command,
                scanner=f"ESP32 Marauder version on request on {port}", state="interrupted",
                message=f"The board on {port} was disconnected. password=withholdthis")
    page.service.store.create(scan)
    report = page.refresh(scan.id)
    assert report["runs"][0]["port"] == port
    assert port in report["message"] and "withholdthis" not in report["message"]
