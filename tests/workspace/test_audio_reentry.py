"""Follow the claim and the recording independently across Listen documents."""

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from unittest.mock import patch

import pytest

from src.core.sdr import calibration, runner
from src.core.sdr.store import JobStore
from src.ui.web.workspace.handlers import listen_watch
from tests.workspace.test_dispatch import bootstrap
from tests.workspace.test_finish_retune import HZ, hold, record
from tests.workspace.test_parity_audio_recording import desktop
from tests.workspace.test_wire_listen_live import HOME, RTL, receivers, start
from tests.workspace.test_wire_listen_live import desktop as radios


def watch(desk, **kwargs):
    reply = desk.send("listen.watch", **kwargs)
    assert reply.status_code == 200, reply.json
    assert b"private-" not in reply.data
    assert reply.json["expires"] == 5
    return reply.json["result"]


def test_field_stop_releases_before_the_last_file_and_does_not_restart(tmp_path):
    with desktop(tmp_path) as desk, hold("promote") as (entered, release):
        run, writer = record(desk, "session")
        target = dict(runId=run, decoder=False)
        assert "listen" in desk.field.ask_to_stop()
        assert desk.stream.session.claim.cancel.wait(5)
        assert desk.owner.owner_of(RTL.id) == run
        desk.stream.eof.set()
        assert entered.wait(5)
        assert desk.owner.owner_of(RTL.id) is None
        assert desk.audio.active_recordings() == ((run, None),)
        assert desk.send("listen.halt", target).json["result"]["released"]
        assert not desk.audio.status(run)["released"]
        state, = watch(desk)["changes"]["targets"]
        assert state["phase"] == "finishing" and state["release"] == "released"
        assert state["record"] == writer.record and state["file"] is None
        release.set()
        desk.stream.session.thread.join(5)
        assert not desk.audio.running()
        _, second, _ = bootstrap(desk.client, HOME)
        after, = watch(desk, documentId=second["documentId"])["changes"]["targets"]
        assert after["file"] == writer.result.wire()
        assert after["release"] == "released" and after["phase"] == "idle"
        other = desk.owner.claim(RTL.id, "another")
        try:
            assert watch(desk)["runs"][0]["release"] == "occupied"
            assert not desk.send("listen.follow", target).json["result"]["released"]
            assert not other.cancel.is_set()
        finally:
            desk.owner.release(other)


def test_request_only_waits_for_exit_and_does_not_depend_on_discovery(tmp_path):
    with desktop(tmp_path) as desk:
        run = start(desk)
        desk.field.local_only = False
        target = dict(runId=run, decoder=False)
        with patch("src.core.sdr.discovery.list_receivers", side_effect=AssertionError):
            result = desk.send("listen.halt", target).json["result"]
            assert not result["halted"] and not result["released"]
            assert result["progress"] == "Stopping."
            assert desk.owner.owner_of(RTL.id) == run
            assert desk.stream.session.claim.cancel.is_set()
            desk.field.local_only = True
            with (patch.object(Path, "glob", side_effect=AssertionError),
                  patch.object(Path, "iterdir", side_effect=AssertionError),
                  patch("src.config.settings.patch_settings", side_effect=AssertionError)):
                assert watch(desk)["runs"][0]["release"] == "stopping"
            with patch.object(desk.owner, "owner_of", side_effect=[run, "replacement"]):
                changed = watch(desk)
                assert changed["runs"][0]["release"] == "unknown"
                assert not changed["changes"]["complete"]
            desk.stream.end()
            assert watch(desk)["runs"][0]["release"] == "released"


@pytest.mark.parametrize("stuck", [True, False])
def test_terminal_decoder_is_not_a_release_until_the_claim_is_free(tmp_path, stuck):
    with radios() as desk, receivers(desk, tmp_path, stuck=stuck) as ready:
        run = start(desk, "rtl_433", 433920000)
        assert ready.wait(5)
        desk.inventory.return_value = []
        calls = desk.inventory.call_count
        with patch.object(desk.decoder, "records", wraps=desk.decoder.records) as read:
            first = watch(desk)
            assert first["runs"][0]["release"] == "active"
            assert first["observations"][0]["readings"] == "temperature_C 24"
            assert first["observations"][0]["id"] == run + ":1"
            assert watch(desk)["changes"]["sequence"] > first["changes"]["sequence"]
            read.assert_called_once_with(run, 0, 100)
        claim = desk.decoder._claims[run]
        ended = Event()
        original = desk.decoder._finish

        def finished(*args, **kwargs):
            original(*args, **kwargs)
            ended.set()

        with patch.object(desk.decoder, "_finish", finished):
            claim.cancel.set()
            assert ended.wait(5)
        target = dict(runId=run, decoder=True)
        state = "held" if stuck else "released"
        assert watch(desk)["runs"][0]["release"] == state
        assert desk.send("listen.follow", target).json["result"]["released"] is not stuck
        assert desk.send("listen.halt", target).json["result"]["released"] is not stuck
        assert desk.inventory.call_count == calls


