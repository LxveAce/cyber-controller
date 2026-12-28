"""Exercise the workspace and radio engines with two offline receiver processes."""

import base64
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stderr
from functools import partial
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core import install, tool_process
from src.core.field.sdr import Receiver
from src.core.sdr import discovery, programs, runner, spectrum
from src.core.sdr.audio import ListenService
from src.core.sdr.owner import ReceiverOwner
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in
from tests.workspace.test_wire_input_state import blocked
from tests.workspace.test_wire_listen_live import acknowledged

LISTEN = "/work/capture/listen"
SPECTRUM = "/work/scan/spectrum"
RTL = Receiver("rtlsdr:radio-a", "rtlsdr", 0, "radio-a", "RTL", "", "Radio A",
               None, None, None, None)
HACK = Receiver("hackrf:" + "ab" * 16, "hackrf", None, "ab" * 16, "HackRF", "", "Radio B",
                None, None, None, None)
POWER = {
    "rtl_power": b"date,time,99000000,99200000,100000,32,-48,-27.5\n",
    "hackrf_sweep": b"date,time,104000000,104500000,250000,32,-15.5,-53\n",
}


class RadioProcess:
    """The runner sees nonblocking output, EOF and process termination."""

    def __init__(self, argv, held):
        self.argv = argv
        self.process = self
        self.output = self.read
        self.error = lambda: b""
        self.held = held
        self.sent = False
        self.terminated = False
        self.closed = False

    def read(self):
        if self.sent:
            if self.argv[0] == "rtl_fm":
                self.sent = False
            if self.held:
                raise BlockingIOError
            return b""
        self.sent = True
        if self.argv[0] == "rtl_fm":
            return b"\x00\x10\x00\x08" * 240
        return POWER[self.argv[0]]

    @staticmethod
    def chunk(output):
        try:
            return output()
        except BlockingIOError:
            return None

    def gone(self):
        return self.terminated or (self.sent and not self.held)

    def poll(self):
        return 0 if self.gone() else None

    def end(self):
        self.terminated = True
        return True

    def close(self):
        self.closed = True


