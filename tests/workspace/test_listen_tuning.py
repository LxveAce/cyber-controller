"""Run the Listen workspace against synthetic USB inventory and receiver pipes."""

import base64
import json
import re
import struct
import sys
import time
from contextlib import contextmanager, redirect_stderr
from functools import partial
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from werkzeug.exceptions import BadRequest

from src.core import install, tool_process
from src.core.sdr import discovery, programs, runner
from src.core.sdr.audio import ListenService
from src.core.sdr.owner import ReceiverOwner
from src.ui.web.workspace.handlers.listen_tuning import _preview
from src.ui.web.workspace.handlers.wire_listen_live import NOTICE
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

HOME = "/work/capture/listen"
STICKS = (("alpha-local", "Quartz", "2-1 0bda:2838"), ("beta-local", "Topaz", "2-2 0bda:2832"))


class ReceiverProcess:
    def __init__(self, radio, argv, env, *, split):
        assert split and argv[0] == "rtl_fm"
        radio.calls.append(argv)
        self.radio = radio
        self.hz = int(argv[argv.index("-f") + 1])
        self.process = self
        self.output = self.samples
        self.error = self.diagnostics
        self.frames = 0
        self.next_frame = 0
        self.reported_frame = 0
        self.gain = argv[argv.index("-g") + 1] if "-g" in argv else "automatic"
        radio.opened.set()

    def diagnostics(self):
        if self.reported_frame == self.frames:
            raise BlockingIOError
        self.reported_frame = self.frames
        if self.frames >= 26:
            self.radio.ready.set()
        if self.frames == 1:
            return f"gain set to {self.gain}\n".encode()
        if self.frames == 2:
            if self.hz == 100_100_000:
                return b"usb_claim failed\n"
            if self.hz == 100_300_000:
                return b"Using device 9: changed\n"
        raise BlockingIOError

    def samples(self):
        now = time.monotonic()
        if now < self.next_frame or (self.hz == 100_500_000 and self.frames >= 26):
            raise BlockingIOError
        self.next_frame = now + 480 / 24000
        self.frames += 1
        if self.hz == 121_500_000:
            return struct.pack("<hh", 32500, 16000) * 240
        if 118_000_000 <= self.hz < 137_000_000:
            return struct.pack("<hh", 5, 15) * 240
        return struct.pack("<hhhh", 0, 12000, 0, -12000) * 120

    def poll(self):
        return None

    def gone(self):
        return False

    def end(self):
        return True

    def close(self):
        self.radio.closed.set()


def pipe_read(pipe):
    try:
        return pipe()
    except BlockingIOError:
        return None


