"""The scan service running a radio survey on a stand-in board: the scan it makes, the
sightings while it runs and on disk afterwards, and one job on a board at a time."""
from __future__ import annotations

import logging
import time
from dataclasses import replace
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
    StoreWrites,
    ap_row,
    echo,
    station_row,
    waits_not_made,
    windows_only,
)

NOW = datetime(2026, 11, 12, 20, 0, 0, tzinfo=timezone.utc)
#: The most a test waits for the survey's thread to get somewhere. It ends a test that would hang,
#: and no test is paced by it.
HAND_OVER_LIMIT = 60.0


@pytest.fixture
def boards():
    return FakeBoards()


@pytest.fixture
def service(tmp_path, boards):
    made = ReconService(ScanStore(tmp_path / "scans"), boards=boards, now=lambda: NOW)
    yield made
    made.cancel_all()
    wait_until(lambda: not made._live)


def wait_until(true, seconds: float = HAND_OVER_LIMIT) -> None:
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

    # Two sightings are there after the second row: the wait is for what the third one makes.
    both = [("ap", "02:00:00:aa:bb:01", 2), ("station", "02:00:00:cc:dd:01", 1)]
    wait_until(lambda: seen(service, started.id) == both)
    first = service.sightings(started.id)[0][0]
    assert (first.rssi, first.rssi_best, first.first_seen) == (-40, -40, NOW.isoformat())
    scan, progress = service.get(started.id)
    assert scan.state == "running" and scan.hosts == [] and progress is None


def test_a_stopped_survey_is_done_and_its_sightings_are_saved(service, boards):
    """The test opens no file the service writes, so that another program holding one for a
    moment cannot refuse its read. It takes what the store was handed, and took, from stand-ins
    between the service and its store, and the lines the service was handed for its output.
    What a file holds is held by the store's own tests and by the service's."""
    sightings = StoreWrites(service.store, "save_sightings", addresses_of)
    scans = StoreWrites(service.store, "save", lambda scan, output=None: scan)
    output, write_output = [], service._on_output
    service._on_output = lambda live, line: (output.append(line), write_output(live, line))
    started = service.start_radio_survey("SIM7", "wifi", None)
    wait_until(lambda: boards.watched() == 1 and boards.sent)
    boards.hear("SIM7", *ap_row())
    wait_until(lambda: seen(service, started.id))

    assert service.cancel(started.id) is True
    wait_until(lambda: started.id not in service._live)

    scan = scans.written[-1]
    assert (scan.state, scan.message, scan.warnings) == ("done", "", [])
    assert scan.finished_at == NOW.isoformat() and scan.elapsed_s is not None
    assert scan.hosts == []
    assert boards.sent == [("SIM7", "scanall"), ("SIM7", "stopscan")]
    assert sightings.written[-1] == (["02:00:00:aa:bb:01"], 0)
    assert output[:2] == ["#scanall", "Scanning for APs and Stations. Stop with stopscan"]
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
        service, boards, monkeypatch, waits):
    """All the tries of one save are refused, so that the save is given up and not made on a
    later try. The survey goes on, and the next save has what the first one missed."""
    monkeypatch.setattr(service_module, "HOSTS_SAVE_INTERVAL_S", 0)
    saves = sighting_saves(service.store, refuse=(1, 2, 3))
    started = service.start_radio_survey("SIM7", "wifi", None)
    wait_until(lambda: boards.watched() == 1 and boards.sent)

    boards.hear("SIM7", *ap_row())
    boards.hear("SIM7", *station_row())
    wait_until(lambda: len(seen(service, started.id)) == 2 or started.id not in service._live)
    service.cancel(started.id)
    scan = ended(service, started.id)

    assert scan.state == "done" and scan.message == ""
    assert saves.handed[:4] == [1, 1, 1, 2] and saves.written[:1] == [2]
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

def sighting_saves(store, **more):
    """Stands between the service and its store's write of the sightings: ``handed`` and
    ``written`` have how many sightings each try was handed, and the store took."""
    return StoreWrites(store, "save_sightings",
                       lambda scan_id, sightings, not_kept=0: len(sightings), **more)


@pytest.fixture
def waits(monkeypatch):
    return waits_not_made(monkeypatch)


def addresses_of(scan_id, sightings, not_kept=0):
    """What a try to save sightings was handed: their addresses and the rows not kept."""
    return [one.address for one in sightings], not_kept


def an_ap(number: int) -> tuple:
    return ap_row(bssid=f"02:00:00:aa:bb:{number:02x}")


