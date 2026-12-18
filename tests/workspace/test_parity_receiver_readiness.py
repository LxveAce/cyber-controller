"""Readiness through the authenticated desktop command dispatcher."""

import json
import sys
from contextlib import contextmanager, redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from src.core.aircraft import service as aircraft
from src.core.aircraft.captures import CaptureLibrary
from src.core.field.sdr import DecoderJob, Receiver
from src.core.sdr import programs, service as sdr
from src.core.sdr.owner import ReceiverOwner
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

HOME = "/work/devices/receivers"
AIR = "/work/scan/aircraft"
JOBS = "/work/capture/decoders"
COMMAND = "receivers.readiness"
NOW = 1_800_000_000


def device(index):
    serial = f"private-{index}"
    return Receiver(id="rtlsdr:" + serial, kind="rtlsdr", serial=serial, product="RTL-SDR",
                    label=serial, index=index, tuner="", owner=None, ppm_applied=None,
                    ppm_pending=None, last_check=None)


@contextmanager
def desktop(root):
    devices = [device(0), device(1)]
    tools = {"readsb", "dump1090-fa", "rtl_433"}

    def find(name, configured=None):
        if name in tools:
            return programs.ProgramInfo(name, "private-path", "1")

    with (
        patch("socket.socket.connect", side_effect=AssertionError),
        patch("socket.getaddrinfo", side_effect=AssertionError),
        patch("subprocess.Popen", side_effect=AssertionError),
        patch("serial.Serial.open", side_effect=AssertionError),
        patch("serial.tools.list_ports.comports", side_effect=AssertionError),
        patch.object(sdr.discovery, "list_receivers", return_value=devices) as scan,
        patch.object(programs, "find", side_effect=find),
        patch.object(sdr.install, "sdr_dir", return_value=root),
        patch("src.ui.web.workspace.handlers.parity_receiver_readiness.time", return_value=NOW) as clock,
        factory() as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        field = app.extensions["cc_field"]
        owner = field._services["receiver_owner"] = ReceiverOwner()
        field._services["capture_library"] = CaptureLibrary(root)
        air = field._services["aircraft"] = aircraft.build(field)
        decoder = field._services["sdr"] = sdr.build(field)
        for row in devices:
            job = DecoderJob(id=f"decoder-{row.index}", decoder="rtl_433", receiver_id=row.id,
                             options={}, state="running", started_at=NOW - 20, ended_at=None,
                             end_words="", records=30 + row.index, dropped=row.index, program="rtl_433")
            decoder._jobs[job.id] = job
        claim = owner.claim(devices[1].id, "decoder-1")
        client, headers = sign_in(app)
        yield SimpleNamespace(app=app, client=client, headers=headers, air=air, owner=owner,
                              claim=claim, devices=devices, tools=tools, scan=scan, clock=clock)
        assert not air.running()


def event(desk):
    _, boot, _ = bootstrap(desk.client, HOME)
    registry = desk.client.get(COMMANDS).json
    command, = (c for c in registry["commands"] if c["id"] == COMMAND)
    assert command["dangerClass"] == ["READ"] and command["confirmation"] == "none"
    assert COMMAND not in registry["disabled"] and "fixture" not in boot["capabilities"]
    return dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                registryRevision=registry["revision"],
                request=dict(mode="refresh", receiver="", source="readsb", stamp=""))


def post(desk, command, status=200, **changes):
    data = command | {"request": command["request"] | changes}
    response = desk.client.post(INVOKE, json=data, headers=desk.headers)
    assert response.status_code == status, response.json
    assert b"private-" not in response.data
    if status == 200:
        return response.json["result"]


