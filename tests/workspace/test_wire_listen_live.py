"""Exercise the Listen workspace with silent audio and one weather observation."""

import json
import re
import sys
import time
from contextlib import contextmanager, redirect_stderr
from dataclasses import replace
from io import StringIO
from threading import Event
from types import SimpleNamespace
from unittest.mock import ANY, Mock, patch

import pytest

from src.core import install, tool_process
from src.core.field.codec import Page
from src.core.field.sdr import DecoderJob, Receiver
from src.core.sdr import calibration, discovery, programs, runner
from src.core.sdr.audio import ListenService, ListenSnapshot, TuneResult, TuneTarget
from src.core.sdr.owner import ReceiverOwner
from src.core.sdr.service import SdrService
from src.ui.web.workspace.handlers.wire_listen_live import NOTICE
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

HOME = "/work/capture/listen"
RTL = Receiver(id="rtlsdr:private-serial", kind="rtlsdr", serial="private-serial",
               index=2, tuner="", product="RTL", label="private-serial", owner=None,
               ppm_applied=None, ppm_pending=None, last_check=None)


def acknowledged(hz, mode):
    return dict(notice=NOTICE, acknowledgedHz=hz, acknowledgedMode=mode)


@contextmanager
def desktop():
    with (
        patch.object(discovery, "list_receivers", return_value=[RTL]) as inventory,
        patch("subprocess.Popen", side_effect=AssertionError),
        patch("socket.socket.connect", side_effect=AssertionError),
        patch("serial.Serial.open", side_effect=AssertionError),
        factory() as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        field = app.extensions["cc_field"]
        owner = field._services["receiver_owner"] = ReceiverOwner()
        audio = field._services["listen"] = Mock()
        decoder = field._services["sdr"] = Mock()
        status = {"gain": "auto", "freq_hz": 99500000, "mode": "wfm", "progress": "Receiving.",
                  "warning": "", "recording": False, "dropped": 0, "released": False}
        audio.status.return_value = status
        audio.pcm.side_effect = lambda job, cursor, size: (bytes(960), cursor + 960, 0.5, True)

        def open_audio(receiver, *args, stopped):
            audio.claim = owner.claim(receiver, "playing")
            status.update(released=False)
            return audio.claim.job_id

        def stop_audio(job):
            assert job == audio.claim.job_id
            audio.claim.cancel.set()
            owner.release(audio.claim)
            status.update(progress="Stopped.", released=owner.owner_of(RTL.id) is None)
            return status["released"]

        def snapshot(run):
            return ListenSnapshot(run, RTL.id, status["released"], status["released"], False,
                                  "auto", 0, "idle", None, not status["released"], None,
                                  dict(status, phase="idle", audioReady=not status["released"],
                                       finishing=False, record=None, file=None), None, None)

        audio.snapshot.side_effect = snapshot
        audio.snapshots.side_effect = lambda: [snapshot("playing")] if audio.start.called else []
        audio.ended_dropped.return_value = 0

        audio.start.side_effect = open_audio

        def target(run):
            return TuneTarget(run, RTL.id, "stream", status["freq_hz"], status["mode"],
                              None, None, "idle", 0, None)

        def tune(job, hz, *, expected):
            assert target(job) == expected
            status.update(freq_hz=hz)
            return TuneResult("tuned", hz, None, f"Retuning to {hz} Hz.")

        audio.target.side_effect = target
        audio.tune.side_effect = tune
        audio.request_stop.side_effect = stop_audio
        job = DecoderJob(id="decoding", receiver_id=RTL.id, decoder="rtl_433", options={
            "frequency_hz": 433920000}, state="running", started_at=100, ended_at=None,
            end_words="", records=1, dropped=0, program="rtl_433")
        def start_decoder(*args, stopped):
            decoder.claim = owner.claim(RTL.id, job.id)
            decoder.jobs.return_value = [job]
            return job

        def stop_decoder(run):
            assert run == job.id
            owner.release(decoder.claim)
            decoder.jobs.return_value = [replace(job, state="ended", ended_at=101)]
            return replace(job, state="stopping")

        decoder.job.return_value = job
        decoder.start.side_effect = start_decoder
        decoder.jobs.return_value = []
        decoder.stop.side_effect = stop_decoder
        decoder.records.return_value = Page([dict(
            seq=1, time_utc=101, frequency_hz=433920000, model="Weather", device_id="private-id",
            fields={"temperature_C": 24, "key": "private-value"}, rssi_db=-63, snr_db=14,
        )], 1, 0)
        client, headers = sign_in(app)
        html, boot, _ = bootstrap(client, HOME)
        assert "fixture" not in boot["capabilities"]
        revision = client.get(COMMANDS).json["revision"]

        def send(command, request=None, decision=None, **changes):
            event = dict(id=command, request=request or {}, documentId=boot["documentId"],
                         registryRevision=revision, revision=boot["revision"])
            extra = {"X-Workspace-Decision": decision, "X-Workspace-Confirm": "true"
                     } if decision else {}
            return client.post(INVOKE, json=event | changes, headers=headers | extra)

        yield SimpleNamespace(**locals())


@contextmanager
def receivers(desk, tmp_path, *, stuck=False):
    ready = Event()

    def simulate(argv, *, on_line, should_cancel, on_bytes=None):
        if on_bytes is None:
            assert argv[0] == "rtl_433"
            on_line(json.dumps({"model": "Weather", "id": "private-id", "temperature_C": 24}))
        else:
            assert argv[0] == "rtl_fm"
        deadline = time.monotonic() + 30
        while not should_cancel():
            if time.monotonic() >= deadline:
                return runner.EndInfo(1, False, False, "Receiver was never stopped.", 0)
            if on_bytes:
                on_bytes(bytes(960))
            ready.set()
            time.sleep(0.02)
        return runner.EndInfo(tool_process.CANCELLED, not stuck, False, "Stopped.", 0)

    def find(name):
        return SimpleNamespace(name=name, path=name, version="1")

    with (
        patch.object(install, "sdr_dir", return_value=tmp_path),
        patch.object(discovery, "_other_rtl_user", return_value=False),
        patch.object(calibration, "applied_ppm", return_value=0),
        patch.object(programs, "find", find),
        patch.object(runner, "run_program", simulate),
    ):
        desk.audio = desk.field._services["listen"] = ListenService(desk.owner, desk.field)
        desk.decoder = desk.field._services["sdr"] = SdrService(desk.owner, desk.field)
        try:
            yield ready
        finally:
            desk.audio.close()
            desk.decoder.close()


def start(desk, mode="wfm", hz=99500000):
    reply = desk.send("listen.discover")
    assert reply.status_code == 200, reply.json
    assert b"private-" not in reply.data
    receiver, = reply.json["result"]["receivers"]
    request = dict(receiver=receiver["key"], mode=mode, freq_hz=hz) | acknowledged(hz, mode)
    review = desk.send("listen.start", request)
    assert review.status_code == 428, review.json
    reply = desk.send("listen.start", request, review.json["decision"])
    assert reply.status_code == 200, reply.json
    return reply.json["result"]["runId"]


def test_live_audio_uses_local_consent_and_review_then_tunes_and_stops():
    with desktop() as desk:
        assert desk.client.post(INVOKE, json={}).status_code == 403
        assert desk.send("listen.discover", registryRevision=None).status_code == 409
        assert desk.send("listen.discover", documentId="gone").status_code == 409
        desk.inventory.assert_not_called()
        run = start(desk)
        desk.audio.start.assert_called_once_with(RTL.id, 99500000, "wfm", 0, "auto", stopped=ANY)
        tune = {"runId": run, "freq_hz": 99600000} | acknowledged(99600000, "wfm")
        decision = desk.send("listen.retune", tune).json["decision"]
        other = tune | {"freq_hz": 99700000, "acknowledgedHz": 99700000}
        assert desk.send("listen.retune", other, decision).status_code == 403
        desk.audio.tune.assert_not_called()
        decision = desk.send("listen.retune", tune).json["decision"]
        assert desk.send("listen.retune", tune, decision).status_code == 200
        target = {"runId": run, "decoder": False}
        state = desk.send("listen.follow", target).json["result"]
        assert state["freq_hz"] == 99600000
        assert state["released"] is False
        assert desk.send("listen.halt", target).status_code == 200
        desk.audio.request_stop.assert_called_once_with(run)
        assert desk.send("listen.follow", target).json["result"]["released"] is True


def test_receiver_change_consent_and_revision_refuse_before_open():
    with desktop() as desk:
        desk.field.local_only = False
        assert desk.send("listen.discover").status_code == 403
        desk.inventory.assert_not_called()
        desk.field.local_only = True
        desk.inventory.return_value = []
        assert "No RTL-SDR" in desk.send("listen.discover").json["result"]["reason"]
        desk.inventory.return_value = [RTL]
        receiver, = desk.send("listen.discover").json["result"]["receivers"]
        data = dict(receiver=receiver["key"], mode="am", freq_hz=99500000) | acknowledged(
            99500000, "am")
        for change in ({"notice": "Other words."}, {"mode": "tx"}, {"freq_hz": -1}):
            assert desk.send("listen.start", data | change).status_code in (400, 403)
        assert desk.send("listen.start", data, revision=-1).status_code == 409
        claim = desk.owner.claim(RTL.id, "other")
        assert desk.send("listen.start", data).status_code == 409
        desk.owner.release(claim)
        decision = desk.send("listen.start", data).json["decision"]
        desk.inventory.return_value = []
        desk.send("listen.discover")
        assert desk.send("listen.start", data, decision).status_code in (400, 403, 409)
        desk.audio.start.assert_not_called()
        desk.decoder.start.assert_not_called()


def test_reopen_finds_the_live_listener_without_restarting_audio():
    with desktop() as desk:
        run = start(desk)
        refreshed = desk.send("listen.discover").json["result"]
        target = refreshed["receivers"][0]["active"]
        assert target == dict(runId=run, decoder=False)
        assert desk.send("listen.halt", target).status_code == 200
        assert not desk.send("listen.discover").json["result"]["receivers"][0]["busy"]
        desk.audio.start.assert_called_once()


def test_decoder_has_bounded_redacted_rows_and_stops():
    with desktop() as desk:
        run = start(desk, "rtl_433", 433920000)
        desk.decoder.start.assert_called_once_with(
            "rtl_433", RTL.id, {"frequency_hz": 433920000}, stopped=ANY)
        target = dict(runId=run, decoder=True)
        reply = desk.send("listen.follow", target)
        assert reply.status_code == 200 and b"private-" not in reply.data
        row, = reply.json["result"]["rows"]
        assert row["seq"] == 1 and "24" in row["readings"]
        desk.decoder.records.assert_called_once_with(run, 0, 100)
        assert desk.send("listen.halt", target).status_code == 200
        desk.decoder.stop.assert_called_once_with(run)


@pytest.mark.parametrize("mode", ["wfm", "rtl_433"])
@pytest.mark.parametrize("stop", ["proxy", "nonlocal", "cancel_all"])
def test_can_stop_running_receiver_after_access_changes(tmp_path, mode, stop):
    with desktop() as desk, receivers(desk, tmp_path) as ready:
        decoder = mode == "rtl_433"
        run = start(desk, mode, 433920000 if decoder else 99500000)
        assert ready.wait(5)
        assert desk.owner.owner_of(RTL.id) == run
        target = {"runId": run, "decoder": decoder}
        live = desk.send("listen.follow", target)
        assert live.status_code == 200 and b"private-" not in live.data
        if decoder:
            assert live.json["result"]["rows"][0]["readings"] == "temperature_C 24"
        else:
            assert live.json["result"]["freq_hz"] == 99500000
        if stop == "cancel_all":
            (desk.decoder if decoder else desk.audio).cancel_all()
        else:
            if stop == "proxy":
                desk.headers["X-Forwarded-For"] = "192.0.2.1"
            else:
                desk.field.local_only = False
            for command in ("listen.discover", "listen.start", "listen.retune"):
                assert desk.send(command).status_code == 403
            reply = desk.send("listen.halt", target)
            assert reply.status_code == 200, reply.json
            assert reply.json["result"]["halted"]
        deadline = time.monotonic() + 5
        while desk.owner.owner_of(RTL.id) and time.monotonic() < deadline:
            time.sleep(0.005)
        assert desk.owner.owner_of(RTL.id) is None
        if decoder:
            assert desk.decoder.job(run).state == "ended"
        else:
            assert desk.audio.status(run)["progress"] == "Stopped."


def test_stuck_audio_reports_the_stop_failure_and_keeps_its_claim(tmp_path):
    with desktop() as desk, receivers(desk, tmp_path, stuck=True) as ready:
        run = start(desk)
        assert ready.wait(5)
        reply = desk.send("listen.halt", {"runId": run, "decoder": False})
        assert reply.status_code == 409, reply.json
        assert reply.json["error"] == "The receiver did not stop."
        assert desk.owner.owner_of(RTL.id) == run


def browser_session():
    with redirect_stderr(StringIO()), desktop() as desk:
        assets = {path: desk.client.get(path).get_data(as_text=True)
                  for path in re.findall(r'"(/work/assets/[^"]+)"', desk.html)}
        print(json.dumps(dict(html=desk.html, assets=assets)), flush=True)
        for line in sys.stdin:
            data = json.loads(line)
            assert data["path"] in (COMMANDS, INVOKE, "/api/work/describe?page=listen")
            if data["path"] == INVOKE:
                assert data["json"]["id"].startswith("listen.")
            reply = desk.client.open(**data)
            print(json.dumps(dict(status=reply.status_code, json=reply.json)), flush=True)


if __name__ == "__main__":
    browser_session()
