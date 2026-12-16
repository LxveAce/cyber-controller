"""The scan service with engines the test steers. No Nmap is started and no socket is opened."""
from __future__ import annotations

import json
import logging
import shutil
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from src.core.recon import service as service_module
from src.core.recon.builtin_scan import BuiltinOptions
from src.core.recon.model import Scan
from src.core.recon.nmap_command import parse_command
from src.core.recon.nmap_xml import Progress
from src.core.recon.scan_store import ScanStore
from src.core.recon.service import ReconBusy, ReconService
from src.core.recon.targets import parse_targets
from tests.recon_fakes import (
    NMAP,
    ONE_HOST_XML,
    Clock,
    Engine,
    StoreWrites,
    host,
    waits_not_made,
    windows_only,
)


@pytest.fixture
def engine():
    made = Engine()
    yield made
    made.release.set()


def make(tmp_path, engine, **kwargs) -> ReconService:
    return ReconService(ScanStore(tmp_path / "scans"), run_nmap=engine.nmap,
                        run_builtin=engine.builtin, **kwargs)


def wait_for(service, scan_id, state, seconds=5.0) -> Scan:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        scan, _progress = service.get(scan_id)
        if scan.state == state and scan_id not in service._live:
            return scan
        time.sleep(0.01)
    raise AssertionError(f"scan {scan_id} is {scan.state}, not {state}")


def start_builtin(service, text="127.0.0.1", label=""):
    return service.start_builtin(parse_targets(text), BuiltinOptions(), label)


def test_a_started_scan_is_running_and_reports_what_it_has_so_far(tmp_path, engine):
    engine.hosts, engine.lines, engine.progress = [host("10.0.0.5", 22)], ["line one\n"], 40
    service = make(tmp_path, engine)

    started = start_builtin(service)
    assert started.state == "running" and started.engine == "builtin"
    assert engine.entered.wait(5)

    scan, progress = service.get(started.id)
    assert scan.state == "running"
    assert [h.key for h in scan.hosts] == ["10.0.0.5"]
    assert progress == {"task": "", "percent": 40.0, "remaining_s": None}
    assert [listed.id for listed in service.list()] == [started.id]
    assert service.list()[0].state == "running"


def test_a_finished_scan_is_done_with_hosts_and_output_on_disk(tmp_path, engine):
    engine.hosts, engine.lines = [host("10.0.0.5", 22, 80)], ["found one host\n", "all done"]
    service = make(tmp_path, engine)
    started = start_builtin(service)
    engine.release.set()

    done = wait_for(service, started.id, "done")

    folder = tmp_path / "scans" / started.id
    assert json.loads((folder / "scan.json").read_text("utf-8"))["state"] == "done"
    assert len(json.loads((folder / "hosts.json").read_text("utf-8"))) == 1
    assert (folder / "output.txt").read_bytes() == b"found one host\nall done\n"
    assert done.hosts_up == 1 and done.scanner == "Engine 1.0" and done.elapsed_s == 1.5
    assert done.started_at and done.finished_at and done.finished_at >= done.started_at
    assert (done.saved, done.problem) == (True, "")
    assert json.loads((folder / "scan.json").read_text("utf-8"))["saved"] is True
    again, progress = ReconService(ScanStore(tmp_path / "scans")).get(started.id)
    assert again.state == "done" and progress is None
    assert [p.port for p in again.hosts[0].ports] == [22, 80]


@pytest.mark.parametrize("error, sentence", [
    (ValueError("Could not resolve target 'nowhere.example'."),
     "Could not resolve target 'nowhere.example'."),
    (FileNotFoundError(2, "The system cannot find the file specified", r"C:\secret\nmap.exe"),
     "The scan could not run: The system cannot find the file specified."),
    (RuntimeError("something private went wrong"), "The scan stopped on an internal error."),
])
def test_an_engine_that_raises_leaves_the_scan_failed_with_one_sentence(
        tmp_path, engine, error, sentence):
    engine.error, engine.hosts = error, [host("10.0.0.5")]
    service = make(tmp_path, engine)
    started = start_builtin(service)
    engine.release.set()

    failed = wait_for(service, started.id, "failed")

    assert failed.message == sentence
    assert "secret" not in failed.message and "private" not in failed.message
    assert [h.key for h in failed.hosts] == ["10.0.0.5"], "what was found before the error is kept"


def test_an_engine_that_returns_without_a_final_state_does_not_leave_the_scan_running(
        tmp_path, engine):
    engine.state = "running"
    service = make(tmp_path, engine)
    started = start_builtin(service)
    engine.release.set()
    failed = wait_for(service, started.id, "failed")
    assert failed.message == "The scan ended without a result."


def test_a_third_scan_at_once_is_refused(tmp_path, engine):
    service = make(tmp_path, engine)
    first, second = start_builtin(service), start_builtin(service)
    with pytest.raises(ReconBusy):
        start_builtin(service)
    assert len(service.list()) == 2

    engine.release.set()
    wait_for(service, first.id, "done")
    wait_for(service, second.id, "done")
    engine.release.clear()
    assert start_builtin(service).state == "running"


def test_cancel_stops_the_scan_and_keeps_its_hosts(tmp_path, engine):
    engine.hosts = [host("10.0.0.5", 22)]
    service = make(tmp_path, engine)
    started = start_builtin(service)
    assert engine.entered.wait(5)

    assert service.cancel(started.id) is True
    cancelled = wait_for(service, started.id, "cancelled")

    assert [h.key for h in cancelled.hosts] == ["10.0.0.5"]
    assert service.cancel(started.id) is False, "a scan that is not running cannot be cancelled"
    assert service.cancel("20260101-000000-abcd") is False


def test_cancel_all_stops_every_running_scan(tmp_path, engine):
    service = make(tmp_path, engine)
    first, second = start_builtin(service), start_builtin(service)
    service.cancel_all()
    wait_for(service, first.id, "cancelled")
    wait_for(service, second.id, "cancelled")