def a_survey_with_a_saved_file(tmp_path, boards, ticks, **saves_do):
    """A running survey whose first periodic save is done, so that its file is there to be held.
    Returns the service, the stand-in between it and its store, and the scan's id."""
    service = ReconService(ScanStore(tmp_path / "scans"), boards=boards, now=lambda: NOW,
                           clock=lambda: ticks[0])
    saves = sighting_saves(service.store, **saves_do)
    started = service.start_radio_survey("SIM7", "wifi", None)
    wait_until(lambda: boards.watched() == 1 and boards.sent)
    boards.hear("SIM7", *an_ap(1))
    wait_until(lambda: len(seen(service, started.id)) == 1)
    ticks[0] += service_module.HOSTS_SAVE_INTERVAL_S
    boards.hear("SIM7", *an_ap(2))
    wait_until(lambda: saves.written == [2])
    return service, saves, started.id


def hear_one_more_after_the_interval(service, boards, ticks, scan_id, number):
    """The survey hears another access point once the time between two saves has passed. It
    returns when that row is in the survey, and the survey keeps a row in the same turn of its
    lock as it writes it, so that its save, and every try of it, is over."""
    ticks[0] += service_module.HOSTS_SAVE_INTERVAL_S
    boards.hear("SIM7", *an_ap(number))
    wait_until(lambda: len(seen(service, scan_id)) == number)


def test_sightings_are_written_to_disk_while_a_long_survey_runs(tmp_path, boards):
    """The test does not open the file: another program may hold it for a moment (a scanner
    looks at every new file), and then the test's own read is the one that is refused. It takes
    what the store was handed and that the store's write was taken, from the stand-in."""
    ticks = [100.0]
    service = ReconService(ScanStore(tmp_path / "scans"), boards=boards, now=lambda: NOW,
                           clock=lambda: ticks[0])
    saves = sighting_saves(service.store)
    started = service.start_radio_survey("SIM7", "wifi", None)
    try:
        wait_until(lambda: boards.watched() == 1 and boards.sent)
        boards.hear("SIM7", *ap_row())
        wait_until(lambda: seen(service, started.id))
        assert saves.handed == [], "written before the time between two saves had passed"

        ticks[0] = 100.0 + service_module.HOSTS_SAVE_INTERVAL_S
        boards.hear("SIM7", *station_row())

        wait_until(lambda: saves.written == [2])
    finally:
        service.cancel_all()
        wait_until(lambda: not service._live)


@windows_only
def test_a_save_the_system_refuses_for_a_moment_is_tried_again(tmp_path, boards, waits):
    ticks, holds = [0.0], []
    # The hold is let go of by the first try it refuses. A try is named by what is held when it
    # is made and not by its number, which a program of the system holding the file while the
    # survey is set up would move.
    service, saves, scan_id = a_survey_with_a_saved_file(
        tmp_path, boards, ticks, after_try=lambda tries: holds.pop().close() if holds else None)
    try:
        tried, waited = len(saves.handed), len(waits)
        holds.append((tmp_path / "scans" / scan_id / "sightings.json").open("rb"))

        hear_one_more_after_the_interval(service, boards, ticks, scan_id, 3)

        assert saves.handed[tried:] == [3, 3], (
            "the first try was refused and the second one was made")
        assert saves.written == [2, 3] and waits[waited:] == [0.05]
    finally:
        for held in holds:
            held.close()
        service.cancel_all()
        wait_until(lambda: not service._live)


@windows_only
def test_a_save_that_stays_refused_is_said_and_the_next_one_carries_what_it_missed(
        tmp_path, boards, waits, caplog):
    ticks = [0.0]
    service, saves, scan_id = a_survey_with_a_saved_file(tmp_path, boards, ticks)
    tried, waited = len(saves.handed), len(waits)
    held = (tmp_path / "scans" / scan_id / "sightings.json").open("rb")
    try:
        caplog.clear()
        with caplog.at_level("WARNING", logger=service_module.log.name):
            hear_one_more_after_the_interval(service, boards, ticks, scan_id, 3)

        assert saves.handed[tried:] == [3, 3, 3] and saves.written == [2]
        assert waits[waited:] == [0.05, 0.05], "a wait between two tries, and none after the last"
        assert [r.getMessage() for r in caplog.records] == [
            f"scan {scan_id}: sightings so far could not be saved"]
        assert caplog.records[0].levelno == logging.WARNING
        assert isinstance(caplog.records[0].exc_info[1], PermissionError)

        held.close()
        hear_one_more_after_the_interval(service, boards, ticks, scan_id, 4)

        assert saves.written == [2, 4], "the next save has the one it missed and the new one"
    finally:
        held.close()
        service.cancel_all()
        wait_until(lambda: not service._live)


