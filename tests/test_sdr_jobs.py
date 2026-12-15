import csv
import json
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core import tool_process
from src.core.field.sdr import Receiver
from src.core.sdr import calibration, discovery, owner, programs, runner, service
from src.core.sdr.decoders import DECODERS
from src.ui.web.server_lifecycle import WorkTracker


STICK = Receiver("rtlsdr:index2", "rtlsdr", 2, "", "RTL-SDR", "", "Stick", None,
                 None, None, None)
NEXUS = ('{"time":1567060699,"model":"Nexus-TH","id":42,"channel":2,'
         '"battery_ok":1,"temperature_C":20.5,"humidity":83}')
LACROSSE = ('{"time":"1685143304.542511","model":"LaCrosse-TX141THBv2","id":126,'
            '"channel":1,"battery_ok":1,"temperature_C":19.100,"humidity":55,'
            '"test":"No","mic":"CRC","mod":"ASK","freq":433.968,'
            '"rssi":-0.207,"snr":19.875,"noise":-20.082}')


@pytest.fixture
def context(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_SDR_DIR", str(tmp_path))
    monkeypatch.setattr(calibration, "load_settings", lambda: {})
    monkeypatch.setattr(discovery, "list_receivers", lambda: [STICK])
    program = programs.ProgramInfo("rtl_433", "/tools/rtl_433", "24.10")
    monkeypatch.setattr(programs, "find", lambda name: program)
    return SimpleNamespace(service={"receiver_owner": owner.build(None)}.get,
                           work_dispatch=lambda start, run, label: run())


def test_decoder_accepts_only_bounded_tuning_and_device_records():
    spec = DECODERS["rtl_433"]
    argv = spec.build_argv({"gain_db": 12.5}, STICK)
    for flag, value in (("-c", ""), ("-d", "2"), ("-F", "json"), ("-g", "12.5")):
        assert argv[argv.index(flag) + 1] == value
    for options in ({"frequency_hz": 0}, {"frequency_hz": 10**10}, {"gain_db": True},
                    {"gain_db": 50}, {"gain_db": "12 -F syslog"}, {"args": "-h"}):
        with pytest.raises(ValueError):
            spec.build_argv(options, STICK)
    for line in ("banner", "{", "{}", '{"model":"TH","rssi":NaN}'):
        assert spec.parse_line(line) is None
    row = spec.parse_line(LACROSSE)
    assert (row.frequency_hz, row.rssi_db, row.snr_db) == (433_968_000, -0.207, 19.875)
    assert row.time_utc == 1685143304.542511


def test_live_pages_and_stop_keep_receiver_until_exit(context, monkeypatch, tmp_path):
    ready, finish = Event(), Event()
    work = WorkTracker()
    context.work_dispatch = work.dispatch
    sdr = service.build(context)

    def run(argv, *, on_line, should_cancel):
        assert argv[0] == "/tools/rtl_433"
        for line in ("banner", NEXUS, LACROSSE):
            on_line(line)
        ready.set()
        assert finish.wait(5) and should_cancel()
        return runner.EndInfo(tool_process.CANCELLED, True, False, "Cancelled", 1)

    monkeypatch.setattr(runner, "run_program", run)
    job = sdr.start("rtl_433", STICK.id, {})
    try:
        assert ready.wait(5)
        first = sdr.records(job.id, 0, 1)
        assert first.next_cursor == 1 and first.rows[0]["frequency_hz"] == 433_920_000
        assert first.rows[0]["fields"]["humidity"] == 83
        second = sdr.records(job.id, first.next_cursor, 500)
        assert second.next_cursor == 2 and second.rows[0]["job_id"] == job.id
        with pytest.raises(owner.Busy):
            sdr.delete(job.id)
        assert sdr.stop(job.id).state == "stopping"
        with pytest.raises(owner.Busy):
            sdr.delete(job.id)
        with pytest.raises(owner.Busy):
            sdr.start("rtl_433", STICK.id, {})
    finally:
        finish.set()
        work.close(5)
    assert context.service("receiver_owner").owner_of(STICK.id) is None
    saved, = service.build(context).jobs()
    assert (saved.state, saved.records, saved.dropped) == ("ended", 2, 1)
    assert saved.program == "rtl_433 24.10"
    output = tmp_path / "jobs" / job.id / "output.txt"
    assert output.read_text().splitlines() == ["banner", NEXUS, LACROSSE]


def test_saved_exports_and_unknown_job(context, monkeypatch):
    def run(argv, *, on_line, should_cancel):
        on_line(NEXUS)
        on_line('{"model":"=SUM(1,2)","id":"@device"}')
        return runner.EndInfo(0, True, True, "Finished", 0)

    monkeypatch.setattr(runner, "run_program", run)
    job = service.build(context).start("rtl_433", STICK.id, {})
    sdr = service.build(context)
    lines = [json.loads(line) for line in sdr.export(job.id, "jsonl")]
    assert lines == sdr.records(job.id).rows
    rows = list(csv.DictReader(b"".join(sdr.export(job.id, "csv")).decode().splitlines()))
    assert json.loads(rows[0]["fields"])["temperature_C"] == 20.5
    assert rows[1]["model"] == "'=SUM(1,2)" and rows[1]["device_id"] == "'@device"
    with pytest.raises(ValueError):
        sdr.export(job.id, "xml")
    with pytest.raises(KeyError):
        sdr.records("../other")


def test_starts_use_the_current_saved_correction(context, monkeypatch):
    prefs = {"ppm_applied": -17, "ppm_pending": 31}
    receivers = {STICK.id: prefs, "rtlsdr:index0": {"ppm_applied": 9}}
    monkeypatch.setattr(calibration, "load_settings", lambda: {"sdr": {"receivers": receivers}})
    corrections = []

    def run(argv, *, on_line, should_cancel):
        corrections.append(argv[argv.index("-p") + 1])
        return runner.EndInfo(0, True, True, "Finished", 0)

    monkeypatch.setattr(runner, "run_program", run)
    sdr = service.build(context)
    sdr.start("rtl_433", STICK.id, {})
    prefs["ppm_applied"] = 0
    sdr.start("rtl_433", STICK.id, {})
    assert corrections == ["-17", "0"]


def test_delete_finished_job_keeps_index_until_disk_removal(context, monkeypatch, tmp_path):
    def run(argv, *, on_line, should_cancel):
        on_line(NEXUS)
        return runner.EndInfo(0, True, True, "Finished", 0)

    monkeypatch.setattr(runner, "run_program", run)
    sdr = service.build(context)
    job = sdr.start("rtl_433", STICK.id, {})
    other = sdr.start("rtl_433", STICK.id, {})
    assert sdr.records(job.id).next_cursor == 1
    with patch("src.core.field.files.remove_tree", side_effect=PermissionError):
        with pytest.raises(PermissionError):
            sdr.delete(job.id)
    assert sdr.job(job.id) == job
    sdr.delete(job.id)
    assert not (tmp_path / "jobs" / job.id).exists()
    assert sdr.jobs() == service.build(context).jobs() == [other]
    with pytest.raises(KeyError):
        sdr.delete(job.id)


def test_dispatch_failure_releases_claim_and_close_refuses_work(context):
    def refuse(start, run, label):
        raise RuntimeError("closing")

    context.work_dispatch = refuse
    sdr = service.build(context)
    with pytest.raises(RuntimeError, match="closing"):
        sdr.start("rtl_433", STICK.id, {})
    assert sdr.jobs()[0].state == "failed"
    assert context.service("receiver_owner").owner_of(STICK.id) is None
    sdr.delete(sdr.jobs()[0].id)
    assert sdr.jobs() == []
    sdr.close()
    with pytest.raises(RuntimeError, match="closed"):
        sdr.start("rtl_433", STICK.id, {})