def test_stop_all_asks_the_network_scans_to_stop_and_leaves_a_board_job_to_its_board(
        tmp_path, engine):
    service = make(tmp_path, engine)
    network, board = start_builtin(service), start_builtin(service)
    # Stands in for a radio job: its board gets STOP ALL itself.
    service._live[board.id].scan.engine = "radio"

    assert service.cancel_network() == [network.id]
    wait_for(service, network.id, "cancelled")
    assert service._live[board.id].cancel.is_set() is False
    assert service.cancel_network() == []
    engine.release.set()


def test_a_scan_left_running_by_a_crash_reads_back_as_interrupted(tmp_path, engine):
    service = make(tmp_path, engine)
    started = start_builtin(service)
    assert engine.entered.wait(5)

    after_restart = ReconService(ScanStore(tmp_path / "scans"))

    assert [(s.id, s.state) for s in after_restart.list()] == [(started.id, "interrupted")]
    assert after_restart.get(started.id)[0].state == "interrupted"
    assert service.get(started.id)[0].state == "running", "and it is still running where it runs"


def test_output_is_read_once_in_whole_lines_and_done_only_at_the_end(tmp_path, engine):
    engine.lines = ["first\n", "second with caf\u00e9\r\n", "third without a newline"]
    service = make(tmp_path, engine)
    started = start_builtin(service)
    assert engine.entered.wait(5)

    text, following, done = service.read_output(started.id, 0)
    assert text == "first\nsecond with caf\u00e9\nthird without a newline\n" and done is False
    assert service.read_output(started.id, following) == ("", following, False)

    engine.release.set()
    wait_for(service, started.id, "done")
    assert service.read_output(started.id, following) == ("", following, True)
    assert service.read_output(started.id, 0)[0] == text


def test_progress_has_one_shape_for_both_engines(tmp_path, engine):
    engine.progress = Progress("Service scan", 37.5, 12.0)
    service = make(tmp_path, engine)
    started = service.start_nmap(parse_command("-sV"), ["10.0.0.5"], "", NMAP)
    assert engine.entered.wait(5)
    assert service.get(started.id)[1] == {
        "task": "Service scan", "percent": 37.5, "remaining_s": 12.0}


def test_an_nmap_scan_records_what_the_user_asked_for(tmp_path, engine):
    service = make(tmp_path, engine)
    started = service.start_nmap(
        parse_command('-sV --script "http-title"'), ["10.0.0.5", "10.0.0.6"], "", NMAP)
    engine.release.set()
    done = wait_for(service, started.id, "done")

    assert done.command == "nmap -sV --script http-title 10.0.0.5 10.0.0.6"
    assert done.targets == ["10.0.0.5", "10.0.0.6"]
    assert done.label == "Nmap scan" and done.engine == "nmap"
    assert "Program Files" not in done.command and "-oX" not in done.command
    call = engine.calls[0]
    assert call["command"].args == ("-sV", "--script", "http-title", "10.0.0.5", "10.0.0.6")
    assert call["nmap"] is NMAP and call["scan_dir"] == tmp_path / "scans" / started.id


def test_what_was_asked_for_stays_when_the_engine_s_record_names_other_targets(tmp_path, engine):
    # An engine's record can name its targets in its own way. The scan keeps what was typed.
    engine.result = Scan(state="done", targets=["10.0.0.0/24"], scanner="Engine 1.0")
    service = make(tmp_path, engine)
    started = service.start_nmap(parse_command("-sn"), ["10.0.0.5"], "", NMAP)
    engine.release.set()

    assert wait_for(service, started.id, "done").targets == ["10.0.0.5"]


def test_a_built_in_scan_is_labelled_and_described(tmp_path, engine):
    service = make(tmp_path, engine)
    plain, named = start_builtin(service), start_builtin(service, "10.0.0.0/30", "Lab bench")
    engine.release.set()
    plain, named = wait_for(service, plain.id, "done"), wait_for(service, named.id, "done")

    assert plain.label == "Built-in scan" and named.label == "Lab bench"
    assert plain.command == "what the engine says it ran"
    assert named.targets == ["10.0.0.0/30"]
    # Both scans are over, so both calls are noted, and either thread may have called first.
    assert sorted(call["scan_id"] for call in engine.calls) == sorted([plain.id, named.id])


def test_a_running_scan_cannot_be_deleted_and_a_finished_one_can(tmp_path, engine):
    service = make(tmp_path, engine)
    started = start_builtin(service)
    with pytest.raises(ReconBusy):
        service.delete(started.id)
    assert service.exists(started.id)

    engine.release.set()
    wait_for(service, started.id, "done")
    service.delete(started.id)

    assert not service.exists(started.id) and service.list() == []
    assert not (tmp_path / "scans" / started.id).exists()


def test_a_scan_whose_thread_cannot_start_leaves_nothing_behind(tmp_path, engine):
    def refuse(run, label):
        raise RuntimeError("the app is closing")

    service = make(tmp_path, engine, start_thread=refuse)
    with pytest.raises(RuntimeError, match="closing"):
        start_builtin(service)

    assert service.list() == [] and list((tmp_path / "scans").iterdir()) == []
    assert service._live == {}


def test_the_thread_is_started_through_the_callable_it_was_given(tmp_path, engine):
    labels = []

    def start(run, label):
        labels.append(label)
        threading.Thread(target=run, daemon=True).start()

    service = make(tmp_path, engine, start_thread=start)
    started = start_builtin(service)
    assert labels == [f"scan {started.id}"]


def test_hosts_reach_the_disk_during_the_run_at_most_every_five_seconds(tmp_path, monkeypatch):
    clock = [100.0]
    gate, seen = threading.Event(), threading.Event()

    def engine(targets, options, *, scan_id, on_host, should_cancel, **_):
        on_host(host("10.0.0.1"))
        clock[0] += service_module.HOSTS_SAVE_INTERVAL_S - 0.1
        on_host(host("10.0.0.2"))               # too soon after the start: not written
        clock[0] += 0.2
        on_host(host("10.0.0.3"))               # five seconds since the start: written
        seen.set()
        gate.wait(5)
        return Scan(state="done", hosts=[host("10.0.0.1"), host("10.0.0.2"), host("10.0.0.3")])

    service = ReconService(ScanStore(tmp_path / "scans"), run_builtin=engine,
                           clock=lambda: clock[0])
    started = start_builtin(service)
    assert seen.wait(5)

    folder = tmp_path / "scans" / started.id
    assert len(json.loads((folder / "hosts.json").read_text("utf-8"))) == 3
    assert json.loads((folder / "scan.json").read_text("utf-8"))["state"] == "running"
    gate.set()
    wait_for(service, started.id, "done")