@contextmanager
def desktop(home):
    held = {"rtl_fm", "rtl_power"}
    opened = []
    ready = {name: Event() for name in (*POWER, "rtl_fm")}

    def start_tree(argv, cwd, *, split):
        assert split and argv[0] in ready
        process = RadioProcess(argv, argv[0] in held)
        opened.append(process)
        ready[argv[0]].set()
        return process

    with (
        patch("socket.socket.connect", blocked),
        patch("socket.getaddrinfo", blocked),
        patch("subprocess.Popen", blocked),
        patch("serial.Serial.open", blocked),
        patch.object(discovery, "list_receivers", return_value=[RTL, HACK]),
        patch.object(discovery, "_other_rtl_user", return_value=False),
        patch.object(programs, "find", lambda name: programs.ProgramInfo(name, name, "1")),
        patch.object(tool_process, "bytes_from", RadioProcess.chunk),
        patch.object(runner, "run_program", partial(runner.run_program, start_tree=start_tree)),
        redirect_stderr(StringIO()),
        factory() as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        field = app.extensions["cc_field"]
        owner = field._services["receiver_owner"] = ReceiverOwner()
        audio = field._services["listen"] = ListenService(owner, field)
        client, headers = sign_in(app)
        html, boot, _ = bootstrap(client, home)
        assert "fixture" not in boot["capabilities"]
        revision = client.get(COMMANDS).json["revision"]

        def send(command, data=None, decision=None, expected=200):
            event = dict(id=command, request=data or {}, documentId=boot["documentId"],
                         revision=boot["revision"], registryRevision=revision)
            review = {"X-Workspace-Decision": decision,
                      "X-Workspace-Confirm": "true"} if decision else {}
            reply = client.post(INVOKE, json=event, headers=headers | review)
            assert reply.status_code == expected, reply.json
            if expected == 428:
                return reply.json["decision"]
            if expected != 200:
                assert reply.json["refused"]
                return reply.json["error"]
            return reply.json["result"]

        yield SimpleNamespace(client=client, html=html, owner=owner, audio=audio, send=send,
                              opened=opened, held=held, ready=ready)
        assert not audio.running()
        assert all(owner.owner_of(device.id) is None for device in (RTL, HACK))
        assert all(process.gone() and process.closed for process in opened)
        assert client.get("/api/sdr/state").json["operations"] == []


@pytest.mark.parametrize("command,options", [
    ("listen.start", {}), ("listen.receive", {"gain": "auto", "squelch": 2}),
])
def test_audio_notice_and_review_are_request_specific(command, options):
    with desktop(LISTEN) as desk:
        radio, = desk.send("listen.discover")["receivers"]
        data = dict(receiver=radio["key"], freq_hz=99_100_000, mode="am", **options)
        data |= acknowledged(99_100_000, "am")
        refused = desk.send(command, data | {"notice": ""}, expected=403)
        assert "listening and recording notice" in refused
        for change in ({"notice": ""}, {"mode": "nfm"}, {"freq_hz": 99_200_000}):
            token = desk.send(command, data, expected=428)
            desk.send(command, data | change, token, 403)
        token = desk.send(command, data, expected=428)
        claim = desk.owner.claim(RTL.id, "other")
        assert "in use" in desk.send(command, data, token, 409)
        assert desk.owner.owner_of(RTL.id) == claim.job_id and not claim.cancel.is_set()
        desk.owner.release(claim)
        desk.send(command, data, token, 403)
        assert not desk.opened and not desk.audio.running()

        token = desk.send(command, data, expected=428)
        run = desk.send(command, data, token)["runId"]
        assert desk.ready["rtl_fm"].wait(3)
        process, = desk.opened
        assert process.argv[:7] == ["rtl_fm", "-d", RTL.serial, "-f", "99100000", "-M", "am"]
        assert desk.owner.owner_of(RTL.id) == run
        target = dict(runId=run, decoder=False)
        assert desk.send("listen.halt", target)["halted"]
        assert desk.send("listen.follow", target)["released"]
        assert process.terminated and process.closed
        desk.send(command, data, token, 403)
        desk.send(command, data | {"notice": ""}, expected=403)
        assert desk.opened == [process]


@pytest.fixture
def sweeps(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "sdr_dir", lambda: tmp_path)
    with desktop(SPECTRUM) as desk:
        rtl, hack = desk.send("spectrum.receivers")["receivers"]
        assert rtl["key"].startswith("RTL-SDR ") and hack["key"].startswith("HackRF ")
        desk.rtl = dict(receiver=rtl["key"], start_hz=99_000_000, stop_hz=100_000_000,
                        bin_hz=100_000, seconds=8)
        desk.hack = dict(receiver=hack["key"], start_hz=104_000_000, stop_hz=106_000_000,
                         bin_hz=250_000, seconds=8)
        yield desk


def test_sweep_rechecks_band_receiver_and_owner_before_open(sweeps):
    desk = sweeps
    for change in ({"seconds": 0}, {"seconds": 9}, {"stop_hz": 145_000_000}):
        desk.send("spectrum.measure", desk.hack | change, expected=400)
    for change in ({"receiver": desk.rtl["receiver"]}, {"start_hz": 103_000_000}):
        token = desk.send("spectrum.measure", desk.hack, expected=428)
        desk.send("spectrum.measure", desk.hack | change, token, 403)
    token = desk.send("spectrum.measure", desk.hack, expected=428)
    claim = desk.owner.claim(HACK.id, "other")
    assert "in use" in desk.send("spectrum.measure", desk.hack, token, 409)
    assert desk.owner.owner_of(HACK.id) == claim.job_id and not claim.cancel.is_set()
    desk.owner.release(claim)
    desk.send("spectrum.measure", desk.hack, token, 403)
    assert not desk.opened
    assert desk.send("spectrum.live")["operations"] == []
    assert desk.send("spectrum.library", {"cursor": 0})["snapshots"] == []


def test_halt_only_the_selected_sweep(sweeps):
    desk = sweeps
    desk.held.add("hackrf_sweep")
    with ThreadPoolExecutor(2) as pool:
        def begin(plan, program):
            token = desk.send("spectrum.measure", plan, expected=428)
            result = pool.submit(desk.send, "spectrum.measure", plan, token)
            assert desk.ready[program].wait(3)
            return result

        rtl = begin(desk.rtl, "rtl_power")
        hack = begin(desk.hack, "hackrf_sweep")
        jobs = {op["receiver"]: op["id"] for op in desk.send("spectrum.live")["operations"]}
        first, second = desk.owner.owner_of(RTL.id), desk.owner.owner_of(HACK.id)
        assert jobs == {desk.rtl["receiver"]: first, desk.hack["receiver"]: second}
        assert first != second
        assert desk.send("spectrum.halt", {"job": second})["state"] == "stopping"
        ended = hack.result(timeout=3)
        assert ended["id"] == second and ended["state"] == "failed"
        assert desk.owner.owner_of(HACK.id) is None
        desk.send("spectrum.halt", {"job": second}, expected=409)
        assert desk.send("spectrum.live")["operations"] == [
            {"id": first, "receiver": desk.rtl["receiver"]}]
        assert not rtl.done() and desk.owner.owner_of(RTL.id) == first
        desk.send("spectrum.halt", {"job": first})
        assert rtl.result(timeout=3)["state"] == "failed"
    assert all(process.terminated for process in desk.opened)
    assert all(spectrum.load(job).state == "failed" for job in (first, second))


def test_sweep_deadline_and_reuse(sweeps):
    desk = sweeps
    plan = desk.rtl | {"seconds": 1}
    token = desk.send("spectrum.measure", plan, expected=428)
    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(desk.send, "spectrum.measure", plan, token)
        assert result.result(timeout=4)["state"] == "failed"
    expired, = desk.opened
    assert expired.terminated and expired.closed
    assert desk.owner.owner_of(RTL.id) is None
    desk.held.clear()
    for data, program, serial, band, peak in (
        (desk.rtl, "rtl_power", RTL.serial, "99000000:100000000:100000", 99_150_000),
        (desk.hack, "hackrf_sweep", HACK.serial, "104:106", 104_125_000),
    ):
        token = desk.send("spectrum.measure", data, expected=428)
        snapshot = desk.send("spectrum.measure", data, token)
        argv = desk.opened[-1].argv
        assert argv[:5] == [program, "-d", serial, "-f", band] and "-1" in argv
        if program == "hackrf_sweep":
            assert argv[5:7] == ["-w", "250000"]
        assert snapshot["state"] == "ended" and snapshot["receiver"] == data["receiver"]
        assert snapshot["peaks"][0]["freq_hz"] == peak
        assert spectrum.load(snapshot["id"]).state == "ended"


def browser(home):
    assert home in (LISTEN, SPECTRUM)
    with (
        TemporaryDirectory() as folder,
        patch.object(install, "sdr_dir", return_value=Path(folder)),
        desktop(home) as desk,
        ThreadPoolExecutor(1) as sweep,
    ):
        assets = {path: desk.client.get(path).get_data(as_text=True)
                  for path in re.findall(r'"(/work/assets/[^"]+)"', desk.html)}
        print(json.dumps(dict(html=desk.html, assets=assets)), flush=True)
        output = Lock()

        def answer(message):
            path = message["path"]
            if path == INVOKE:
                assert message["event"]["id"].startswith(("listen.", "spectrum."))
                reply = desk.client.post(path, headers=message["headers"], json=message["event"])
            elif path in (COMMANDS, "/api/work/describe?page=listen"):
                reply = desk.client.get(path)
            else:
                assert re.fullmatch(r"/api/sdr/listen/[a-f0-9]{32}/pcm\?cursor=\d+", path)
                reply = desk.client.get(path)
            if reply.is_json:
                result = dict(status=reply.status_code, json=reply.json)
            else:
                result = dict(status=reply.status_code, pcm=base64.b64encode(reply.data).decode(),
                              headers={k: v for k, v in reply.headers if k.startswith("X-")})
            with output:
                print(json.dumps(dict(key=message["key"], **result)), flush=True)

        other = None
        for line in sys.stdin:
            message = json.loads(line)
            if "claim" in message:
                if message["claim"]:
                    other = desk.owner.claim(RTL.id, "other")
                else:
                    assert desk.owner.owner_of(RTL.id) == other.job_id
                    assert not other.cancel.is_set() and not desk.opened
                    desk.owner.release(other)
                print(json.dumps(dict(key=message["key"])), flush=True)
            elif (message.get("event", {}).get("id") == "spectrum.measure"
                  and "x-workspace-decision" in message["headers"]):
                # The command waits for the sweep. Live status and stop must still get through.
                sweep.submit(answer, message)
            else:
                answer(message)


if __name__ == "__main__":
    browser(sys.argv[1])