def test_retained_audio_survives_history_eviction(tmp_path):
    with desktop(tmp_path) as desk, patch.object(calibration, "select_receiver", return_value=RTL):
        with patch.object(runner, "run_program", return_value=runner.EndInfo(1, False, False, "", 0)):
            run = desk.audio.start(RTL.id, HZ, "wfm", 0, "auto")
            desk.audio._get(run).thread.join(5)
        with patch.object(runner, "run_program", return_value=runner.EndInfo(0, True, True, "", 0)):
            for _ in range(6):
                job = desk.audio.start("rtlsdr:other", HZ, "wfm", 0, "auto")
                desk.audio._get(job).thread.join(5)
        current = watch(desk)
        assert current["endedDropped"] == 2 and len(current["runs"]) == 5
        first = current["runs"][0]
        assert first["id"] == run and first["release"] == "held"
        assert desk.send("listen.halt", dict(runId=run, decoder=False)).status_code == 409


def test_loaded_only_and_partial_failure():
    with radios() as desk:
        desk.field._services.clear()
        with patch.object(desk.field, "service", side_effect=AssertionError):
            idle = watch(desk)
            assert not idle["runs"] and "No receiver running" in idle["says"]
        desk.field._failed["listen"] = (0, "offline")
        assert desk.send("listen.watch").status_code == 503
        desk.field._services["sdr"] = desk.decoder
        assert "unavailable" in watch(desk)["says"]
        desk.field._failed["sdr"] = (0, "offline")
        assert desk.send("listen.watch").status_code == 503


def test_bound_both_lists_and_keep_manual_follow():
    with radios() as desk:
        job = desk.decoder.job.return_value
        jobs = [replace(job, id=f"job{i:03}", records=100) for i in range(501)]
        desk.decoder.jobs.return_value = jobs
        desk.decoder.job.return_value = jobs[-1]
        desk.audio.snapshots.return_value = ()
        desk.audio.ended_dropped.return_value = 0
        page = desk.decoder.records.return_value
        page.rows[:] = [dict(page.rows[0], seq=i + 1) for i in range(100)]
        result = watch(desk)
        assert len(result["runs"]) == len(result["changes"]["targets"]) == 500
        assert result["withheld"] == 1 and "omitted" in result["says"]
        assert not result["changes"]["complete"]
        assert result["observationsWithheld"] == 49600
        assert len(result["observations"]) == 500
        assert desk.decoder.records.call_count == 5
        assert desk.send("listen.follow", dict(runId=jobs[-1].id, decoder=True)).status_code == 200


def test_unreadable_history_does_not_change_receiver_ownership(tmp_path, caplog):
    with radios() as desk:
        job = replace(desk.decoder.job.return_value, id="a" * 32, receiver_id="rtlsdr:other",
                      state="ended", ended_at=105)
        desk.decoder.jobs.return_value = [job]
        store = JobStore(tmp_path)
        desk.decoder.records.side_effect = lambda _, cursor, limit: store.records(job, cursor, limit)
        current = watch(desk)
        assert current["runs"][0]["release"] == "released"
        assert current["changes"]["complete"]
        assert current["observationsWithheld"] == 1
        assert "decoder observations" in current["says"].lower()
        assert "Receiver status unavailable" not in current["says"]
        desk.field._failed["sdr"] = (0, "offline")
        assert not watch(desk)["changes"]["complete"]
        desk.field._failed.pop("sdr")
        assert watch(desk)["changes"]["complete"]
        assert len([r for r in caplog.records if r.name == listen_watch.__name__]) == 1
        desk.decoder.records.side_effect = None
        desk.decoder.records.return_value.rows.clear()
        short = watch(desk)
        assert short["changes"]["complete"] and short["observationsWithheld"] == 1
        assert "decoder observations" in short["says"].lower()


@pytest.mark.parametrize("source", ["audio", "jobs", "observations"])
def test_read_fault_is_logged_once_without_exception_text_and_resets(caplog, source):
    with radios() as desk:
        job = replace(desk.decoder.job.return_value, state="ended", ended_at=105)
        desk.decoder.jobs.return_value = [job]
        read = {"audio": desk.audio.snapshots, "jobs": desk.decoder.jobs,
                "observations": desk.decoder.records}[source]
        good = read.side_effect

        def broken(*args):
            raise FileNotFoundError("private-account/records.jsonl")

        def reports():
            return [entry for entry in caplog.records if entry.name == listen_watch.__name__]

        for count in (1, 2):
            read.side_effect = broken
            for _ in range(2):
                result = watch(desk)
                assert "unavailable" in result["says"]
            assert len(reports()) == count
            report = reports()[-1]
            assert report.exc_info is None
            assert "FileNotFoundError" in report.getMessage()
            assert "private-account" not in report.getMessage()
            if count == 1:
                read.side_effect = good
                assert watch(desk)["observations"]
                desk.decoder.jobs.return_value = [replace(job, records=2)]


def test_update_time_has_whole_seconds_in_utc():
    with radios() as desk:
        result = watch(desk)
        stamp = datetime.fromtimestamp(result["asOf"], UTC)
        assert result["updated"] == stamp.strftime("%Y-%m-%d %H:%M:%S")