@pytest.fixture
def waits(monkeypatch):
    return waits_not_made(monkeypatch)


def a_scan_that_runs_on_a_clock_the_test_owns(tmp_path, engine, ticks=None, **writes_do):
    """A running scan whose engine has been called and has found nothing yet. Returns the
    service, the stand-in between it and its store's write of the hosts, the scan's id and the
    clock, which is one interval past the scan's start. *ticks* is the clock, when a test
    needs a hand on it from a stand-in."""
    ticks = ticks or [100.0]
    service = make(tmp_path, engine, clock=lambda: ticks[0])
    writes = StoreWrites(service.store, "save", lambda scan, output=None: len(scan.hosts),
                         **writes_do)
    started = start_builtin(service)
    assert engine.entered.wait(5)
    ticks[0] += service_module.HOSTS_SAVE_INTERVAL_S
    return service, writes, started.id, ticks


def an_engine_finds(service, scan_id, address):
    service._on_host(service._live[scan_id], host(address))


@windows_only
def test_hosts_that_the_system_refuses_for_a_moment_are_written_on_a_later_try(
        tmp_path, engine, waits):
    holds = []
    service, writes, scan_id, _ticks = a_scan_that_runs_on_a_clock_the_test_owns(
        tmp_path, engine, after_try=lambda tries: holds.pop().close() if holds else None)
    holds.append((tmp_path / "scans" / scan_id / "hosts.json").open("rb"))
    try:
        an_engine_finds(service, scan_id, "10.0.0.1")

        assert writes.handed[:2] == [1, 1], "the first try was refused and the second one was made"
        assert writes.written == [1] and waits[:1] == [0.05]
    finally:
        for held in holds:
            held.close()
        engine.release.set()
        wait_for(service, scan_id, "done")


def test_a_host_found_after_a_write_waits_for_the_next_interval(tmp_path, engine, waits):
    service, writes, scan_id, ticks = a_scan_that_runs_on_a_clock_the_test_owns(tmp_path, engine)

    an_engine_finds(service, scan_id, "10.0.0.1")
    an_engine_finds(service, scan_id, "10.0.0.2")       # the clock has not moved since

    assert writes.handed == [1], "one write, and none for the host that came in the same interval"
    ticks[0] += service_module.HOSTS_SAVE_INTERVAL_S
    an_engine_finds(service, scan_id, "10.0.0.3")

    assert writes.written == [1, 3]


def test_hosts_that_stay_refused_are_said_and_tried_again_once_in_an_interval(
        tmp_path, engine, waits, caplog):
    service, writes, scan_id, ticks = a_scan_that_runs_on_a_clock_the_test_owns(
        tmp_path, engine, refuse=(1, 2, 3))
    with caplog.at_level("WARNING", logger=service_module.log.name):
        an_engine_finds(service, scan_id, "10.0.0.1")

        assert writes.handed == [1, 1, 1] and writes.written == []
        assert waits == [0.05, 0.05], "a wait between two tries, and none after the last"
        assert [r.getMessage() for r in caplog.records] == [
            f"scan {scan_id}: hosts so far could not be saved"]
        assert caplog.records[0].levelno == logging.WARNING
        assert isinstance(caplog.records[0].exc_info[1], OSError)

        an_engine_finds(service, scan_id, "10.0.0.2")       # the clock has not moved since

        assert writes.handed == [1, 1, 1], "no try at all inside the interval"
        assert len(caplog.records) == 1 and waits == [0.05, 0.05]

    ticks[0] += service_module.HOSTS_SAVE_INTERVAL_S
    an_engine_finds(service, scan_id, "10.0.0.3")

    assert writes.handed == [1, 1, 1, 3] and writes.written == [3], (
        "one try in the next interval, with the hosts found since in it")
    engine.release.set()
    wait_for(service, scan_id, "done")


def test_the_first_save_of_a_scan_comes_one_interval_after_its_start(tmp_path, engine, waits):
    ticks = [100.0]
    service = make(tmp_path, engine, clock=lambda: ticks[0])
    writes = StoreWrites(service.store, "save", lambda scan, output=None: len(scan.hosts))
    started = start_builtin(service)
    assert engine.entered.wait(5)

    an_engine_finds(service, started.id, "10.0.0.1")        # at the moment of the start
    ticks[0] = 100.0 + service_module.HOSTS_SAVE_INTERVAL_S - 1
    an_engine_finds(service, started.id, "10.0.0.2")

    assert writes.handed == [], "written before the time between two saves had passed"

    ticks[0] = 100.0 + service_module.HOSTS_SAVE_INTERVAL_S
    an_engine_finds(service, started.id, "10.0.0.3")

    assert writes.written == [3]


def test_the_interval_of_saves_is_counted_from_the_start_of_an_attempt(tmp_path, engine, waits):
    ticks = [100.0]

    def a_second_goes_by(_tries):
        ticks[0] += 1

    service, writes, scan_id, _ticks = a_scan_that_runs_on_a_clock_the_test_owns(
        tmp_path, engine, ticks=ticks, refuse=(1, 2, 3), after_try=a_second_goes_by)
    began = ticks[0]
    an_engine_finds(service, scan_id, "10.0.0.1")
    assert writes.handed == [1, 1, 1] and ticks[0] == began + 3, "the tries take time"

    ticks[0] = began + service_module.HOSTS_SAVE_INTERVAL_S
    an_engine_finds(service, scan_id, "10.0.0.2")

    assert writes.handed == [1, 1, 1, 2] and writes.written == [2], (
        "an interval after the attempt began, whatever the attempt took")
    engine.release.set()
    wait_for(service, scan_id, "done")