def test_a_row_heard_after_a_save_waits_for_the_next_interval(tmp_path, boards, waits):
    ticks = [0.0]
    service, saves, scan_id = a_survey_with_a_saved_file(tmp_path, boards, ticks)
    try:
        boards.hear("SIM7", *an_ap(3))          # the clock has not moved since the save
        wait_until(lambda: len(seen(service, scan_id)) == 3)

        assert saves.handed == [2], "no second write inside the interval"

        hear_one_more_after_the_interval(service, boards, ticks, scan_id, 4)

        assert saves.written == [2, 4]
    finally:
        service.cancel_all()
        wait_until(lambda: not service._live)


def test_a_save_that_stays_refused_is_tried_again_once_in_an_interval(
        tmp_path, boards, waits, caplog):
    ticks = [0.0]
    service, saves, scan_id = a_survey_with_a_saved_file(tmp_path, boards, ticks, refuse=(2, 3, 4))
    try:
        with caplog.at_level("INFO", logger=service_module.log.name):
            hear_one_more_after_the_interval(service, boards, ticks, scan_id, 3)
        assert saves.handed == [2, 3, 3, 3] and saves.written == [2]
        assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
            (logging.WARNING, f"scan {scan_id}: sightings so far could not be saved")]

        boards.hear("SIM7", *an_ap(4))          # the clock has not moved since
        wait_until(lambda: len(seen(service, scan_id)) == 4)

        assert saves.handed == [2, 3, 3, 3], "no try at all inside the interval"
        assert waits == [0.05, 0.05]

        hear_one_more_after_the_interval(service, boards, ticks, scan_id, 5)

        assert saves.handed == [2, 3, 3, 3, 5] and saves.written == [2, 5], (
            "one try in the next interval, with every row heard since in it")
    finally:
        service.cancel_all()
        wait_until(lambda: not service._live)


def test_the_interval_of_saves_is_counted_from_the_start_of_an_attempt(tmp_path, boards, waits):
    ticks = [0.0]

    def a_second_goes_by(tries):
        if tries > 1:
            ticks[0] += 1

    service, saves, scan_id = a_survey_with_a_saved_file(
        tmp_path, boards, ticks, refuse=(2, 3, 4), after_try=a_second_goes_by)
    try:
        ticks[0] += service_module.HOSTS_SAVE_INTERVAL_S
        began = ticks[0]
        boards.hear("SIM7", *an_ap(3))
        wait_until(lambda: len(seen(service, scan_id)) == 3)
        assert saves.handed == [2, 3, 3, 3] and ticks[0] == began + 3, "the tries take time"

        ticks[0] = began + service_module.HOSTS_SAVE_INTERVAL_S
        boards.hear("SIM7", *an_ap(4))
        wait_until(lambda: len(seen(service, scan_id)) == 4)

        assert saves.handed == [2, 3, 3, 3, 4] and saves.written == [2, 4], (
            "an interval after the attempt began, whatever the attempt took")
    finally:
        service.cancel_all()
        wait_until(lambda: not service._live)


def test_a_store_that_breaks_for_no_reason_of_the_system_ends_the_survey(
        tmp_path, boards, waits, caplog):
    """A refusal of the system is tried again and said. A store that has a fault of its own is
    neither: the error ends the survey as it does for any other one, with what it was."""
    ticks = [0.0]
    service = ReconService(ScanStore(tmp_path / "scans"), boards=boards, now=lambda: NOW,
                           clock=lambda: ticks[0])
    saves = sighting_saves(service.store, refuse=(1,), error=ValueError("the store has a fault"))
    started = service.start_radio_survey("SIM7", "wifi", None)
    try:
        wait_until(lambda: boards.watched() == 1 and boards.sent)
        ticks[0] = service_module.HOSTS_SAVE_INTERVAL_S
        with caplog.at_level("WARNING", logger=service_module.log.name):
            boards.hear("SIM7", *ap_row())
            wait_until(lambda: len(saves.handed) > 1 or started.id not in service._live)
            scan = service.get(started.id)[0]

        assert (scan.state, scan.message) == ("failed", "the store has a fault")
        assert saves.handed == [1, 1], "the sightings were not tried again in the same attempt"
        assert waits == [] and not [r for r in caplog.records
                                    if "could not be saved" in r.getMessage()]
    finally:
        service.cancel_all()
        wait_until(lambda: not service._live)


