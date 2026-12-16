"""Exercise the Listen workspace with silent audio and one weather observation."""

import json
import re
import sys
from contextlib import contextmanager, redirect_stderr
from dataclasses import replace
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.core.field.codec import Page
from src.core.field.sdr import DecoderJob, Receiver
from src.core.sdr import discovery
from src.core.sdr.owner import ReceiverOwner
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

HOME = "/work/capture/listen"
RTL = Receiver(id="rtlsdr:private-serial", kind="rtlsdr", serial="private-serial",
               index=2, tuner="", product="RTL", label="private-serial", owner=None,
               ppm_applied=None, ppm_pending=None, last_check=None)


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
        status = {"freq_hz": 99500000, "mode": "wfm", "progress": "Receiving.",
                  "warning": "", "recording": False, "dropped": 0}
        audio.status.return_value = status
        audio.pcm.side_effect = lambda job, cursor, size: (bytes(960), cursor + 960, 0.5, True)

        def open_audio(receiver, *args):
            audio.claim = owner.claim(receiver, "playing")
            return audio.claim.job_id

        def stop_audio(job):
            assert job == audio.claim.job_id
            owner.release(audio.claim)
            status.update(progress="Stopped.")

        audio.start.side_effect = open_audio
        audio.tune.side_effect = lambda job, hz: status.update(freq_hz=hz)
        audio.stop.side_effect = stop_audio
        job = DecoderJob(id="decoding", receiver_id=RTL.id, decoder="rtl_433", options={
            "frequency_hz": 433920000}, state="running", started_at=100, ended_at=None,
            end_words="", records=1, dropped=0, program="rtl_433")
        decoder.start.return_value = decoder.job.return_value = job
        decoder.jobs.return_value = []
        decoder.stop.return_value = replace(job, state="stopping")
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


def start(desk, mode="wfm", hz=99500000):
    reply = desk.send("listen.discover")
    assert reply.status_code == 200, reply.json
    assert b"private-" not in reply.data
    receiver, = reply.json["result"]["receivers"]
    request = dict(receiver=receiver["key"], mode=mode, freq_hz=hz, acknowledged=True)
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
        desk.audio.start.assert_called_once_with(RTL.id, 99500000, "wfm", 0, "auto")
        tune = {"runId": run, "freq_hz": 99600000}
        decision = desk.send("listen.retune", tune).json["decision"]
        assert desk.send("listen.retune", tune | {"freq_hz": 99700000}, decision).status_code == 403
        desk.audio.tune.assert_not_called()
        decision = desk.send("listen.retune", tune).json["decision"]
        assert desk.send("listen.retune", tune, decision).status_code == 200
        target = {"runId": run, "decoder": False}
        state = desk.send("listen.follow", target).json["result"]
        assert state["freq_hz"] == 99600000
        assert desk.send("listen.halt", target).status_code == 200
        desk.audio.stop.assert_called_once_with(run)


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
        data = dict(receiver=receiver["key"], acknowledged=True, mode="am", freq_hz=99500000)
        for change in ({"acknowledged": False}, {"mode": "tx"}, {"freq_hz": -1}):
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
        desk.decoder.start.assert_called_once_with("rtl_433", RTL.id, {"frequency_hz": 433920000})
        target = dict(runId=run, decoder=True)
        reply = desk.send("listen.follow", target)
        assert reply.status_code == 200 and b"private-" not in reply.data
        row, = reply.json["result"]["rows"]
        assert row["seq"] == 1 and "24" in row["readings"]
        desk.decoder.records.assert_called_once_with(run, 0, 100)
        assert desk.send("listen.halt", target).status_code == 200
        desk.decoder.stop.assert_called_once_with(run)


def browser_session():
    with redirect_stderr(StringIO()), desktop() as desk:
        assets = {path: desk.client.get(path).get_data(as_text=True)
                  for path in re.findall(r'"(/work/assets/[^"]+)"', desk.html)}
        print(json.dumps(dict(html=desk.html, assets=assets)), flush=True)
        for line in sys.stdin:
            data = json.loads(line)
            assert data["path"] in (COMMANDS, INVOKE)
            if data["path"] == INVOKE:
                assert data["json"]["id"].startswith("listen.")
            reply = desk.client.open(**data)
            print(json.dumps(dict(status=reply.status_code, json=reply.json)), flush=True)


if __name__ == "__main__":
    browser_session()
