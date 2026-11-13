"""The scan service running a radio survey on a stand-in board: the scan it makes, the
sightings while it runs and on disk afterwards, and one job on a board at a time."""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone

import pytest

from src.core.recon import service as service_module
from src.core.recon.builtin_scan import BuiltinOptions
from src.core.recon.radio import BoardInfo, RadioRefused
from src.core.recon.radio_model import SurveyLog
from src.core.recon.scan_store import ScanStore
from src.core.recon.service import ReconBusy, ReconService
from src.core.recon.targets import parse_targets
from tests.recon_fakes import (
    BOARD,
    STOP_LINE,
    Engine,
    FakeBoards,
    ap_row,
    echo,
    station_row,
)

NOW = datetime(2026, 11, 12, 20, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def boards():
    return FakeBoards()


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


def seen(service, scan_id) -> list[tuple[str, str, int]]:
    found, _not_kept = service.sightings(scan_id)
    return [(one.kind, one.address, one.rows) for one in found]


def ended(service, scan_id):
    wait_until(lambda: scan_id not in service._live)
    return service.get(scan_id)[0]


# -- a survey ------------------------------------------------------------------------------------

def test_a_started_survey_is_a_running_scan_of_the_radio_engine(service, boards):
    started = service.start_radio_survey("SIM7", "wifi", None)

    assert (started.state, started.engine, started.label, started.command) == (
        "running", "radio", "Wi-Fi survey", "scanall")
    assert started.scanner == "ESP32 Marauder v1.20.0 on SIM7" and started.targets == []
    assert started.started_at == NOW.isoformat()
    wait_until(lambda: boards.sent == [("SIM7", "scanall")])
    assert [scan.id for scan in service.list()] == [started.id]


def test_what_the_board_prints_becomes_sightings_while_the_survey_runs(service, boards):
    started = service.start_radio_survey("SIM7", "wifi", None)
    wait_until(lambda: boards.watched() == 1 and boards.sent)

    boards.hear("SIM7", *ap_row())
    boards.hear("SIM7", *station_row())
    boards.hear("SIM7", *ap_row(rssi=-40))

    wait_until(lambda: len(seen(service, started.id)) == 2)
    assert seen(service, started.id) == [("ap", "02:00:00:aa:bb:01", 2),
                                         ("station", "02:00:00:cc:dd:01", 1)]
    first = service.sightings(started.id)[0][0]
    assert (first.rssi, first.rssi_best, first.first_seen) == (-40, -40, NOW.isoformat())
    scan, progress = service.get(started.id)
    assert scan.state == "running" and scan.hosts == [] and progress is None


def test_a_stopped_survey_is_done_and_its_sightings_are_on_disk(service, boards, tmp_path):
    started = service.start_radio_survey("SIM7", "wifi", None)
    wait_until(lambda: boards.watched() == 1 and boards.sent)
    boards.hear("SIM7", *ap_row())
    wait_until(lambda: seen(service, started.id))

    assert service.cancel(started.id) is True
    scan = ended(service, started.id)

    assert (scan.state, scan.message, scan.warnings) == ("done", "", [])
    assert scan.finished_at == NOW.isoformat() and scan.elapsed_s is not None
    assert boards.sent == [("SIM7", "scanall"), ("SIM7", "stopscan")]
    folder = tmp_path / "scans" / started.id
    saved = json.loads((folder / "sightings.json").read_text(encoding="utf-8"))
    assert [one["address"] for one in saved["sightings"]] == ["02:00:00:aa:bb:01"]
    assert json.loads((folder / "hosts.json").read_text(encoding="utf-8")) == []
    assert seen(service, started.id) == [("ap", "02:00:00:aa:bb:01", 1)]
    output = (folder / "output.txt").read_text(encoding="utf-8")
    assert output.splitlines()[:2] == ["#scanall",
                                       "Scanning for APs and Stations. Stop with stopscan"]
    assert ap_row()[2] in output and "Stopping WiFi tran/recv" in output


def test_a_bluetooth_survey_with_a_length_ends_by_itself(service, boards):
    started = service.start_radio_survey("SIM7", "bluetooth", 0.2)

    scan = ended(service, started.id)

    assert (scan.state, scan.label, scan.command) == ("done", "Bluetooth survey", "sniffbt")
    assert boards.sent == [("SIM7", "sniffbt"), ("SIM7", "stopscan")]
    assert scan.warnings == [], "a survey that heard nothing has no rows that came late"


def test_rows_that_all_came_at_the_stop_are_said_to_have_come_late(service, boards):
    # A build with no screen: its rows arrive in front of the echo of the stop.
    row = ("ble_observation", {"label": "Tracker", "rssi": -60}, "-60 Device: Tracker")
    boards.answers["stopscan"] = [row, echo("stopscan"), ("scan_stopped", {}, STOP_LINE)]
    started = service.start_radio_survey("SIM7", "bluetooth", 0.2)

    scan = ended(service, started.id)

    assert scan.warnings == [service_module.radio.LATE_ROWS]
    assert seen(service, started.id) == [("ble_report", "", 1)]


def test_a_disk_that_cannot_be_written_while_a_survey_runs_does_not_end_the_survey(
        service, boards, monkeypatch):
    monkeypatch.setattr(service_module, "HOSTS_SAVE_INTERVAL_S", 0)
    saves, save = [], service.store.save_sightings

    def full_at_first(scan_id, sightings, not_kept=0):
        saves.append(len(sightings))
        if len(saves) == 1:
            raise OSError("No space left on device")
        save(scan_id, sightings, not_kept)

    monkeypatch.setattr(service.store, "save_sightings", full_at_first)
    started = service.start_radio_survey("SIM7", "wifi", None)
    wait_until(lambda: boards.watched() == 1 and boards.sent)

    boards.hear("SIM7", *ap_row())
    boards.hear("SIM7", *station_row())
    wait_until(lambda: len(seen(service, started.id)) == 2)
    service.cancel(started.id)
    scan = ended(service, started.id)

    assert scan.state == "done" and saves[0] == 1
    assert len(service.store.load_sightings(started.id)[0]) == 2


def test_a_scan_that_still_runs_is_not_among_the_kept(service, boards):
    started = service.start_radio_survey("SIM7", "wifi", None)
    wait_until(lambda: boards.watched() == 1 and boards.sent)
    boards.hear("SIM7", *ap_row())
    wait_until(lambda: seen(service, started.id))

    assert service.kept() == ([], [])

    service.cancel(started.id)
    ended(service, started.id)
    kept, unreadable = service.kept()
    assert [(scan.id, [one.address for one in heard]) for scan, heard in kept] == [
        (started.id, ["02:00:00:aa:bb:01"])]
    assert unreadable == []


@pytest.mark.parametrize("damage", ["{", '{"format": 2, "not_kept": 0, "sightings": []}'],
                         ids=["cut off", "another format"])
def test_a_survey_whose_sightings_cannot_be_read_is_named_and_the_others_are_kept(
        service, tmp_path, damage):
    first = service.start_radio_survey("SIM7", "wifi", 0.1)
    ended(service, first.id)
    second = service.start_radio_survey("SIM7", "wifi", 0.1)
    ended(service, second.id)
    (tmp_path / "scans" / first.id / "sightings.json").write_text(damage, encoding="utf-8")

    kept, unreadable = service.kept()

    assert [scan.id for scan, _heard in kept] == [second.id] and unreadable == [first.id]


def test_a_survey_the_board_did_not_start_is_a_failed_scan_with_the_reason(
        service, boards, monkeypatch):
    boards.answers["scanall"] = [echo("scanall")]
    monkeypatch.setattr(service_module.radio, "START_WITHIN_S", 0.2)

    started = service.start_radio_survey("SIM7", "wifi", None)
    scan = ended(service, started.id)

    assert scan.state == "failed" and "did not start the scan" in scan.message
    assert seen(service, started.id) == [] and boards.sent == [("SIM7", "scanall")]


def test_a_board_that_is_pulled_out_leaves_an_interrupted_scan_with_what_it_saw(service, boards):
    started = service.start_radio_survey("SIM7", "wifi", None)
    wait_until(lambda: boards.watched() == 1 and boards.sent)
    boards.hear("SIM7", *ap_row())
    wait_until(lambda: seen(service, started.id))

    boards.is_connected = False
    scan = ended(service, started.id)

    assert scan.state == "interrupted" and "was disconnected" in scan.message
    assert seen(service, started.id) == [("ap", "02:00:00:aa:bb:01", 1)]


# -- which board ----------------------------------------------------------------------------------

def test_a_port_with_no_marauder_board_on_it_starts_nothing(service, boards):
    with pytest.raises(RadioRefused, match="No board that runs Marauder is connected on COM9"):
        service.start_radio_survey("COM9", "wifi", None)

    assert service.list() == [] and boards.sent == [] and boards.watched() == 0


def test_a_service_that_was_given_no_boards_has_none(tmp_path):
    bare = ReconService(ScanStore(tmp_path / "scans"))

    assert bare.engines("")["radio"] == {"available": False, "boards": [],
                                         "services": service_module.radio_net.SERVICES}
    with pytest.raises(RadioRefused):
        bare.start_radio_survey("SIM7", "wifi", None)


def test_the_engines_name_each_board_a_job_can_use(tmp_path):
    two = FakeBoards(BOARD, BoardInfo("SIM8"))
    service = ReconService(ScanStore(tmp_path / "scans"), boards=two)

    assert service.engines("")["radio"] == {"available": True, "boards": [
        {"port": "SIM7", "version": "v1.20.0"}, {"port": "SIM8", "version": ""}],
        "services": {"ssh": 22, "telnet": 23, "smtp": 25, "dns": 53, "http": 80, "https": 443,
                     "rdp": 3389}}


def test_a_board_has_one_job_at_a_time_and_another_board_has_its_own(tmp_path):
    two = FakeBoards(BOARD, BoardInfo("SIM8"))
    service = ReconService(ScanStore(tmp_path / "scans"), boards=two, max_running=3)
    first = service.start_radio_survey("SIM7", "wifi", None)
    try:
        with pytest.raises(RadioRefused, match="already has a Recon job"):
            service.start_radio_survey("SIM7", "bluetooth", None)
        other = service.start_radio_survey("SIM8", "bluetooth", None)

        assert [scan.id for scan in service.list()] == sorted([first.id, other.id], reverse=True)
        service.cancel(first.id)
        wait_until(lambda: first.id not in service._live)
        again = service.start_radio_survey("SIM7", "bluetooth", None)
        assert again.state == "running", "the board was not free again after its job ended"
    finally:
        service.cancel_all()
        wait_until(lambda: not service._live)


def test_a_survey_counts_toward_the_scans_that_may_run_at_once(tmp_path, boards):
    engine = Engine()
    service = ReconService(ScanStore(tmp_path / "scans"), boards=boards, max_running=1,
                           run_builtin=engine.builtin)
    try:
        service.start_builtin(parse_targets("127.0.0.1"), BuiltinOptions(), "")
        with pytest.raises(ReconBusy):
            service.start_radio_survey("SIM7", "wifi", None)
        assert boards.sent == [] and len(service.list()) == 1
    finally:
        engine.release.set()
        wait_until(lambda: not service._live)


# -- keeping what was seen ------------------------------------------------------------------------

def test_sightings_are_written_to_disk_while_a_long_survey_runs(tmp_path, boards):
    ticks = [0.0]
    service = ReconService(ScanStore(tmp_path / "scans"), boards=boards, now=lambda: NOW,
                           clock=lambda: ticks[0])
    started = service.start_radio_survey("SIM7", "wifi", None)
    saved = tmp_path / "scans" / started.id / "sightings.json"
    try:
        wait_until(lambda: boards.watched() == 1 and boards.sent)
        boards.hear("SIM7", *ap_row())
        wait_until(lambda: seen(service, started.id))
        assert not saved.exists(), "written before the time between two saves had passed"

        ticks[0] = service_module.HOSTS_SAVE_INTERVAL_S
        boards.hear("SIM7", *station_row())

        wait_until(saved.exists)
        assert len(json.loads(saved.read_text(encoding="utf-8"))["sightings"]) == 2
    finally:
        service.cancel_all()
        wait_until(lambda: not service._live)


def test_a_full_survey_says_so_on_its_scan(tmp_path, boards, monkeypatch):
    monkeypatch.setattr(service_module, "SurveyLog", lambda: SurveyLog(limit=1))
    service = ReconService(ScanStore(tmp_path / "scans"), boards=boards, now=lambda: NOW)
    started = service.start_radio_survey("SIM7", "wifi", None)
    wait_until(lambda: boards.watched() == 1 and boards.sent)

    for last in (1, 2, 3):
        boards.hear("SIM7", *ap_row(bssid=f"02:00:00:aa:bb:0{last}"))
    wait_until(lambda: service.sightings(started.id)[1] == 2)
    service.cancel(started.id)
    scan = ended(service, started.id)

    assert scan.warnings == ["The survey is full. It keeps 5,000 sightings, and 2 rows that "
                             "would have been new ones were not kept."]
    assert service.sightings(started.id) == (service.store.load_sightings(started.id))
    assert service.sightings(started.id)[1] == 2 and len(seen(service, started.id)) == 1


def test_a_scan_that_is_no_survey_has_no_sightings(tmp_path, boards):
    engine = Engine()
    service = ReconService(ScanStore(tmp_path / "scans"), boards=boards,
                           run_builtin=engine.builtin)
    started = service.start_builtin(parse_targets("127.0.0.1"), BuiltinOptions(), "")
    try:
        assert service.sightings(started.id) == ([], 0)
    finally:
        engine.release.set()
        wait_until(lambda: not service._live)
    assert service.sightings(started.id) == ([], 0)
    assert not (tmp_path / "scans" / started.id / "sightings.json").exists()


def test_a_deleted_survey_takes_its_sightings_with_it(service, boards, tmp_path):
    started = service.start_radio_survey("SIM7", "wifi", 0.1)
    ended(service, started.id)

    service.delete(started.id)

    assert not (tmp_path / "scans" / started.id).exists() and service.list() == []