def test_a_store_that_breaks_for_no_reason_of_the_system_ends_the_scan(
        tmp_path, monkeypatch, waits, caplog):
    """Retry filesystem refusals. A fault in the store itself must reach the engine and end the
    scan.
    """
    clock = [100.0]

    def engine(targets, options, *, scan_id, on_host, **_):
        clock[0] += service_module.HOSTS_SAVE_INTERVAL_S
        on_host(host("10.0.0.1"))
        raise AssertionError("the engine went on after the store broke")

    service = ReconService(ScanStore(tmp_path / "scans"), run_builtin=engine,
                           clock=lambda: clock[0])
    writes = StoreWrites(service.store, "save", lambda scan, output=None: scan.state,
                         refuse=(1,), error=ValueError("the store has a fault"))

    with caplog.at_level("WARNING", logger=service_module.log.name):
        started = start_builtin(service)
        scan = wait_for(service, started.id, "failed")

    assert scan.message == "the store has a fault"
    assert writes.handed[0] == "running" and "running" not in writes.handed[1:], (
        "the store was not given the hosts again")
    assert waits == [] and not [r for r in caplog.records if "could not be saved" in r.getMessage()]


def test_engines_reports_nmap_and_the_built_in_engine(tmp_path, engine):
    asked = []

    def find(configured):
        asked.append(configured)
        return NMAP if configured else None

    service = make(tmp_path, engine, find_nmap=find)

    assert service.engines("") == {"nmap": {"available": False, "path": "", "version": ""},
                                   "builtin": {"available": True},
                                   "netscan": {"available": True},
                                   "radio": {"available": False, "boards": [],
                                             "services": service_module.radio_net.SERVICES},
                                   "unsaved_scans": 0}
    assert service.engines(NMAP.path)["nmap"] == {
        "available": True, "path": NMAP.path, "version": "7.95"}
    assert asked == [None, NMAP.path]


def test_scan_times_are_utc(tmp_path, engine):
    fixed = datetime(2026, 11, 12, 14, 0, 0, tzinfo=timezone.utc)
    service = make(tmp_path, engine, now=lambda: fixed)
    started = start_builtin(service)
    assert started.id.startswith("20261112-140000-")
    assert started.started_at == "2026-11-12T14:00:00+00:00"


def test_an_imported_file_is_kept_as_a_scan(tmp_path, engine):
    service = make(tmp_path, engine)
    imported = service.import_xml(ONE_HOST_XML, "lab.xml")
    xml = ONE_HOST_XML
    assert imported.engine == "import" and imported.label == "lab.xml"
    assert service.get(imported.id)[0].hosts[0].key == "10.0.0.5"
    assert service.store.raw_xml_path(imported.id).read_bytes() == xml


def test_a_result_that_cannot_be_saved_at_once_is_saved_on_a_later_try(
        tmp_path, engine, monkeypatch):
    """Another program holding the file for a moment must not cost the scan its result."""
    monkeypatch.setattr(service_module, "FINAL_SAVE_PAUSE_S", 0)
    service = make(tmp_path, engine)
    started = start_builtin(service)
    assert engine.entered.wait(5)
    save, refusals = service.store.save, []

    def held_twice(scan, output=None):
        if len(refusals) < 2:
            refusals.append(scan.state)
            raise PermissionError(13, "The file is in use")
        return save(scan, output)

    monkeypatch.setattr(service.store, "save", held_twice)
    engine.release.set()

    done = wait_for(service, started.id, "done")
    assert refusals == ["done", "done"] and done.state == "done"


@pytest.mark.parametrize("state, error", [("done", None), ("failed", ValueError("a bad name"))])
def test_a_result_that_can_never_be_saved_is_kept_by_the_service_as_it_ended(
        tmp_path, engine, waits, state, error):
    engine.hosts, engine.error = [host("10.0.0.5", 22)], error
    service = make(tmp_path, engine)
    started = start_builtin(service)
    assert engine.entered.wait(5)
    writes = StoreWrites(service.store, "save", lambda scan, output=None: scan.state,
                         refuse=range(1, 1000))
    engine.release.set()

    kept = wait_for(service, started.id, state)

    assert writes.handed == [state] * service_module.FINAL_SAVE_TRIES and writes.written == []
    assert service._live == {}, "the scan is not left counted as running"
    assert [h.key for h in kept.hosts] == ["10.0.0.5"]
    assert kept.message == ("a bad name" if error else "") and kept.finished_at is not None
    assert [(scan.id, scan.state) for scan in service.list()] == [(started.id, state)]
    assert service.sightings(started.id) == ([], 0)
    assert (service.store.root / started.id / "scan.json").is_file()


def test_a_cancelled_scan_whose_result_cannot_be_saved_is_kept_as_cancelled(
        tmp_path, engine, waits):
    engine.hosts = [host("10.0.0.5")]
    service = make(tmp_path, engine)
    started = start_builtin(service)
    assert engine.entered.wait(5)
    StoreWrites(service.store, "save", lambda scan, output=None: scan, refuse=range(1, 1000))

    assert service.cancel(started.id) is True

    kept = wait_for(service, started.id, "cancelled")
    assert [h.key for h in kept.hosts] == ["10.0.0.5"]


def a_scan_that_ended_and_could_not_be_saved(tmp_path, engine, error=None, **kwargs):
    """A built-in scan that found one host and ended done, with every write of the store
    refused from then on, with *error* when one is given. Returns the service, the scan's id
    and the stand-in on the store."""
    engine.hosts = [host("10.0.0.5", 22)]
    service = make(tmp_path, engine, **kwargs)
    started = start_builtin(service)
    assert engine.entered.wait(5)
    writes = StoreWrites(service.store, "save", lambda scan, output=None: scan.state,
                         refuse=range(1, 1000), error=error)
    engine.release.set()
    wait_for(service, started.id, "done")
    return service, started.id, writes