def test_tools_missing_receiver_lease_and_restart(tmp_path):
    with desktop(tmp_path) as desk:
        cmd = event(desk)
        first = post(desk, cmd)
        assert set(first["tools"]) == desk.tools
        free, held = [row["ref"] for row in first["receivers"]]
        ready = post(desk, cmd, mode="cached", receiver=free, source="dump1090")
        assert not ready["reason"] and ready["air"]["restarts"] == 0
        missing = post(desk, cmd, mode="cached", receiver=free, source="rtl_adsb")
        assert "Missing decoder" in missing["reason"]
        post(desk, cmd, 409, mode="review", receiver=free, source="rtl_adsb", stamp=missing["stamp"])
        busy = post(desk, cmd, mode="cached", receiver=held)
        assert "occupied" in busy["reason"] and busy["lease"]["owner"] == desk.claim.job_id
        assert busy["lease"]["records"] == 31 and desk.scan.call_count == 1
        desk.devices[:] = [device(1)]
        assert "receiver missing" in post(desk, cmd, receiver=free)["reason"]
        desk.owner.release(desk.claim)
        desk.owner.claim(device(1).id, "aircraft")
        for _ in range(2):
            desk.air._set_state("running", "readsb", device(1).id)
        active = post(desk, cmd, mode="cached", receiver=held)
        assert active["air"]["restarts"] == 1 and not active["reason"]
        assert "Restart required" in post(desk, cmd, receiver=held, source="dump1090")["reason"]
        desk.air._set_state("unconfirmed", "readsb")
        assert "still reserved" in post(desk, cmd, mode="cached", receiver=held)["reason"]
        desk.owner.cancel_all()
        assert "Stop requested" in post(desk, cmd, mode="cached", receiver=held)["reason"]


def test_review_refuses_changed_owner_selection_and_expired_inventory(tmp_path):
    with desktop(tmp_path) as desk:
        cmd = event(desk)
        first, second = post(desk, cmd)["receivers"]
        busy = post(desk, cmd, mode="cached", receiver=second["ref"])
        review = dict(mode="review", stamp=busy["stamp"], receiver=second["ref"])
        assert post(desk, cmd, **review)["lease"]["activity"] == "rtl_433"
        post(desk, cmd, 409, **(review | dict(receiver=first["ref"])))
        post(desk, cmd, 409, source="dump1090", **review)
        desk.clock.return_value += 60
        assert post(desk, cmd, mode="cached", receiver=second["ref"])["stale"]
        post(desk, cmd, 409, **review)
        desk.clock.return_value = NOW
        desk.owner.release(desk.claim)
        post(desk, cmd, 409, **review)
        assert desk.scan.call_count == 1 and desk.owner.owner_of(device(1).id) is None


def test_classification_access_and_expired_document_precede_discovery(tmp_path):
    with desktop(tmp_path) as desk:
        cmd = event(desk)
        assert desk.app.test_client().post(INVOKE, json=cmd).status_code == 401
        assert desk.client.post(INVOKE, json=cmd).status_code == 403
        headers = desk.headers | {"Forwarded": "for=192.0.2.1"}
        assert desk.client.post(INVOKE, json=cmd, headers=headers).status_code == 403
        for request in (dict(source="unknown"), dict(receiver=device(0).id), dict(mode="start")):
            post(desk, cmd, 403, **request)
        post(desk, cmd, 409, mode="cached")
        for _ in range(4):
            bootstrap(desk.client)
        post(desk, cmd, 409)
        desk.scan.assert_not_called()


def browser_session(desk):
    for line in sys.stdin:
        message = json.loads(line)
        path = message["path"]
        headers = message["headers"]
        if path == INVOKE:
            body = message["body"]
            assert json.loads(body)["id"] == COMMAND
            change = message.get("change")
            if change == "release":
                desk.owner.release(desk.claim)
            elif change == "switch":
                desk.owner.release(desk.claim)
                desk.claim = desk.owner.claim(device(0).id, "decoder-0")
            elif change == "unplug":
                desk.devices[:] = [device(1)]
            elif change == "restart":
                desk.owner.release(desk.claim)
                desk.claim = desk.owner.claim(device(1).id, "aircraft")
                desk.air._set_state("running", "readsb", device(1).id)
                desk.air._set_state("running", "readsb", device(1).id)
            elif change == "expire":
                desk.clock.return_value += 61
            response = desk.client.post(path, data=body, headers=headers)
            assert b"private-" not in response.data
        else:
            assert path in (HOME, AIR, JOBS, COMMANDS) or path.startswith("/work/assets/")
            response = desk.client.get(path, headers=headers)
        with response:
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)


if __name__ == "__main__":
    with redirect_stderr(StringIO()), TemporaryDirectory() as folder, desktop(Path(folder)) as desk:
        browser_session(desk)