def test_a_save_that_fails_for_another_reason_of_the_system_is_tried_again(
        tmp_path, boards, waits):
    ticks = [0.0]
    service, saves, scan_id = a_survey_with_a_saved_file(tmp_path, boards, ticks, refuse=(2, 3))
    try:
        hear_one_more_after_the_interval(service, boards, ticks, scan_id, 3)

        assert saves.handed == [2, 3, 3, 3] and saves.written == [2, 3]
        assert waits == [0.05, 0.05]
    finally:
        service.cancel_all()
        wait_until(lambda: not service._live)


def test_a_full_survey_says_so_on_its_scan(tmp_path, boards, monkeypatch):
    monkeypatch.setattr(service_module, "SurveyLog", lambda: SurveyLog(limit=1))
    service = ReconService(ScanStore(tmp_path / "scans"), boards=boards, now=lambda: NOW)
    sightings = StoreWrites(service.store, "save_sightings", addresses_of)
    scans = StoreWrites(service.store, "save", lambda scan, output=None: scan)
    started = service.start_radio_survey("SIM7", "wifi", None)
    wait_until(lambda: boards.watched() == 1 and boards.sent)

    for last in (1, 2, 3):
        boards.hear("SIM7", *ap_row(bssid=f"02:00:00:aa:bb:0{last}"))
    wait_until(lambda: service.sightings(started.id)[1] == 2)
    service.cancel(started.id)
    wait_until(lambda: started.id not in service._live)

    assert scans.written[-1].warnings == [
        "The survey is full. It keeps 5,000 sightings, and 2 rows that would have been new ones "
        "were not kept."]
    assert sightings.written[-1] == (["02:00:00:aa:bb:01"], 2)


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


def a_survey_that_ended_with_every_write_refused_after_the_first(tmp_path, boards):
    """Two rows are heard and saved. Then the disk refuses every write, three more rows are
    heard, and the survey is stopped. Returns the service, the scan's id once it has ended, and
    the stand-ins on its store's writes of the sightings and of the scan. Setting their
    ``refuse`` to () has the disk take writes again."""
    ticks = [0.0]
    service, sightings, scan_id = a_survey_with_a_saved_file(
        tmp_path, boards, ticks, refuse=range(2, 10_000))
    scans = StoreWrites(service.store, "save", lambda scan, output=None: scan.state,
                        refuse=range(1, 10_000))
    for number in (3, 4, 5):
        boards.hear("SIM7", *an_ap(number))
    wait_until(lambda: len(seen(service, scan_id)) == 5)
    assert service.cancel(scan_id) is True
    wait_until(lambda: scan_id not in service._live)
    return service, scan_id, sightings, scans


def test_a_survey_whose_last_save_is_refused_keeps_everything_it_heard(tmp_path, boards, waits):
    service, scan_id, _sightings, _scans = (
        a_survey_that_ended_with_every_write_refused_after_the_first(tmp_path, boards))

    scan, progress = service.get(scan_id)
    assert (scan.state, scan.message, progress) == ("done", "", None)
    assert scan.finished_at == NOW.isoformat()
    assert [address for _kind, address, _rows in seen(service, scan_id)] == [
        f"02:00:00:aa:bb:{number:02x}" for number in (1, 2, 3, 4, 5)], (
        "not only the two rows of the last save that was made")
    assert [(listed.id, listed.state) for listed in service.list()] == [(scan_id, "done")]


def test_a_survey_that_was_kept_is_saved_when_another_scan_is_saved(tmp_path, boards, waits):
    service, scan_id, sightings, scans = (
        a_survey_that_ended_with_every_write_refused_after_the_first(tmp_path, boards))
    before = service.get(scan_id)[0]
    sightings.refuse = scans.refuse = ()

    other = service.start_radio_survey("SIM7", "wifi", None)
    wait_until(lambda: boards.watched() == 1)
    assert service.cancel(other.id) is True
    wait_until(lambda: other.id not in service._live)

    assert scan_id not in service._unsaved
    again = ReconService(ScanStore(tmp_path / "scans"), boards=boards)
    assert again.get(scan_id)[0] == replace(before, saved=True, problem="")
    assert [one.address for one in again.sightings(scan_id)[0]] == [
        f"02:00:00:aa:bb:{number:02x}" for number in (1, 2, 3, 4, 5)]
    assert service.get(scan_id)[0].saved is True


