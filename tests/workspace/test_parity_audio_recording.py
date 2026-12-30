"""Exercise the recording commands through the desktop with a synthetic PCM source."""

import base64
import json
import re
import sys
from contextlib import contextmanager, redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core import install
from src.core.field import files
from src.core.sdr import calibration, discovery, programs, recordings, runner
from src.core.sdr.audio import ListenService
from src.core.sdr.owner import ReceiverOwner
from tests.workspace.recording import save_wait, unbroken_audio, wait_for_writer
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in
from tests.workspace.test_wire_listen_live import HOME, RTL, acknowledged, start

BEGIN = "listen.beginAudio"
END = "listen.finishAudio"
LIST = "listen.audioFiles"
REMOVE = "listen.removeAudio"
UNDO = "listen.restoreAudio"
PCM = b"\x10\x00\xf0\xff" * 240


class Stream:
    def __init__(self):
        self.ready = Event()
        self.eof = Event()

    def play(self, argv, *, on_line, on_bytes, should_cancel):
        assert argv[0] == "rtl_fm"
        self.feed = on_bytes
        self.feed(PCM)
        self.ready.set()
        self.eof.wait()
        return runner.EndInfo(0, True, True, "", 0)

    def end(self):
        self.eof.set()
        self.session.thread.join()


