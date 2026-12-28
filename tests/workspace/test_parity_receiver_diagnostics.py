"""Replay receiver output through the desktop routes and the workspace decision service."""

import json
import os
import sys
from contextlib import contextmanager, redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from src.config import settings
from src.core import tool_process
from src.core.field.sdr import Receiver
from src.core.sdr import calibration, discovery, programs, runner
from src.core.sdr.owner import ReceiverOwner
from src.core.storage import paths
from tests.workspace.bench import Bench
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/devices/receivers"
READ = "receivers.diagnostics"
REPLACE = READ + ".replace"
RESET = READ + ".reset"
STICKS = [
    Receiver("rtlsdr:" + serial, "rtlsdr", index, serial, "RTL", "", "", None, None, None, None)
    for index, serial in enumerate(("private-alpha", "private-beta"))
]


def forbidden(*args, **kwargs):
    raise AssertionError("Unexpected device, program or network access")


@contextmanager
def desktop(folder):
    with (
        patch.dict(os.environ, CC_DATA_DIR=str(folder)),
        patch("socket.socket.connect", forbidden),
        patch("subprocess.Popen", forbidden),
        patch("serial.Serial.open", forbidden),
        patch("serial.tools.list_ports.comports", forbidden),
        patch.object(discovery, "list_receivers", forbidden),
        redirect_stderr(StringIO()),
        factory() as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        app.extensions["cc_field"]._services["receiver_owner"] = ReceiverOwner()
        client, headers = sign_in(app)

        def replay(index, ppm, *, serial=None, samples=6):
            stick = STICKS[index]
            line = f"  {index}: Realtek, RTL, SN: {serial or stick.serial}\n"
            output = tool_process.CaptureResult(
                tool_process.TIMED_OUT, "reading samples\n", line, True
            )

            def measure(argv, *, on_line, on_bytes, should_cancel):
                assert argv[2] == str(index) and not should_cancel()
                on_line(line)
                reading = f"real sample rate: 2048000 current PPM: 0 cumulative PPM: {ppm}\n"
                on_bytes(reading.encode() * samples)
                return runner.EndInfo(0, True, True, "", 0)

            program = programs.ProgramInfo("rtl_test", "rtl_test", "help")
            with (
                patch.object(discovery, "list_receivers", return_value=STICKS),
                patch.object(discovery, "_other_rtl_user", return_value=False),
                patch.object(programs, "find", return_value=program),
                patch.object(tool_process, "capture", return_value=output),
                patch.object(runner, "run_program", measure),
            ):
                for verb in ("check", "calibrate"):
                    result = client.post(f"/api/sdr/receivers/{stick.id}/{verb}", headers=headers)
                    assert result.status_code == 200, result.json

        yield client, headers, replay


@pytest.fixture
def desk(tmp_path):
    with desktop(tmp_path) as (client, headers, replay):
        boot = bootstrap(client, PAGE)[1]
        revision = client.get(COMMANDS).json["revision"]

        def send(command=READ, data=None, decision=None):
            event = dict(id=command, request=data if data is not None else {"receiver": ""},
                         documentId=boot["documentId"], revision=boot["revision"],
                         registryRevision=revision)
            confirm = {"X-Workspace-Decision": decision,
                       "X-Workspace-Confirm": "true"} if decision else {}
            reply = client.post(INVOKE, json=event, headers=headers | confirm)
            assert b"private-" not in reply.data
            return reply

        yield send, replay


def read(send, key=""):
    response = send(READ, {"receiver": key})
    assert response.status_code == 200, response.json
    return response.json["result"]


def action(row, reset=False):
    return dict(receiver=row["receiver"], report=row["report"], current=row["current"],
                ppm=0 if reset else row["estimate"])


def review(send, command, data):
    response = send(command, data)
    assert response.status_code == 428, response.json
    assert data["receiver"] in response.json["consequences"]
    assert f"{data['ppm']} ppm" in response.json["consequences"]
    return response.json["decision"]


def test_review_replace_and_reset_are_per_receiver(desk):
    send, replay = desk
    assert read(send)["receivers"] == []
    replay(0, -13)
    replay(1, 21)
    first, other = read(send)["receivers"]
    row = read(send, first)
    assert row["check"]["ok"] and row["readings"] == 6 and row["estimate"] == -13
    change = action(row)
    decision = review(send, REPLACE, change)
    assert read(send, first)["current"] == 0
    assert send(REPLACE, change, decision).json["result"]["current"] == -13
    assert send(REPLACE, change, decision).status_code in (403, 409)
    second = action(read(send, other))
    assert send(REPLACE, second, review(send, REPLACE, second)).status_code == 200
    reset = action(read(send, first), reset=True)
    assert send(RESET, reset, review(send, RESET, reset)).status_code == 200
    assert [calibration.applied_ppm(s.id) for s in STICKS] == [0, 21]
    stored = json.loads(paths.file("settings").read_text())["sdr"]["receivers"]
    assert [stored[s.id]["ppm_applied"] for s in STICKS] == [0, 21]


@pytest.mark.parametrize("command", [REPLACE, RESET])
def test_superseded_or_cross_receiver_report_cannot_change_either_value(desk, command):
    send, replay = desk
    saved = {stick.id: {"ppm_applied": 4} for stick in STICKS}
    settings.patch_settings({"sdr": {"receivers": saved}})
    for index in range(len(STICKS)):
        replay(index, -8)
    first, second = read(send)["receivers"]
    data = action(read(send, first), reset=command == RESET)
    decision = review(send, command, data)
    assert send(command, data | {"receiver": second}).status_code == 409
    assert send(command, data | {"ppm": 12}).status_code == 409
    replay(0, -8)
    assert send(command, data, decision).status_code == 409
    assert send(command, data).status_code == 409
    assert [calibration.applied_ppm(s.id) for s in STICKS] == [4, 4]


def test_stop_all_after_claim_prevents_confirmed_write(tmp_path):
    with desktop(tmp_path) as (client, _, replay):
        replay(0, 12)
        bench = Bench(client, "receivers")
        key, = bench.send(READ, receiver="").result["receivers"]
        change = action(bench.send(READ, receiver=key).result)
        field = client.application.extensions["cc_field"]
        owner = field.service("receiver_owner")
        claim = owner.claim

        def stop_after_claim(*args, **kwargs):
            held = claim(*args, **kwargs)
            field.ask_to_stop()
            return held

        with patch.object(owner, "claim", stop_after_claim), patch.object(field, "audit") as audit:
            reply = bench.send(REPLACE, **change)
        assert reply.review and reply.status == 409 and "STOP ALL" in reply.reason
        assert not owner.leases() and calibration.applied_ppm(STICKS[0].id) == 0
        assert all(c.args != ("sdr_correction",) for c in audit.call_args_list)
        assert bench.send(READ, receiver=key).result["estimate"] == 12


def test_expired_estimate_and_changed_settings_void_review(desk):
    send, replay = desk
    clock = "src.ui.web.workspace.handlers.parity_receiver_diagnostics.monotonic"
    with patch(clock, return_value=10) as now:
        replay(0, 9)
        key, = read(send)["receivers"]
        now.return_value += 299
        row = read(send, key)
        assert row["age"] == 299
        data = action(row)
        decision = review(send, REPLACE, data)
        now.return_value += 1
        assert send(REPLACE, data, decision).status_code == 409
        assert "stale" in read(send, key)["reason"].lower()
        assert calibration.applied_ppm(STICKS[0].id) == 0
    replay(0, 20)
    data = action(read(send, key))
    decision = review(send, REPLACE, data)
    calibration.apply(STICKS[0].id, 7)
    assert send(REPLACE, data, decision).status_code == 409
    assert calibration.applied_ppm(STICKS[0].id) == 7


def test_failed_check_and_short_measurement_are_for_review_only(desk):
    send, replay = desk
    replay(0, -5, serial=STICKS[1].serial)
    key, = read(send)["receivers"]
    row = read(send, key)
    assert not row["check"]["ok"] and row["reason"]
    replay(0, -5, samples=2)
    row = read(send, key)
    assert row["readings"] == 2 and row["reason"]
    assert send(REPLACE, action(row) | {"ppm": -5}).status_code == 409
    assert calibration.applied_ppm(STICKS[0].id) == 0


def test_saved_correction_can_be_reset_without_a_new_measurement(desk):
    send, _ = desk
    identity = STICKS[0].id
    settings.patch_settings({"sdr": {"receivers": {identity: {"ppm_applied": 5, "gain": 7}}}})
    key, = read(send)["receivers"]
    row = read(send, key)
    assert row["estimate"] is None and row["current"] == 5
    assert send(READ, {"receiver": "unknown"}).status_code == 409
    reset = action(row, reset=True)
    assert send(RESET, reset, review(send, RESET, reset)).status_code == 200
    assert settings.load_settings()["sdr"]["receivers"][identity] == {"ppm_applied": 0, "gain": 7}


def test_temporary_correction_is_identified_on_readback(desk):
    send, replay = desk
    calibration.apply(STICKS[1].id, -7)
    replay(0, 12)
    key, other = read(send)["receivers"]
    assert read(send, other)["current"] == -7
    data = action(read(send, key))
    decision = review(send, REPLACE, data)
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        result = send(REPLACE, data, decision).json["result"]
        assert result["run_only"] and result["current"] == 12
        assert calibration.applied_ppm(STICKS[1].id) == -7
    assert read(send, key)["run_only"] and calibration.applied_ppm(STICKS[0].id) == 12
    assert read(send, other)["current"] == -7


def test_mixed_results_share_age_health_and_receiver(tmp_path):
    from tests.workspace.test_receiver_checks import IDS, document, finish, request_for
    from tests.workspace.test_receiver_checks import desktop as streams

    with streams(tmp_path) as (client, headers, samples, owner):
        send = document(client, headers)
        bench = Bench(client, "receivers")
        key = request_for(send)["receiver"]
        url = f"/api/sdr/receivers/{IDS[0]}/"

        def cached():
            return bench.send(READ, receiver=key).result

        with patch("src.ui.web.workspace.handlers.parity_receiver_diagnostics.monotonic",
                   return_value=100) as now:
            assert client.post(url + "calibrate", headers=headers).status_code == 200
            initial = cached()
            assert initial["estimate"] == 12
            now.return_value += 250
            samples.mode = "loss"
            finish(send, request_for(send))
            failed = cached()
            assert not failed["check"]["ok"] and "self-check" in failed["reason"]
            assert failed["age"] == 250 and failed["report"] != initial["report"]
            samples.mode = "normal"
            assert client.post(url + "check", headers=headers).status_code == 200
            assert not cached()["reason"] and cached()["age"] == 250
            finish(send, request_for(send, "clock"))
            good = cached()
            assert good["age"] == 0 and good["estimate"] == 12 and good["check"]["ok"]
            assert bench.send(REPLACE, **action(initial)).status == 409
            claim = owner.claim(IDS[0], "busy")
            try:
                assert bench.send(REPLACE, **action(good)).status == 409
            finally:
                owner.release(claim)
            samples.mode = "drift"
            assert client.post(url + "calibrate", headers=headers).status_code == 200
            bad = cached()
            assert bad["estimate"] is None and "drift" in bad["reason"]
            assert bench.send(REPLACE, **action(good)).status == 409


def test_late_legacy_response_cannot_publish_over_newer_clock(tmp_path):
    with desktop(tmp_path) as (client, headers, replay):
        bench = Bench(client, "receivers")

        def newer(response):
            if response.is_json and response.json.get("ppm_pending") == 4:
                replay(0, 16)
            return response

        with patch.dict(client.application.after_request_funcs, {None: [newer]}):
            replay(0, 4)
        key, = bench.send(READ, receiver="").result["receivers"]
        assert bench.send(READ, receiver=key).result["estimate"] == 16


def test_revision_cannot_cross_app_or_ambiguous_receiver(tmp_path):
    with desktop(tmp_path) as (client, _, replay):
        replay(0, 4)
        bench = Bench(client, "receivers")
        key, = bench.send(READ, receiver="").result["receivers"]
        change = action(bench.send(READ, receiver=key).result)
        replay(1, 5)
        with patch("src.ui.web.workspace.handlers.parity_receiver_diagnostics._receiver", return_value=key):
            assert bench.send(READ, receiver=key).status == 409
    with desktop(tmp_path) as (client, _, replay):
        bench = Bench(client, "receivers")
        assert bench.send(READ, receiver="").result["receivers"] == []
        replay(0, 4)
        assert bench.send(REPLACE, **change).status == 409


def test_local_viewer_and_saved_document_cannot_replace(tmp_path):
    with desktop(tmp_path) as (client, _, replay):
        replay(0, 12)
        bench = Bench(client, "receivers")
        key, = bench.send(READ, receiver="").result["receivers"]
        data = action(bench.send(READ, receiver=key).result)
        with patch("src.ui.web.gate_api.state", return_value={"locked": True}):
            assert bench.send(READ, receiver=key).result["estimate"] == 12
            assert bench.send(REPLACE, **data).state == "refused"
        event = dict(id=REPLACE, request=data, documentId=bench.document,
                     revision=bench.boot["revision"], registryRevision=bench.snapshot()["revision"])
        with client.session_transaction() as session:
            session["workspace"][bench.document][2]["file"] = "saved"
            session.modified = True
        assert client.post(INVOKE, json=event, headers={"X-CSRF-Token": bench.csrf}).status_code in (403, 404, 409)
        assert calibration.applied_ppm(STICKS[0].id) == 0


def test_older_reset_voids_review_and_match_offers_no_change(tmp_path):
    with desktop(tmp_path) as (client, headers, replay):
        replay(0, 0)
        bench = Bench(client, "receivers")
        key, = bench.send(READ, receiver="").result["receivers"]
        match = bench.send(READ, receiver=key).result
        assert "matches" in match["reason"]
        assert bench.send(REPLACE, **action(match)).status == 409
        replay(0, 5)
        data = action(bench.send(READ, receiver=key).result)
        event = dict(id=REPLACE, request=data, documentId=bench.document,
                     revision=bench.boot["revision"], registryRevision=bench.snapshot()["revision"])
        pending = client.post(INVOKE, json=event, headers=headers)
        assert pending.status_code == 428
        url = f"/api/sdr/receivers/{STICKS[0].id}/correction"
        assert client.post(url, headers=headers, json={"ppm": 0}).status_code == 200
        confirm = {"X-Workspace-Decision": pending.json["decision"], "X-Workspace-Confirm": "true"}
        assert client.post(INVOKE, json=event, headers=headers | confirm).status_code == 409
        assert bench.send(READ, receiver=key).result["estimate"] is None


def test_failed_lookup_never_adds_an_unknown_receiver(tmp_path):
    with desktop(tmp_path) as (client, headers, replay):
        bench = Bench(client, "receivers")
        response = client.post("/api/sdr/receivers/not-a-receiver/calibrate", headers=headers)
        assert response.status_code == 400
        assert bench.send(READ, receiver="").result["receivers"] == []


if __name__ == "__main__":
    with TemporaryDirectory() as folder, desktop(Path(folder)) as (client, headers, replay):
        replay(0, -13)
        replay(1, 21)
        for line in sys.stdin:
            message = json.loads(line)
            if message.pop("remeasure", False):
                replay(0, 16)
            assert message["path"].startswith("/work/assets/") or message["path"] in {
                PAGE, COMMANDS, INVOKE, "/api/work/query",
            }
            if message.pop("temporary", False):
                error = PermissionError("busy")
                with patch.object(settings, "open", create=True, side_effect=error):
                    response = client.open(**message)
            else:
                response = client.open(**message)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)