def test_a_scan_that_could_not_be_saved_has_its_hosts_among_those_that_ended(
        tmp_path, engine, waits):
    service, scan_id, _writes = a_scan_that_ended_and_could_not_be_saved(tmp_path, engine)
    other = service.import_xml(ONE_HOST_XML, "lab.xml")

    found, unreadable = service.kept()

    assert unreadable == []
    assert {scan.id: (scan.state, [h.key for h in scan.hosts]) for scan, _seen in found} == {
        scan_id: ("done", ["10.0.0.5"]), other.id: ("done", ["10.0.0.5"])}


@pytest.mark.parametrize("error, reason", [
    (PermissionError(13, "Access is denied", "C:/scans/x/scan.json"), "Access is denied"),
    (OSError("it broke"), "a system error")])
def test_a_scan_that_could_not_be_saved_says_so_in_the_words_of_the_system(
        tmp_path, engine, waits, error, reason):
    service, scan_id, _writes = a_scan_that_ended_and_could_not_be_saved(
        tmp_path, engine, error=error)
    problem = (f"This scan's results could not be saved. The system said: {reason}. "
               "They are kept until the app closes.")

    for scan in (service.get(scan_id)[0], service.list()[0]):
        assert (scan.saved, scan.problem) == (False, problem)


def test_deleting_a_scan_that_could_not_be_saved_deletes_it_from_memory_too(
        tmp_path, engine, waits):
    service, scan_id, _writes = a_scan_that_ended_and_could_not_be_saved(tmp_path, engine)

    service.delete(scan_id)

    assert service.list() == [] and scan_id not in service._unsaved
    with pytest.raises(OSError):
        service.get(scan_id)


def a_second_scan_that_runs(service, engine):
    engine.release.clear()
    engine.entered.clear()
    engine.hosts = []
    started = start_builtin(service)
    assert engine.entered.wait(5)
    return started.id


def test_a_scan_that_could_not_be_saved_is_tried_once_when_a_running_scan_is_saved(
        tmp_path, engine, waits):
    ticks = [100.0]
    service, scan_id, writes = a_scan_that_ended_and_could_not_be_saved(
        tmp_path, engine, clock=lambda: ticks[0])
    before = service.get(scan_id)[0]
    running = a_second_scan_that_runs(service, engine)
    ticks[0] += service_module.HOSTS_SAVE_INTERVAL_S

    an_engine_finds(service, running, "10.0.0.9")

    final_tries = service_module.FINAL_SAVE_TRIES
    assert writes.handed == ["done"] * final_tries + ["running"] * 3, (
        "the disk refused, so the save of the running scan was no reason to try the kept one")
    writes.refuse = ()
    ticks[0] += service_module.HOSTS_SAVE_INTERVAL_S

    an_engine_finds(service, running, "10.0.0.10")

    assert writes.written == ["running", "done"], "the running scan, and then the kept one once"
    assert scan_id not in service._unsaved
    again = ReconService(ScanStore(tmp_path / "scans")).get(scan_id)[0]
    assert again == replace(before, saved=True, problem="")
    engine.release.set()
    wait_for(service, running, "done")


def test_a_scan_that_could_not_be_saved_is_tried_once_when_another_scan_ends_saved(
        tmp_path, engine, waits):
    service, scan_id, writes = a_scan_that_ended_and_could_not_be_saved(tmp_path, engine)
    before = service.get(scan_id)[0]
    writes.refuse = ()

    other = start_builtin(service)
    wait_for(service, other.id, "done")

    assert writes.handed[service_module.FINAL_SAVE_TRIES:] == ["done", "done"], (
        "the other scan's result, and the kept one once")
    assert scan_id not in service._unsaved
    fresh = ReconService(ScanStore(tmp_path / "scans"))
    assert fresh.get(scan_id)[0] == replace(before, saved=True, problem="")


def test_a_kept_scan_is_not_tried_while_the_disk_refuses_the_saves_of_other_scans(
        tmp_path, engine, waits):
    service, scan_id, writes = a_scan_that_ended_and_could_not_be_saved(tmp_path, engine)
    tries = len(writes.handed)

    other = start_builtin(service)
    wait_for(service, other.id, "done")

    assert len(writes.handed) == tries + service_module.FINAL_SAVE_TRIES
    assert service.get(scan_id)[0].saved is False


def test_a_person_can_ask_for_a_kept_scan_to_be_saved_again_and_it_is_tried_once(
        tmp_path, engine, waits):
    service, scan_id, _writes = a_scan_that_ended_and_could_not_be_saved(tmp_path, engine)
    waited = len(waits)
    refusing = StoreWrites(service.store, "save", lambda scan, output=None: scan.state,
                           refuse=range(1, 1000), error=PermissionError(13, "Access is denied"))

    scan = service.save_again(scan_id)

    assert refusing.handed == ["done"] and len(waits) == waited, "one try, and no wait"
    assert scan == service.get(scan_id)[0]
    assert (scan.state, scan.saved, [h.key for h in scan.hosts]) == ("done", False, ["10.0.0.5"])
    assert scan.problem == ("This scan's results could not be saved. The system said: "
                            "Access is denied. They are kept until the app closes.")


def test_a_kept_scan_that_is_saved_again_by_a_person_reads_from_disk_after(
        tmp_path, engine, waits):
    service, scan_id, writes = a_scan_that_ended_and_could_not_be_saved(tmp_path, engine)
    before = service.get(scan_id)[0]
    writes.refuse = ()

    scan = service.save_again(scan_id)

    assert scan == replace(before, saved=True, problem="")
    assert scan_id not in service._unsaved
    assert service.get(scan_id)[0] == scan
    assert ReconService(ScanStore(tmp_path / "scans")).get(scan_id)[0] == scan


def test_only_a_scan_that_is_kept_in_memory_can_be_saved_again(tmp_path, engine, waits):
    service, kept_id, writes = a_scan_that_ended_and_could_not_be_saved(tmp_path, engine)
    writes.refuse = ()
    saved = start_builtin(service)
    wait_for(service, saved.id, "done")
    tries = len(writes.handed)

    assert kept_id not in service._unsaved, "saved when the other scan was"
    for scan_id in (saved.id, kept_id, "20260101-000000-abcd", "..", "a" * 300):
        assert service.save_again(scan_id) is None
    assert len(writes.handed) == tries, "nothing was written"