@contextmanager
def desktop(folder, *, held=False):
    stream = Stream()
    with (
        save_wait(held=held),
        unbroken_audio() as clock,
        patch.object(install, "sdr_dir", return_value=folder),
        patch.object(discovery, "list_receivers", return_value=[RTL]),
        patch.object(calibration, "applied_ppm", return_value=0),
        patch.object(programs, "find", side_effect=lambda name: SimpleNamespace(path=name)),
        patch.object(runner, "run_program", stream.play),
        patch("subprocess.Popen", side_effect=AssertionError),
        patch("socket.socket.connect", side_effect=AssertionError),
        patch("serial.Serial.open", side_effect=AssertionError),
        redirect_stderr(StringIO()),
        factory() as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        field = app.extensions["cc_field"]
        owner = field._services["receiver_owner"] = ReceiverOwner()
        audio = field._services["listen"] = ListenService(owner, field)
        client, headers = sign_in(app)
        html, boot, _ = bootstrap(client, HOME)
        registry = client.get(COMMANDS).json
        assert "fixture" not in boot["capabilities"]
        assert {BEGIN, END, LIST, REMOVE, UNDO} <= {c["id"] for c in registry["commands"]}

        def dispatch(**message):
            event = message["json"]
            command = event["id"]
            if command == BEGIN and stream.ready.is_set() and not stream.eof.is_set():
                stream.feed(PCM)
            reply = client.open(**message)
            if reply.status_code == 200 and command == "listen.start":
                assert stream.ready.wait(10)
                stream.session = audio._get(reply.json["result"]["runId"])
            if reply.status_code == 200 and command == BEGIN:
                stream.feed(PCM)
            return reply

        def send(command, data=None, decision=None, **changes):
            event = dict(id=command, request=data or {}, documentId=boot["documentId"],
                         registryRevision=registry["revision"], revision=boot["revision"])
            extra = {"X-Workspace-Decision": decision, "X-Workspace-Confirm": "true"
                     } if decision else {}
            return dispatch(path=INVOKE, method="POST", json=event | changes,
                            headers=headers | extra)

        try:
            yield SimpleNamespace(**locals())
        finally:
            stream.eof.set()
            audio.close()


def approved(desk, command, request):
    review = desk.send(command, request)
    assert review.status_code == 428, review.json
    assert request["runId"] in review.json["consequences"]
    reply = desk.send(command, request, review.json["decision"])
    assert reply.status_code == 200, reply.json
    return reply.json["result"]


def target(row):
    return {key: row[key] for key in ("runId", "record")}


def begin(desk, hz=99500000):
    run = start(desk, hz=hz)
    row, = approved(desk, BEGIN, dict(runId=run, freq_hz=hz) | acknowledged(hz, "wfm"))["rows"]
    assert row["state"] == "recording" and row["runId"] == run
    return target(row)


def finish(desk, request):
    writer = desk.stream.session.writer
    row, = desk.send(END, request).json["result"]["rows"]
    if row["state"] == "finishing":
        wait_for_writer(writer)
        row, = desk.send(LIST, {"runId": request["runId"]}).json["result"]["rows"]
    assert row["state"] == "closed" and target(row) == request
    status = desk.audio.status(request["runId"])
    assert not status["recording"] and not status["finishing"]
    return row


def test_early_eof_stays_partial_and_active_removal_is_refused(tmp_path):
    with desktop(tmp_path) as desk:
        request = begin(desk)
        assert desk.send(REMOVE, request).status_code == 409
        assert desk.send(END, request | {"record": "0" * 32}).status_code == 409
        assert desk.audio.status(request["runId"])["recording"]
        desk.stream.feed(PCM * 2)
        desk.stream.end()
        row, = desk.send(LIST, {"runId": request["runId"]}).json["result"]["rows"]
        assert row["state"] == "partial" and target(row) == request
        assert row["bytes"] == 44 + 3 * len(PCM)
        assert recordings.list()[0]["name"] == row["name"]
        assert desk.send(REMOVE, request).status_code == 409
    with desktop(tmp_path) as reopened:
        assert reopened.send(LIST, {"runId": ""}).json["result"]["rows"] == [row]


@pytest.mark.parametrize("hz", [99500000, 100100000])
def test_closed_file_review_and_exact_restore_after_reopen(tmp_path, hz):
    with desktop(tmp_path) as desk:
        request = begin(desk, hz)
        row = finish(desk, request)
        path = tmp_path / "recordings" / row["name"]
        original = path.read_bytes()
        assert len(original) == 44 + len(PCM) and any(original[44:])
        assert desk.send(END, request).status_code == 409
        assert desk.send(REMOVE, request | {"runId": "1" * 32}).status_code == 409
        review = desk.send(REMOVE, request)
        assert row["name"] in review.json["consequences"] and path.read_bytes() == original
        assert desk.send(REMOVE, request, review.json["decision"], revision=-1).status_code == 409
        assert path.read_bytes() == original
        held, = approved(desk, REMOVE, request)["rows"]
        assert held["state"] == "removed" and not path.exists() and recordings.list() == []
        assert desk.send(REMOVE, request).status_code == 409
    with desktop(tmp_path) as reopened:
        restored, = approved(reopened, UNDO, request)["rows"]
        assert restored == row and path.read_bytes() == original
        assert reopened.send(UNDO, request).status_code == 409


def test_changed_audio_and_occupied_name_refuse_confirmation(tmp_path):
    with desktop(tmp_path) as desk:
        request = begin(desk)
        row = finish(desk, request)
        path = tmp_path / "recordings" / row["name"]
        original = path.read_bytes()
        decision = desk.send(REMOVE, request).json["decision"]
        changed = original[:-2] + b"xx"
        path.write_bytes(changed)
        assert desk.send(REMOVE, request, decision).status_code == 409
        assert path.read_bytes() == changed
        path.write_bytes(original)
        approved(desk, REMOVE, request)
        decision = desk.send(UNDO, request).json["decision"]
        path.write_bytes(b"another recording")
        assert desk.send(UNDO, request, decision).status_code == 409
        assert path.read_bytes() == b"another recording"
        assert next(tmp_path.rglob(request["record"] + ".wav")).read_bytes() == original


def test_stale_session_and_access_refuse_before_start(tmp_path):
    with desktop(tmp_path) as desk:
        run = start(desk)
        data = dict(runId=run, freq_hz=99500000) | acknowledged(99500000, "wfm")
        assert desk.send(BEGIN, data | {"freq_hz": 99500001}).status_code == 409
        assert desk.send(LIST, {"runId": "unknown"}).status_code == 409
        assert desk.send(LIST, {"runId": run}, documentId="gone").status_code == 409
        decision = desk.send(BEGIN, data).json["decision"]
        desk.stream.end()
        assert desk.send(BEGIN, data, decision).status_code == 409
        desk.field.local_only = False
        assert desk.send(LIST, {"runId": ""}).status_code == 403
        assert not (tmp_path / "recordings").exists()


def browser():
    with TemporaryDirectory() as folder, desktop(Path(folder), held=True) as desk:
        assets = {path: desk.client.get(path).get_data(as_text=True)
                  for path in re.findall(r'"(/work/assets/[^"]+)"', desk.html)}
        print(json.dumps(dict(html=desk.html, assets=assets)), flush=True)
        release = Event()
        release.set()
        promote = files.promote

        def delayed(part, final):
            assert release.wait(30)
            promote(part, final)

        with patch.object(files, "promote", delayed), patch("src.core.sdr.audio._STOP_WAIT", 0.3):
            try:
                serve(desk, release)
            finally:
                release.set()


def serve(desk, release):
    for line in sys.stdin:
        message = json.loads(line)
        if "input" in message:
            if message["input"] == "eof":
                desk.stream.end()
            elif message["input"] == "hold":
                writer = desk.stream.session.writer
                release.clear()
            elif message["input"] == "release":
                release.set()
                wait_for_writer(writer)
                if desk.stream.session.claim.cancel.is_set():
                    desk.stream.session.thread.join(5)
                    assert not desk.stream.session.thread.is_alive()
            elif message["input"] == "saving":
                writer = desk.stream.session.writer
                release.clear()
                writer.request_close()
            elif message["input"] == "all":
                desk.field.ask_to_stop()
                assert desk.stream.session.claim.cancel.wait(5)
            elif message["input"] == "lost":
                desk.stream.session.stream.failure = "Receiver unavailable."
                desk.stream.eof.set()
                assert desk.stream.session.claim.cancel.wait(5)
            elif message["input"] == "prompt":
                # Model completion before the deadline even on a busy disk.
                done = desk.stream.session.writer.done
                wait = done.wait
                done.wait = lambda timeout=None: wait(30 if timeout == 0.3 else timeout)
            elif message["input"] == "fresh":
                session = desk.stream.session
                session.receive(session.stream, PCM)
            elif message["input"] == "retune":
                desk.audio.tune(desk.stream.session.claim.job_id, message["hz"])
            else:
                assert message["input"] == "samples"
                desk.stream.feed(PCM * 2)
            result = {}
        elif message["path"] == INVOKE:
            assert message["json"]["id"].startswith("listen.")
            reply = desk.dispatch(**message)
            if message["json"]["id"] == "listen.start" and reply.status_code == 200:
                cancel = desk.stream.session.claim.cancel
                signal = cancel.set

                def stop():
                    signal()
                    desk.stream.eof.set()

                cancel.set = stop
            result = dict(status=reply.status_code, json=reply.json)
        elif message["path"] in (COMMANDS, "/api/work/describe?page=listen"):
            result = dict(json=desk.client.get(message["path"], headers=message.get("headers", {})).json)
        else:
            assert re.fullmatch(r"/api/sdr/listen/[a-f0-9]{32}/pcm\?cursor=\d+",
                                message["path"])
            reply = desk.client.get(message["path"])
            result = dict(status=reply.status_code, pcm=base64.b64encode(reply.data).decode(),
                          headers={"X-Next-Cursor": reply.headers.get("X-Next-Cursor", "0")})
        print(json.dumps(result), flush=True)


if __name__ == "__main__":
    browser()