def test_a_full_survey_that_is_kept_says_how_many_rows_it_could_not_keep(
        tmp_path, boards, monkeypatch, waits):
    monkeypatch.setattr(service_module, "SurveyLog", lambda: SurveyLog(limit=1))
    service = ReconService(ScanStore(tmp_path / "scans"), boards=boards, now=lambda: NOW)
    sightings = StoreWrites(service.store, "save_sightings", addresses_of,
                            refuse=range(1, 10_000))
    scans = StoreWrites(service.store, "save", lambda scan, output=None: scan.state,
                        refuse=range(1, 10_000))
    started = service.start_radio_survey("SIM7", "wifi", None)
    wait_until(lambda: boards.watched() == 1 and boards.sent)
    for last in (1, 2, 3):
        boards.hear("SIM7", *ap_row(bssid=f"02:00:00:aa:bb:0{last}"))
    wait_until(lambda: service.sightings(started.id)[1] == 2)
    service.cancel(started.id)
    wait_until(lambda: started.id not in service._live)

    scan = service.get(started.id)[0]
    assert scan.saved is False and scan.warnings == [
        "The survey is full. It keeps 5,000 sightings, and 2 rows that would have been new ones "
        "were not kept."]
    assert [(one.address, one.rows) for one in service.sightings(started.id)[0]] == [
        ("02:00:00:aa:bb:01", 1)] and service.sightings(started.id)[1] == 2
    found, unreadable = service.kept()
    assert unreadable == [] and [[one.address for one in rows] for _scan, rows in found] == [
        ["02:00:00:aa:bb:01"]], "the inventory has what the survey heard"
    assert [listed.hosts for listed in service.list()] == [[]]

    sightings.refuse = scans.refuse = ()
    assert service.save_again(started.id).saved is True
    assert sightings.written[-1] == (["02:00:00:aa:bb:01"], 2), "the file says what was not kept"
    again = ReconService(ScanStore(tmp_path / "scans"), boards=boards)
    assert again.sightings(started.id)[1] == 2


def test_a_kept_survey_is_written_with_its_record_last_and_a_try_that_half_worked_keeps_it(
        tmp_path, boards, waits):
    service, scan_id, sightings, scans = (
        a_survey_that_ended_with_every_write_refused_after_the_first(tmp_path, boards))
    saved_rows = len(sightings.handed), len(scans.handed)

    scans.refuse = range(1, 10_000)
    sightings.refuse = range(1, 10_000)
    scan = service.save_again(scan_id)

    assert (len(sightings.handed), len(scans.handed)) == (saved_rows[0] + 1, saved_rows[1]), (
        "the record is not written when the rows were not")
    assert scan.saved is False and ReconService(ScanStore(tmp_path / "scans")).get(
        scan_id)[0].state == "interrupted", "on disk it still says it did not end"

    sightings.refuse = ()
    scan = service.save_again(scan_id)

    assert scan.saved is False and scan_id in service._unsaved, "the rows took, the record did not"
    assert sightings.written[-1] == 5
    assert ReconService(ScanStore(tmp_path / "scans")).get(scan_id)[0].state == "interrupted"

    scans.refuse = ()
    scan = service.save_again(scan_id)

    assert scan.saved is True and scan_id not in service._unsaved
    again = ReconService(ScanStore(tmp_path / "scans"), boards=boards)
    assert again.get(scan_id)[0].state == "done" and len(again.sightings(scan_id)[0]) == 5


def test_what_a_caller_changes_in_the_sightings_of_a_kept_survey_is_not_kept(
        tmp_path, boards, waits):
    service, scan_id, _sightings, _scans = (
        a_survey_that_ended_with_every_write_refused_after_the_first(tmp_path, boards))

    rows, _not_kept = service.sightings(scan_id)
    rows[0].rows = 99
    rows.clear()
    found, _unreadable = service.kept()
    found[0][1][0].address = "changed"
    found[0][1].clear()

    assert [(one.address, one.rows) for one in service.sightings(scan_id)[0]] == [
        (f"02:00:00:aa:bb:{number:02x}", 1) for number in (1, 2, 3, 4, 5)]


def test_a_survey_whose_rows_are_refused_at_its_end_is_not_written_as_ended(
        tmp_path, boards, waits):
    ticks = [0.0]
    service, _sightings, scan_id = a_survey_with_a_saved_file(
        tmp_path, boards, ticks, refuse=range(2, 10_000))
    boards.hear("SIM7", *an_ap(3))
    wait_until(lambda: len(seen(service, scan_id)) == 3)
    assert service.cancel(scan_id) is True
    wait_until(lambda: scan_id not in service._live)

    scan = service.get(scan_id)[0]

    assert (scan.state, scan.saved) == ("done", False)
    assert ReconService(ScanStore(tmp_path / "scans"), boards=boards).get(
        scan_id)[0].state == "interrupted", "the record on disk does not say it ended"