def test_the_status_counts_the_scans_that_could_not_be_saved_and_none_is_dropped(
        tmp_path, engine, waits):
    service, first, writes = a_scan_that_ended_and_could_not_be_saved(tmp_path, engine)
    assert service.engines("")["unsaved_scans"] == 1

    later = []
    for _ in range(3):
        later.append(start_builtin(service).id)
        wait_for(service, later[-1], "done")

    held = {scan.id: scan.saved for scan in service.list()}
    assert held == {scan_id: False for scan_id in (first, *later)}, (
        "more than the scans that may run at once, and none was put out to make room")
    assert service.engines("")["unsaved_scans"] == 4
    writes.refuse = ()
    service.save_again(first)
    assert service.engines("")["unsaved_scans"] == 3

    service.close()

    assert service.engines("")["unsaved_scans"] == 0, "closing tried each of the others"
    assert {scan.id: scan.saved for scan in service.list()} == {
        scan_id: True for scan_id in (first, *later)}


def test_closing_saves_a_kept_scan_once_when_the_disk_takes_it(tmp_path, engine, waits):
    service, scan_id, writes = a_scan_that_ended_and_could_not_be_saved(tmp_path, engine)
    before, tries = service.get(scan_id)[0], len(writes.handed)
    writes.refuse = ()

    service.close()

    assert writes.handed[tries:] == ["done"] and scan_id not in service._unsaved
    fresh = ReconService(ScanStore(tmp_path / "scans"))
    assert fresh.get(scan_id)[0] == replace(before, saved=True, problem="")


def test_closing_with_a_disk_that_still_refuses_says_so_once_and_ends(
        tmp_path, engine, waits, caplog):
    service, scan_id, writes = a_scan_that_ended_and_could_not_be_saved(tmp_path, engine)
    tries, waited = len(writes.handed), len(waits)
    caplog.clear()

    with caplog.at_level("WARNING", logger=service_module.log.name):
        service.close()

    assert writes.handed[tries:] == ["done"] and len(waits) == waited, "one try, and no wait"
    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (logging.WARNING, f"scan {scan_id}: the result could not be saved when the app closed")]
    assert service.get(scan_id)[0].saved is False


def test_closing_with_nothing_kept_writes_nothing(tmp_path, engine):
    service = make(tmp_path, engine)
    writes = StoreWrites(service.store, "save", lambda scan, output=None: scan.state)

    service.close()

    assert writes.handed == []


def test_what_a_caller_changes_in_the_answer_for_a_kept_scan_is_not_kept(
        tmp_path, engine, waits):
    service, scan_id, _writes = a_scan_that_ended_and_could_not_be_saved(tmp_path, engine)

    service.get(scan_id)[0].hosts.clear()
    found, _unreadable = service.kept()
    found[0][0].hosts.clear()

    assert [h.key for h in service.get(scan_id)[0].hosts] == ["10.0.0.5"]
    assert service.list()[0].hosts == [] and len(service.kept()[0][0][0].hosts) == 1


def test_a_new_scan_is_refused_while_eight_could_not_be_saved_and_none_is_dropped(
        tmp_path, engine, waits):
    assert service_module.MAX_UNSAVED_SCANS == 8
    service, first, writes = a_scan_that_ended_and_could_not_be_saved(tmp_path, engine)
    kept = [first]
    for _ in range(6):
        kept.append(start_builtin(service).id)
        wait_for(service, kept[-1], "done")
    still_running = a_second_scan_that_runs(service, engine)
    assert len(service._unsaved) == 7, "seven kept scans stop no scan from starting"
    ending = a_second_scan_that_runs(service, engine)
    assert service.cancel(ending)
    wait_for(service, ending, "cancelled")
    kept.append(ending)
    folders = sorted(path.name for path in service.store.root.iterdir())
    assert len(service._unsaved) == 8

    with pytest.raises(ReconBusy) as refused:
        start_builtin(service)

    assert str(refused.value) == (
        "Eight scans could not be saved and are kept in memory. Save them again, or delete "
        "them, before starting another.")
    assert sorted(path.name for path in service.store.root.iterdir()) == folders
    engine.release.set()
    wait_for(service, still_running, "done")
    kept.append(still_running)
    assert {scan.id: scan.saved for scan in service.list()} == {
        scan_id: False for scan_id in kept}, "the scan that ran ends as it would, none is dropped"
    writes.refuse = ()
    service.close()
    wait_for(service, start_builtin(service).id, "done")


def a_kept_scan_that_the_store_cannot_use(tmp_path, engine, monkeypatch, error, **kwargs):
    """A scan that ended and could not be saved, and then a disk that takes writes: but the
    store raises *error* for that one scan, as it does for a folder that has become a link."""
    service, scan_id, writes = a_scan_that_ended_and_could_not_be_saved(
        tmp_path, engine, **kwargs)
    writes.refuse = ()
    tried = []

    def save(scan, output=None):
        if scan.id == scan_id:
            tried.append(scan.id)
            raise error
        writes(scan, output)

    monkeypatch.setattr(service.store, "save", save)
    return service, scan_id, tried, writes


def test_the_trouble_of_one_kept_scan_does_not_end_the_scan_that_is_saving(
        tmp_path, engine, waits, monkeypatch):
    service, kept_id, tried, _writes = a_kept_scan_that_the_store_cannot_use(
        tmp_path, engine, monkeypatch, ValueError("The scan folder must be a direct child."),
        clock=Clock(step=service_module.HOSTS_SAVE_INTERVAL_S + 1))
    before = service.get(kept_id)[0]
    engine.release.clear()
    engine.entered.clear()
    engine.hosts = [host("10.0.0.9")]

    running = start_builtin(service)
    assert engine.entered.wait(5), "the scan was ended by the trouble of the kept one"
    engine.release.set()
    done = wait_for(service, running.id, "done")

    assert (done.message, [h.key for h in done.hosts]) == ("", ["10.0.0.9"])
    assert tried, "the kept scan was tried"
    kept = service.get(kept_id)[0]
    assert kept == replace(before, problem=(
        "This scan's results could not be saved. The app could not use the scan's files. "
        "They are kept until the app closes."))
    assert service.engines("")["unsaved_scans"] == 1