@contextmanager
def desktop():
    def find(name):
        return SimpleNamespace(path=name) if name == "rtl_fm" else None

    radio = SimpleNamespace(calls=[], sticks=list(STICKS), opened=Event(), ready=Event(), closed=Event())
    simulate = partial(runner.run_program, start_tree=partial(ReceiverProcess, radio))
    with (
        patch.object(discovery, "_usb_sticks", lambda: list(radio.sticks)),
        patch.object(discovery, "_other_rtl_user", return_value=False),
        patch.object(programs, "find", find),
        patch.object(tool_process, "bytes_from", pipe_read),
        patch.object(runner, "run_program", simulate),
        patch("subprocess.Popen", side_effect=AssertionError),
        patch("socket.socket.connect", side_effect=AssertionError),
        patch("serial.Serial.open", side_effect=AssertionError),
        factory() as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        field = app.extensions["cc_field"]
        owner = field._services["receiver_owner"] = ReceiverOwner()
        audio = field._services["listen"] = ListenService(owner, field)
        client, headers = sign_in(app)
        html, boot, _ = bootstrap(client, HOME)
        assert "fixture" not in boot["capabilities"]
        snapshot = client.get(COMMANDS).json

        def send(command, data, decision=None):
            event = dict(id="listen." + command, request=data, documentId=boot["documentId"],
                         registryRevision=snapshot["revision"], revision=boot["revision"])
            review = {"X-Workspace-Decision": decision, "X-Workspace-Confirm": "true"} if decision else {}
            return client.post(INVOKE, json=event, headers=headers | review)

        def accept(command, data):
            review = send(command, data)
            assert review.status_code == 428, review.json
            reply = send(command, data, review.json["decision"])
            assert reply.status_code == 200, reply.json
            return reply.json["result"]

        try:
            yield SimpleNamespace(**locals())
        finally:
            audio.close()


def discovery_rows(desk):
    reply = desk.send("discover", {})
    assert reply.status_code == 200, reply.json
    assert b"-local" not in reply.data
    return reply.json["result"]["receivers"]


def draft(row, mode="am", hz=118000000, gain="7.7", squelch=5):
    return dict(receiver=row["key"], mode=mode, freq_hz=hz, gain=gain, squelch=squelch,
                notice=NOTICE, acknowledgedHz=hz, acknowledgedMode=mode)


def test_mhz_channels_and_fractional_grid_preview_only():
    with desktop() as desk:
        def preview(mhz, channel="", offset=0, country="US", status=200, **changes):
            request = dict(country=country, mhz=mhz, channel=channel, offset=offset,
                           preset="ignored", mode="ignored", step_hz=-1, automatic=True, edit=17)
            reply = desk.send("previewTuning", request | changes)
            assert reply.status_code == status, reply.json
            if status == 200:
                assert reply.json["result"]["edit"] == 17
            return reply.json.get("result")

        assert preview("99,5")["step_hz"] == 200000
        assert preview("99.5")["mode"] == "wfm"
        assert preview("121.5")["preset"] == "air"
        assert preview("24")["step_hz"] == 12500
        assert preview("24")["mode"] == "nfm"
        assert preview("118", offset=1, country="GB")["freq_hz"] == 118008333
        assert preview("118.008333", offset=2, country="GB")["freq_hz"] == 118025000
        assert preview("118", offset=-1, country="GB")["freq_hz"] == 136975000
        assert preview("136.975", offset=1, country="GB")["freq_hz"] == 118000000
        assert preview("162.55", "1", -1)["channel"] == 7
        assert preview("162.55", "7", 1)["freq_hz"] == 162400000
        assert preview("462.5625", "15")["freq_hz"] == 462550000
        for bad in ("1e2", "23.999999", "1766.000001", "118.0000001", ""):
            preview(bad, status=400)
        preview("162.55", "8", status=400)
        preview("99.5", offset=101, status=400)
        preview("99.5", edit=-1, status=400)
        for edit in (True, 1.5, "0"):
            preview("99.5", edit=edit, status=409)
        desk.field.local_only = False
        preview("99.5", status=403)
        assert not desk.radio.calls


@pytest.mark.parametrize("edit", [-1, True, 1.5, "0"])
def test_preview_rejects_invalid_edit_numbers(edit):
    with pytest.raises(BadRequest, match="edit"):
        _preview(SimpleNamespace(request=dict(country="US", mhz="118", channel="", offset=0,
                                              automatic=True, step_hz=0, mode="", preset="", edit=edit)))


def test_explicit_steps_keep_the_displayed_band_mode_and_spacing():
    with desktop() as desk:
        def step(status=200, **choices):
            request = dict(country="US", mhz="121.5", channel="", offset=1, preset="guard",
                           mode="am", step_hz=0, automatic=False, edit=0)
            reply = desk.send("previewTuning", request | choices)
            assert reply.status_code == status, reply.json
            return reply.json.get("result")

        guard = step()
        assert (guard["preset"], guard["freq_hz"], guard["edit"]) == ("guard", 121500000, 0)
        free = step(preset="", step_hz=5000, mode="nfm")
        assert (free["preset"], free["freq_hz"], free["mode"]) == ("", 121505000, "nfm")
        assert step(preset="", mhz="24", step_hz=5000, offset=-1)["freq_hz"] == 1766000000
        assert step(preset="wx", mhz="162.55", channel="7", mode="nfm")["channel"] == 1
        assert step(preset="air", country="GB", mhz="118", step_hz=8333, offset=3)[
            "freq_hz"] == 118025000
        assert step(preset="air", mhz="136.975", step_hz=25000)["freq_hz"] == 118000000
        for invalid in (dict(step_hz=5000), dict(preset=""), dict(preset="air", step_hz=7),
                        dict(mode="rtl_433"), dict(mhz="121.51"), dict(channel="1"),
                        dict(country="GB", preset="wx", mhz="162.55")):
            step(400, **invalid)
        assert not desk.radio.calls


def test_receiver_identity_driver_hints_and_changed_decisions():
    with desktop() as desk:
        a, b = discovery_rows(desk)
        assert "Quartz" in a["label"] and "USB 2-2" in b["label"]
        assert a["serialId"] and a["serialId"] != b["serialId"]
        data = draft(a)
        for change in (dict(gain="8"), dict(squelch=10), dict(mode="wfm"),
                       dict(acknowledgedMode="nfm")):
            assert desk.send("receive", data | change).status_code in (400, 403)
        for change in (dict(receiver=b["key"]), dict(gain="14.4"), dict(squelch=3)):
            decision = desk.send("receive", data).json["decision"]
            assert desk.send("receive", data | change, decision).status_code == 403
        decision = desk.send("receive", data).json["decision"]
        desk.radio.sticks = [STICKS[1]]
        assert desk.send("receive", data, decision).status_code == 409
        assert not desk.owner.owner_of("rtlsdr:alpha-local")
        desk.radio.sticks = [STICKS[1], ("beta-local", "Duplicate", "2-3 0bda:2838 rtl2832")]
        a, b = discovery_rows(desk)
        assert a["ambiguous"] and "TV driver" in b["hint"]
        assert desk.send("receive", draft(a)).status_code == 409
        desk.radio.sticks = list(STICKS)
        a, b = discovery_rows(desk)
        with patch.object(discovery, "_other_rtl_user", return_value=True):
            decision = desk.send("receive", draft(b)).json["decision"]
            refused = desk.send("receive", draft(b), decision)
            assert refused.status_code == 409 and "Another program" in refused.json["error"]
            assert not desk.owner.owner_of("rtlsdr:beta-local")
        assert not desk.radio.calls


@pytest.mark.parametrize("mode,hz,gain,level", [
    ("am", 118000000, "7.7", 0), ("nfm", 162550000, "14.4", 0), ("wfm", 99500000, "auto", 1),
])
def test_modes_gain_gate_and_release(mode, hz, gain, level):
    with desktop() as desk:
        a, b = discovery_rows(desk)
        device = a if mode == "am" else b
        data = draft(device, mode, hz, gain, 0 if mode == "wfm" else 5)
        run = desk.accept("receive", data)["runId"]
        assert desk.radio.ready.wait(5)
        target = dict(runId=run, decoder=False)
        argv, = desk.radio.calls
        assert argv[argv.index("-d") + 1] == ("alpha-local" if device == a else "beta-local")
        assert argv[argv.index("-M") + 1] == {"am": "am", "nfm": "fm", "wfm": "wbfm"}[mode]
        status = desk.send("follow", target).json["result"]
        assert status["gain"] == ("auto" if gain == "auto" else float(gain))
        assert not status["released"] and status["progress"] == "Receiving."
        pcm = desk.client.get(f"/api/sdr/listen/{run}/pcm?cursor=24000")
        assert pcm.status_code == 200 and pcm.data
        assert float(pcm.headers["X-Level"]) == level
        assert pcm.headers["X-Gate"] == str(level)
        assert any(pcm.data) == bool(level)
        change = dict(runId=run, squelch=0)
        if mode == "wfm":
            assert desk.send("gate", change).status_code == 409
        else:
            decision = desk.send("gate", change).json["decision"]
            assert desk.send("gate", change | dict(squelch=2), decision).status_code == 403
            desk.accept("gate", change)
            # The first frame may have been in flight when the threshold changed.
            for _ in range(2):
                desk.radio.ready.clear()
                assert desk.radio.ready.wait(2)
            assert desk.client.get(f"/api/sdr/listen/{run}/pcm").headers["X-Gate"] == "1"
        assert desk.send("halt", target).json["result"]["halted"]
        assert desk.send("follow", target).json["result"]["released"]
        assert not any(row["busy"] for row in discovery_rows(desk))


def test_superseded_retunes_do_not_reopen_old_frequencies():
    with desktop() as desk:
        run = desk.accept("receive", draft(discovery_rows(desk)[0]))["runId"]
        assert desk.radio.ready.wait(5)
        def tuned(hz):
            return dict(runId=run, freq_hz=hz, notice=NOTICE, acknowledgedHz=hz,
                        acknowledgedMode="am")

        old = tuned(119000000)
        decision = desk.send("retune", old).json["decision"]
        desk.accept("retune", tuned(120000000))
        desk.radio.opened.clear()
        desk.accept("retune", tuned(121500000))
        assert desk.send("retune", old, decision).status_code == 403
        assert desk.radio.opened.wait(5)
        assert [argv[argv.index("-f") + 1] for argv in desk.radio.calls] == ["118000000", "121500000"]
        target = dict(runId=run, decoder=False)
        assert desk.send("follow", target).json["result"]["freq_hz"] == 121500000


@pytest.mark.parametrize("hz,reason", [(100100000, "driver"), (100300000, "index changed"),
                                       (100500000, "audio stopped")])
def test_interrupted_stream_reports_cause(hz, reason):
    with desktop() as desk:
        run = desk.accept("receive", draft(discovery_rows(desk)[0], "wfm", hz, "auto", 0))["runId"]
        assert desk.radio.closed.wait(6)
        target = dict(runId=run, decoder=False)
        assert reason in desk.send("follow", target).json["result"]["progress"]
        assert desk.send("halt", target).status_code == 200
        assert not desk.owner.owner_of("rtlsdr:alpha-local")


def browser_session():
    with (TemporaryDirectory() as folder, patch.object(install, "config_dir", return_value=Path(folder)),
          redirect_stderr(StringIO()), desktop() as desk):
        assets = {path: desk.client.get(path).get_data(as_text=True)
                  for path in re.findall(r'"(/work/assets/[^"]+)"', desk.html)}
        print(json.dumps(dict(html=desk.html, assets=assets)), flush=True)
        for line in sys.stdin:
            data = json.loads(line)
            path = data["path"]
            pcm = re.fullmatch(r"/api/sdr/listen/[a-f0-9]{32}/pcm\?cursor=[0-9]+", path)
            assert path in (COMMANDS, INVOKE, "/api/work/describe?page=listen") or pcm
            if path == INVOKE:
                assert data["json"]["id"].startswith("listen.")
            reply = desk.client.open(**data)
            if pcm:
                response = dict(headers={k: v for k, v in reply.headers if k.startswith("X-")},
                                body=base64.b64encode(reply.data).decode())
            else:
                response = dict(json=reply.json)
            print(json.dumps(dict(status=reply.status_code, **response)), flush=True)


if __name__ == "__main__":
    browser_session()
