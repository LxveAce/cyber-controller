"""Run spectrum commands with the app's receiver leases and an in-memory USB source."""

import json
import re
import sys
import time
from contextlib import contextmanager, redirect_stderr
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core.field.sdr import Receiver
from src.core.sdr import calibration, discovery, programs, runner, spectrum
from src.core.sdr.owner import ReceiverOwner
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in
from tests.workspace.test_wire_input_state import blocked

HOME = "/work/scan/spectrum"
STICK = Receiver("rtlsdr:private-id", "rtlsdr", 0, "private-id", "USB", "", "Radio",
                 None, None, None, None)


@contextmanager
def desktop():
    with (
        patch("socket.socket.connect", blocked),
        patch("socket.getaddrinfo", blocked),
        patch("subprocess.Popen", blocked),
        patch("serial.Serial.open", blocked),
        patch.object(discovery, "list_receivers", return_value=[STICK]) as inventory,
        patch.object(discovery, "_other_rtl_user", return_value=False),
        patch.object(calibration, "applied_ppm", return_value=0),
        patch.object(programs, "find", return_value=SimpleNamespace(path="rtl_power")),
        patch.object(spectrum, "time", SimpleNamespace(monotonic=lambda: 0, time=time.time)),
        patch.object(runner, "run_program") as run,
        factory() as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        field = app.extensions["cc_field"]
        owner = field._services["receiver_owner"] = ReceiverOwner()
        client, headers = sign_in(app)
        html, boot, _ = bootstrap(client, HOME)
        assert "fixture" not in boot["capabilities"]
        snapshot = client.get(COMMANDS).json

        def post(action, data=None, decision=None, **changes):
            body = dict(id="spectrum." + action, request=data or {}, documentId=boot["documentId"],
                        revision=boot["revision"], registryRevision=snapshot["revision"])
            extra = {"X-Workspace-Decision": decision,
                     "X-Workspace-Confirm": "true"} if decision else {}
            return client.post(INVOKE, headers=headers | extra, json=body | changes)

        yield SimpleNamespace(post=post, run=run, owner=owner, client=client, headers=headers,
                              html=html, inventory=inventory, boot=boot, snapshot=snapshot)


def plan(desk):
    reply = desk.post("receivers")
    assert reply.status_code == 200, reply.json
    assert b"private-id" not in reply.data
    receiver, = reply.json["result"]["receivers"]
    return dict(receiver=receiver["key"], start_hz=88000000, stop_hz=108000000,
                bin_hz=100000, seconds=8)


def sample(on_bytes, should_cancel):
    on_bytes(b"date,time,88000000,88200000,100000,50,-32.5,-22.5\n")
    return runner.EndInfo(0, True, not should_cancel(), "", 0)


@pytest.mark.parametrize("stop", ["local", "remote", "all", None])
def test_sweep_uses_shared_receiver_and_saves_a_snapshot(tmp_path, stop):
    with patch.object(spectrum.install, "sdr_dir", return_value=tmp_path), desktop() as desk:
        other = desk.owner.claim("rtlsdr:else", "audio")
        data = plan(desk)

        def running(argv, *, on_bytes, should_cancel, **kwargs):
            assert argv[0] == "rtl_power"
            active = desk.post("live")
            assert b"private-id" not in active.data
            job, = active.json["result"]["operations"]
            assert job["id"] == desk.owner.owner_of(STICK.id)
            assert desk.post("halt", {"job": "audio"}).status_code == 409
            if stop == "all":
                desk.client.application.extensions["cc_field"].stop_all()
            elif stop:
                if stop == "remote":
                    desk.headers["X-Forwarded-For"] = "192.0.2.1"
                    assert desk.post("measure", data).status_code == 403
                reply = desk.post("halt", {"job": job["id"]}, revision=-1)
                assert reply.status_code == 200, reply.json
                assert reply.json["result"]["state"] == "stopping"
            assert should_cancel() == bool(stop)
            assert other.cancel.is_set() == (stop == "all")
            return sample(on_bytes, should_cancel)

        desk.run.side_effect = running
        review = desk.post("measure", data)
        assert review.status_code == 428, review.json
        desk.run.assert_not_called()
        reply = desk.post("measure", data, review.json["decision"])
        assert reply.status_code == 200, reply.json
        assert b"private-id" not in reply.data
        result = reply.json["result"]
        assert result["state"] == ("failed" if stop else "ended")
        assert result["peaks"][0]["power_db"] == -22.5
        assert desk.owner.owner_of(STICK.id) is None
        assert desk.post("live").json["result"]["operations"] == []
        saved = desk.post("library", {"cursor": 0})
        assert b"private-id" not in saved.data
        row, = saved.json["result"]["snapshots"]
        assert row["id"] == result["id"]
        assert result.pop("measured")
        assert desk.post("snapshot", {"id": row["id"]}).json["result"] == result
        assert desk.post("snapshot", {"id": "../outside"}).status_code == 404


def test_review_rechecks_session_csrf_revision_and_receiver():
    with desktop() as desk:
        data = plan(desk)
        assert desk.client.post(INVOKE, json={}).status_code == 403
        assert desk.post("measure", data, revision=-1).status_code == 409
        assert desk.post("measure", data, registryRevision="old").status_code == 409
        token = desk.post("measure", data).json["decision"]
        assert desk.post("measure", data | {"seconds": 4}, token).status_code == 403
        token = desk.post("measure", data).json["decision"]
        desk.inventory.return_value = []
        assert desk.post("receivers").json["result"]["receivers"] == []
        assert desk.post("measure", data, token).status_code == 409
        desk.run.assert_not_called()


def test_busy_receiver_and_missing_tool_keep_their_own_reasons():
    with desktop() as desk:
        data = plan(desk)
        claim = desk.owner.claim(STICK.id, "audio")
        assert desk.post("measure", data).json["error"] == "The receiver is in use."
        desk.owner.release(claim)
        token = desk.post("measure", data).json["decision"]
        with patch.object(programs, "find", return_value=None):
            reply = desk.post("measure", data, token)
        assert reply.json["error"] == "rtl_power is unavailable."
        assert desk.owner.owner_of(STICK.id) is None
        desk.run.assert_not_called()


def browser():
    with redirect_stderr(StringIO()), desktop() as desk:
        desk.inventory.side_effect = lambda: [] if desk.inventory.call_count == 1 else [STICK]
        assets = {path: desk.client.get(path).get_data(as_text=True)
                  for path in re.findall(r'"(/work/assets/[^"]+)"', desk.html)}
        print(json.dumps(dict(html=desk.html, assets=assets)), flush=True)

        def answer(line):
            message = json.loads(line)
            if message["path"] == COMMANDS:
                reply = desk.client.get(COMMANDS)
            else:
                headers = message["headers"]
                assert headers["x-csrf-token"] == desk.headers["X-CSRF-Token"]
                reply = desk.client.post(INVOKE, headers=headers, json=message["event"])
            print(json.dumps(dict(key=message["key"], status=reply.status_code,
                                  json=reply.json)), flush=True)

        def running(argv, *, on_bytes, should_cancel, **kwargs):
            if desk.run.call_count <= 2:
                while not should_cancel():
                    line = sys.stdin.readline()
                    if not line:
                        raise EOFError
                    answer(line)
            return sample(on_bytes, should_cancel)

        desk.run.side_effect = running
        for line in sys.stdin:
            answer(line)


if __name__ == "__main__":
    browser()