def test_the_trouble_of_one_kept_scan_does_not_stop_the_end_of_another_scan(
        tmp_path, engine, waits, monkeypatch):
    service, kept_id, tried, _writes = a_kept_scan_that_the_store_cannot_use(
        tmp_path, engine, monkeypatch, ValueError("The scan folder must be a direct child."))
    thread_errors = []
    monkeypatch.setattr(threading, "excepthook", thread_errors.append)

    other = start_builtin(service)
    wait_for(service, other.id, "done")

    assert thread_errors == [], "the end of the scan was cut short"
    assert tried and service.get(kept_id)[0].saved is False
    assert ReconService(ScanStore(tmp_path / "scans")).get(other.id)[0].saved is True


@pytest.mark.parametrize("error, words", [
    (ValueError("The scan folder must be a direct child of C:/scans."),
     "The app could not use the scan's files."),
    (RuntimeError("a bug of ours in C:/scans"), "The app stopped on an internal error."),
    (PermissionError(13, "Access is denied", "C:/scans/x"), "The system said: Access is denied.")])
def test_a_kept_scan_that_a_try_of_it_cannot_save_stays_kept_and_says_why_without_a_path(
        tmp_path, engine, waits, monkeypatch, error, words):
    service, scan_id, _tried, _writes = a_kept_scan_that_the_store_cannot_use(
        tmp_path, engine, monkeypatch, error)

    scan = service.save_again(scan_id)

    assert scan == service.get(scan_id)[0]
    assert (scan.state, scan.saved, [h.key for h in scan.hosts]) == ("done", False, ["10.0.0.5"])
    assert scan.problem == f"This scan's results could not be saved. {words} They are kept " \
        "until the app closes."
    assert "C:/" not in scan.problem


def test_an_error_of_ours_in_the_try_of_a_kept_scan_is_logged_with_its_traceback(
        tmp_path, engine, waits, monkeypatch, caplog):
    service, scan_id, _tried, _writes = a_kept_scan_that_the_store_cannot_use(
        tmp_path, engine, monkeypatch, RuntimeError("a bug of ours"))
    caplog.clear()

    with caplog.at_level("ERROR", logger=service_module.log.name):
        service.save_again(scan_id)

    assert [(r.levelno, r.getMessage(), r.exc_info[0]) for r in caplog.records] == [
        (logging.ERROR, f"scan {scan_id}: the try to save it again stopped on an error",
         RuntimeError)]


def test_closing_goes_on_when_the_try_of_one_kept_scan_raises(
        tmp_path, engine, waits, monkeypatch, caplog):
    service, first, _tried, writes = a_kept_scan_that_the_store_cannot_use(
        tmp_path, engine, monkeypatch, ValueError("The scan folder must be a direct child."))
    writes.refuse = range(1, 1000)
    second = start_builtin(service).id
    wait_for(service, second, "done")
    writes.refuse = ()
    caplog.clear()

    with caplog.at_level("WARNING", logger=service_module.log.name):
        service.close()

    assert [r.getMessage() for r in caplog.records] == [
        f"scan {first}: the result could not be saved when the app closed"]
    assert {scan.id: scan.saved for scan in service.list()} == {first: False, second: True}


def test_a_kept_scan_whose_folder_is_gone_can_be_deleted(tmp_path, engine, waits):
    service, scan_id, _writes = a_scan_that_ended_and_could_not_be_saved(tmp_path, engine)
    shutil.rmtree(tmp_path / "scans" / scan_id)
    assert service.exists(scan_id), "it is held, so it can be asked for and deleted"
    assert service.get(scan_id)[0].saved is False

    service.delete(scan_id)

    assert scan_id not in service._unsaved and service.engines("")["unsaved_scans"] == 0
    assert not service.exists(scan_id)


def test_a_delete_that_the_store_refuses_leaves_a_kept_scan_kept(
        tmp_path, engine, waits, monkeypatch):
    service, scan_id, _writes = a_scan_that_ended_and_could_not_be_saved(tmp_path, engine)

    def refused(_scan_id):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(service.store, "delete", refused)

    with pytest.raises(PermissionError):
        service.delete(scan_id)

    assert scan_id in service._unsaved
    assert (service.get(scan_id)[0].saved, [h.key for h in service.get(scan_id)[0].hosts]) == (
        False, ["10.0.0.5"])


def test_a_scan_that_is_not_held_and_has_no_folder_is_not_deleted_quietly(tmp_path, engine):
    service = make(tmp_path, engine)

    with pytest.raises(FileNotFoundError):
        service.delete("20260101-000000-abcd")


@pytest.mark.parametrize("refused", [2, service_module.FINAL_SAVE_TRIES - 1])
def test_a_result_saved_on_a_later_try_is_not_kept_and_says_it_was_saved(
        tmp_path, engine, waits, refused):
    engine.hosts = [host("10.0.0.5", 22)]
    service = make(tmp_path, engine)
    started = start_builtin(service)
    assert engine.entered.wait(5)
    writes = StoreWrites(service.store, "save", lambda scan, output=None: scan.state,
                         refuse=range(1, refused + 1))
    engine.release.set()

    done = wait_for(service, started.id, "done")

    assert writes.handed == ["done"] * (refused + 1) and writes.written == ["done"]
    assert waits == [service_module.FINAL_SAVE_PAUSE_S] * refused
    assert service._unsaved == {} and service.engines("")["unsaved_scans"] == 0
    assert (done.saved, done.problem) == (True, "")
    assert ReconService(ScanStore(tmp_path / "scans")).get(started.id)[0] == done


def test_a_store_that_breaks_for_no_reason_of_the_system_ends_a_scan_as_it_did_before(
        tmp_path, engine, waits, monkeypatch):
    thread_errors = []
    monkeypatch.setattr(threading, "excepthook", thread_errors.append)
    service = make(tmp_path, engine)
    started = start_builtin(service)
    assert engine.entered.wait(5)
    writes = StoreWrites(service.store, "save", lambda scan, output=None: scan.state,
                         refuse=(1,), error=ValueError("the store has a fault"))
    engine.release.set()

    ended = wait_for(service, started.id, "interrupted")

    assert writes.handed == ["done"], "tried once, with no more tries"
    assert waits == [] and service._unsaved == {} and service._live == {}
    assert [str(error.exc_value) for error in thread_errors] == ["the store has a fault"]
    assert ended.saved is True, "what is read from disk is not held in memory"


def test_a_scan_that_still_runs_cannot_be_saved_again_and_nothing_is_written(
        tmp_path, engine, waits):
    service, _kept, writes = a_scan_that_ended_and_could_not_be_saved(tmp_path, engine)
    running = a_second_scan_that_runs(service, engine)
    writes.refuse = ()
    tries = len(writes.handed)

    assert service.save_again(running) is None

    assert len(writes.handed) == tries and running in service._live
    engine.release.set()
    wait_for(service, running, "done")


def test_a_person_asking_for_one_kept_scan_to_be_saved_does_not_try_the_others(
        tmp_path, engine, waits):
    service, first, writes = a_scan_that_ended_and_could_not_be_saved(tmp_path, engine)
    second = start_builtin(service).id
    wait_for(service, second, "done")
    tries = len(writes.handed)
    writes.refuse = ()

    assert service.save_again(first).saved is True

    assert writes.handed[tries:] == ["done"], "one write, for the scan that was asked for"
    assert list(service._unsaved) == [second]


def test_closing_with_a_scan_that_still_runs_tries_only_the_kept_scans_and_leaves_it_running(
        tmp_path, engine, waits):
    service, kept, writes = a_scan_that_ended_and_could_not_be_saved(tmp_path, engine)
    running = a_second_scan_that_runs(service, engine)
    writes.refuse = ()
    tries = len(writes.handed)

    service.close()

    assert writes.handed[tries:] == ["done"] and kept not in service._unsaved
    assert service.get(running)[0].state == "running" and not service._live[running].cancel.is_set()
    engine.release.set()
    done = wait_for(service, running, "done")
    assert done.saved is True and writes.handed[tries + 1:] == ["done"], (
        "a scan that ends after the close is saved as any scan is")


def test_closing_says_so_for_each_scan_that_could_not_be_saved(
        tmp_path, engine, waits, caplog):
    service, first, _writes = a_scan_that_ended_and_could_not_be_saved(tmp_path, engine)
    second = start_builtin(service).id
    wait_for(service, second, "done")
    caplog.clear()

    with caplog.at_level("WARNING", logger=service_module.log.name):
        service.close()

    assert sorted(record.getMessage() for record in caplog.records) == sorted(
        f"scan {scan_id}: the result could not be saved when the app closed"
        for scan_id in (first, second))


@pytest.mark.parametrize("name", ["..", "a" * 300, "20260101-000000-ABCD", "", None, 7])
def test_a_name_that_is_no_scan_id_is_no_scan_whatever_is_on_disk(tmp_path, engine, name):
    service = make(tmp_path, engine)
    (tmp_path / "scan.json").write_text("{}", encoding="utf-8")

    assert service.exists(name) is False


def a_service_whose_scans_end_at_once(tmp_path, engine):
    """A service whose scan runs to its end inside the call that starts it, one second later
    on its clock at every reading, so each scan has an ID of its own in the order made."""
    ticks = []

    def now():
        ticks.append(None)
        return datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=len(ticks))

    engine.release.set()
    return make(tmp_path, engine, start_thread=lambda run, _label: run(), now=now)


def test_a_kept_scan_whose_folder_is_gone_is_listed_among_the_others_newest_first(
        tmp_path, engine, waits):
    service = a_service_whose_scans_end_at_once(tmp_path, engine)
    older = service.import_xml(ONE_HOST_XML, "older.xml")
    writes = StoreWrites(service.store, "save", lambda scan, output=None: scan.state,
                         refuse=range(1, 1000))
    engine.hosts = [host("10.0.0.5", 22)]
    kept = start_builtin(service).id
    writes.refuse = ()
    newer = service.import_xml(ONE_HOST_XML, "newer.xml")
    shutil.rmtree(service.store.root / kept)

    listed = service.list()
    found, unreadable = service.kept()

    assert [scan.id for scan in listed] == [newer.id, kept, older.id]
    assert [(scan.state, scan.saved, scan.hosts) for scan in listed if scan.id == kept] == [
        ("done", False, [])]
    assert [scan.id for scan, _seen in found] == [newer.id, kept, older.id] and unreadable == []
    assert [[h.key for h in scan.hosts] for scan, _seen in found if scan.id == kept] == [
        ["10.0.0.5"]]

    service.delete(kept)

    assert [scan.id for scan in service.list()] == [newer.id, older.id]
    assert [scan.id for scan, _seen in service.kept()[0]] == [newer.id, older.id]


def test_a_kept_scan_whose_folder_is_still_there_is_listed_once(tmp_path, engine, waits):
    service = a_service_whose_scans_end_at_once(tmp_path, engine)
    older = service.import_xml(ONE_HOST_XML, "older.xml")
    writes = StoreWrites(service.store, "save", lambda scan, output=None: scan.state,
                         refuse=range(1, 1000))
    engine.hosts = [host("10.0.0.5", 22)]
    kept = start_builtin(service).id
    writes.refuse = ()
    assert (service.store.root / kept).is_dir()
    assert kept in [scan.id for scan in service.store.list()]

    found, unreadable = service.kept()

    assert [scan.id for scan in service.list()] == [kept, older.id]
    assert [scan.id for scan, _seen in found] == [kept, older.id] and unreadable == []
    assert [len(scan.hosts) for scan, _seen in found if scan.id == kept] == [1]
