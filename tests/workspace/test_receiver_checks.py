"""Exercise receiver diagnostics through the signed-in workspace with offline tool streams."""

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext, redirect_stderr
from io import StringIO
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.config import settings
from src.core import tool_process
from src.core.sdr import calibration, discovery, programs, runner
from src.core.sdr.owner import ReceiverOwner
from tests.workspace.bench import Bench
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/devices/receivers"
PREFIX = "receivers.checks."
SERIALS = ("private-red", "private-blue")
IDS = ["rtlsdr:" + s for s in SERIALS]


def forbidden(*args, **kwargs):
    raise AssertionError("Unexpected external access")


class Samples:
    mode = "normal"

    def __init__(self):
        self.started = []
        self.waiting = Event()
        self.ended = Event()
        self.release = Event()
        self.release.set()

    def open(self, tree, argv, env, *, split):
        assert split and argv[:2] == ["rtl_test", "-d"]
        index = int(argv[2])
        listing = "".join(f"  {i}: Realtek, RTL, SN: {s}\n" for i, s in enumerate(SERIALS))
        text = ""
        info = listing
        running = False
        if index != 2147483647:
            self.started.append(argv)
            if self.mode in ("mismatch", "uncertain-clock"):
                info = listing.replace(SERIALS[index], "other")
            info += f"Using device {index}: RTL\nFound R820T tuner\n"
            if "-p" in argv:
                readings = [12 if index == 0 else -8] * 6
                if self.mode == "drift":
                    readings[-1] += 15
                text = "".join("real sample rate: 2048000 current PPM: 0 "
                               f"cumulative PPM: {ppm}\n" for ppm in readings)
                running = self.mode == "hold"
            else:
                running = True
                text = "lost at least 16 bytes\nreal sample rate: 2048000\n"
                if self.mode == "loss":
                    text += "lost at least 28 bytes\n"
        tree.process = SimpleNamespace(poll=lambda: None if running else 0, returncode=0)
        tree.gone = lambda: not running and (self.mode != "uncertain-clock" or "-p" not in argv)

        def end():
            self.ended.set()
            self.release.wait()
            return self.mode != "uncertain" and not (self.mode == "uncertain-clock" and "-p" in argv)

        def stdout():
            yield text.encode()
            if self.mode == "hold" and index != 2147483647:
                self.waiting.set()
                tool_process._work.stop.wait()
            yield b""

        tree.output = stdout()
        tree.error = iter((info.encode(), b""))
        tree.end = end
        tree.close = lambda: None


@contextmanager
def desktop(folder, baseline=7):
    samples = Samples()
    owner = ReceiverOwner()
    pipes = SimpleNamespace(read=lambda fd, size: next(fd), path=os.path)
    ticks = count(step=0.25)
    clock = SimpleNamespace(monotonic=lambda: next(ticks), sleep=lambda seconds: None)
    program = programs.ProgramInfo("rtl_test", "rtl_test", "offline")
    with (
        patch.dict(os.environ, CC_DATA_DIR=str(folder)),
        patch("socket.socket.connect", forbidden),
        patch("subprocess.Popen", forbidden),
        patch("serial.Serial.open", forbidden),
        patch("serial.tools.list_ports.comports", forbidden),
        patch.object(discovery, "_usb_sticks", return_value=[]),
        patch.object(discovery, "_other_rtl_user", return_value=False),
        patch.object(programs, "find", lambda name: program if name == "rtl_test" else None),
        patch.object(tool_process.OwnedTree, "__init__", lambda tree, *a, **k:
                     samples.open(tree, *a, **k)),
        patch.object(tool_process, "os", pipes),
        patch.object(tool_process, "time", clock),
        patch.object(runner, "os", pipes),
        redirect_stderr(StringIO()),
        factory() as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        app.extensions["cc_field"]._services["receiver_owner"] = owner
        client, headers = sign_in(app)
        if baseline is not None:
            settings.patch_settings({"sdr": {"receivers": {IDS[0]: {"ppm_applied": baseline}}}})
        try:
            yield client, headers, samples, owner
        finally:
            samples.release.set()
            owner.cancel_all()


def document(client, headers):
    boot = bootstrap(client, PAGE)[1]
    registry = client.get(COMMANDS).json
    commands = {row["id"] for row in registry["commands"]}

    def send(action, status=200, **data):
        assert PREFIX + action in commands
        event = dict(id=PREFIX + action, registryRevision=registry["revision"],
                     documentId=boot["documentId"], revision=boot["revision"], request=data)
        reply = client.post(INVOKE, headers=headers, json=event)
        assert reply.status_code == status, reply.json
        assert "private-" not in reply.get_data(as_text=True)
        return reply.json.get("result")

    return send


@pytest.fixture
def desk(tmp_path):
    with desktop(tmp_path) as (client, headers, samples, owner):
        yield document(client, headers), samples, owner, lambda: document(client, headers)


def request_for(send, check="health", index=0):
    options = send("find")
    return dict(ticket=options["ticket"], receiver=options["devices"][index]["key"], check=check)


def finish(send, request):
    row = send("start", **request)
    while row["state"] == "running":
        row = send("progress", ticket=request["ticket"], after=row["readings"])
    return row


@pytest.mark.parametrize("mode,ok,loss,detail", [
    ("normal", True, 16, "R820T"),
    ("loss", False, 44, "Loss events"),
    ("mismatch", False, None, "serial"),
])
def test_health_and_last_result(desk, mode, ok, loss, detail):
    send, samples, owner, reopen = desk
    samples.mode = mode
    request = request_for(send)
    row = finish(send, request)
    assert row["state"] == "released" and owner.owner_of(IDS[0]) is None
    report = row["health"]
    assert report["ok"] is ok and report["sample_loss"] == loss
    assert detail in report["detail"] and report["at"] > 0
    assert report["receiver"] == request["receiver"]
    assert reopen()("find")["health"] == report


@pytest.mark.parametrize("mode,index,estimate", [
    ("normal", 0, 12), ("normal", 1, -8), ("drift", 0, None), ("mismatch", 0, None),
])
def test_clock_review_only(desk, mode, index, estimate):
    send, samples, owner, _ = desk
    samples.mode = mode
    row = finish(send, request_for(send, "clock", index))
    assert row["state"] == "released" and owner.owner_of(IDS[index]) is None
    result = row["clock"]
    assert result["readings"] == 6 and result["ppm_pending"] == estimate
    assert result["ok"] == (estimate is not None)
    if mode == "drift":
        assert "drift" in result["detail"]
    assert [calibration.applied_ppm(identity) for identity in IDS] == [7, 0]


@pytest.mark.parametrize("baseline", [7, None])
def test_completed_clock_survives_leaving_without_a_progress_poll(tmp_path, baseline):
    with desktop(tmp_path, baseline) as (client, headers, samples, owner):
        other = {"ppm_applied": -9, "gain": 6}
        settings.patch_map_entry("sdr", "receivers", IDS[0], {"gain": 3})
        settings.patch_map_entry("sdr", "receivers", IDS[1], other)
        send = document(client, headers)
        request = request_for(send, "clock")
        released = Event()
        release = owner.release

        def done(claim):
            release(claim)
            released.set()

        with patch.object(owner, "release", done):
            send("start", **request)
            assert released.wait(10)
        assert not owner.owner_of(IDS[0])
        bench = Bench(client, "receivers")
        key = request["receiver"]
        read = "receivers.diagnostics"
        with patch.object(discovery, "list_receivers", forbidden):
            report = bench.send(read, receiver=key)
            assert report.state == "done", report
            row = report.result
            assert (row["current"], row["estimate"], row["readings"]) == (baseline or 0, 12, 6), row
            change = dict(receiver=key, current=row["current"], report=row["report"], ppm=12)
            field = client.application.extensions["cc_field"]
            with patch.object(field, "audit") as audit:
                cancelled = bench.send(read + ".replace", **change, confirm=False)
                assert cancelled.status == 428 and key in cancelled.review
                assert calibration.applied_ppm(IDS[0]) == (baseline or 0)
                assert all(c.args != ("sdr_correction",) for c in audit.call_args_list)
                saved = bench.send(read + ".replace", **change)
                assert saved.state == "done" and saved.result["current"] == 12
                assert sum(c.args == ("sdr_correction",) for c in audit.call_args_list) == 1
            assert bench.send(read, receiver=key).result["estimate"] is None
            assert bench.send(read + ".replace", **change).status == 409
        prefs = settings.load_settings()["sdr"]["receivers"]
        assert prefs[IDS[0]] == {"gain": 3, "ppm_applied": 12}
        assert prefs[IDS[1]] == other
        assert len(samples.started) == 1


def test_stop_all_after_admission_refuses_start(tmp_path):
    with desktop(tmp_path) as (client, _, samples, owner):
        bench = Bench(client, "receivers")
        options = bench.send(PREFIX + "find").result
        field = client.application.extensions["cc_field"]
        admit = field.admit

        def stop_after_admission():
            stopped = admit()
            field.ask_to_stop()
            return stopped

        request = dict(ticket=options["ticket"], receiver=options["devices"][0]["key"], check="clock")
        with patch.object(field, "admit", stop_after_admission):
            reply = bench.send(PREFIX + "start", **request)
        assert reply.status == 409 and reply.reason == (
            "STOP ALL was pressed before this clock measurement could start. "
            "It was not started and sent nothing.")
        with patch.object(field, "starting", lambda: nullcontext(False)):
            closing = bench.send(PREFIX + "start", **request)
        assert closing.status == 503 and "closing" in closing.reason
        assert not samples.started and not owner.leases()


def test_stop_all_at_clock_completion_prevents_publication(tmp_path):
    with desktop(tmp_path) as (client, headers, _, owner):
        send = document(client, headers)
        request = request_for(send, "clock")
        field = client.application.extensions["cc_field"]
        measure = calibration.measure
        estimates = []

        def stop_after_measurement(*args, **kwargs):
            result = measure(*args, **kwargs)
            estimates.append(result["ppm_pending"])
            # The result can arrive before the asynchronous cancellation reaches the claim.
            with patch.object(owner, "cancel_overtaken"):
                field.ask_to_stop()
            return result

        with patch.object(calibration, "measure", stop_after_measurement):
            row = finish(send, request)
        assert estimates == [12]
        assert row["state"] == "released" and row["cancelled"] and row["clock"] is None
        assert not owner.leases()
        bench = Bench(client, "receivers")
        report = bench.send("receivers.diagnostics", receiver=request["receiver"]).result
        assert report["estimate"] is None and "again" in report["reason"]


def test_stop_after_six_samples_keeps_history_but_invalidates_review(tmp_path):
    with desktop(tmp_path) as (client, headers, samples, owner):
        send = document(client, headers)
        first = request_for(send, "clock")
        finish(send, first)
        bench = Bench(client, "receivers")
        read = "receivers.diagnostics"
        key = first["receiver"]
        old = bench.send(read, receiver=key).result
        samples.mode = "hold"
        request = request_for(send, "clock")
        send("start", **request)
        assert samples.waiting.wait(10)
        assert send("progress", after=-1, ticket=request["ticket"])["readings"] == 6
        send("stop", ticket=request["ticket"])
        row = send("progress", after=6, ticket=request["ticket"])
        assert row["cancelled"] and row["state"] == "released"
        assert not owner.owner_of(IDS[0])
        current = bench.send(read, receiver=key).result
        assert current["report"] != old["report"]
        assert current["estimate"] == 12 and "again" in current["reason"]
        for report in (old, current):
            assert bench.send(read + ".replace", receiver=key, report=report["report"],
                              current=7, ppm=12).status == 409


def test_failed_clock_start_keeps_old_report_as_history(tmp_path):
    with desktop(tmp_path) as (client, headers, _, owner):
        send = document(client, headers)
        first = request_for(send, "clock")
        original = finish(send, first)["clock"]
        with patch.object(calibration, "measure", side_effect=OSError):
            failure = finish(send, request_for(send, "clock"))
        assert not owner.owner_of(IDS[0])
        assert failure["clock"] == original and failure["message"]
        bench = Bench(client, "receivers")
        row = bench.send("receivers.diagnostics", receiver=first["receiver"]).result
        assert row["estimate"] == 12 and "again" in row["reason"]
        assert bench.send("receivers.diagnostics.replace", receiver=first["receiver"],
                          report=row["report"], current=7, ppm=12).status == 409


def test_late_clock_cannot_undo_reset_at_same_ppm(tmp_path):
    with desktop(tmp_path, None) as (client, headers, samples, owner):
        send = document(client, headers)
        request = request_for(send, "clock")
        ready, finish_run = Event(), Event()
        measure = calibration.measure

        def paused(*args, **kwargs):
            result = measure(*args, **kwargs)
            ready.set()
            assert finish_run.wait(15)
            return result

        with patch.object(calibration, "measure", paused):
            send("start", **request)
            try:
                assert ready.wait(10)
                reset = client.post(f"/api/sdr/receivers/{IDS[0]}/correction", headers=headers,
                                    json={"ppm": 0})
                assert reset.status_code == 200, reset.json
            finally:
                finish_run.set()
            row = send("progress", ticket=request["ticket"], after=6)
            assert row["state"] == "released" and row["clock"] is None
            assert "again" in row["message"]
        report = Bench(client, "receivers").send("receivers.diagnostics", receiver=request["receiver"])
        assert report.result["current"] == 0 and report.result["estimate"] is None


def test_stop_waits_for_release_and_rejects_stale_or_foreign_stop(desk):
    send, samples, owner, reopen = desk
    samples.mode = "hold"
    samples.release.clear()
    request = request_for(send, "clock")
    ticket = request["ticket"]
    send("start", **request)
    samples.waiting.wait()
    assert send("progress", ticket=ticket, after=-1)["readings"] == 6
    reopen()("stop", 409, ticket=ticket)
    send("stop", 409, ticket="0" * 32)
    assert not samples.ended.is_set()
    assert send("stop", ticket=ticket)["state"] == "stopping"
    samples.ended.wait()
    assert owner.owner_of(IDS[0]) == ticket
    send("start", 409, **request)
    assert len(samples.started) == 1
    samples.release.set()
    row = send("progress", ticket=ticket, after=6)
    assert row["state"] == "released" and row["cancelled"] and row["clock"] is None
    assert owner.owner_of(IDS[0]) is None
    samples.mode = "normal"
    assert finish(send, request_for(send))["health"]["ok"]
    send("stop", 409, ticket=ticket)


def test_refusal_and_exit_before_start_do_not_touch_receiver(desk):
    send, samples, owner, _ = desk
    request = request_for(send)
    for change in ({"check": "apply"}, {"receiver": "unknown"}, {"ppm": 42}):
        send("start", 409, **(request | change))
    claim = owner.claim(IDS[0], "listening")
    send("start", 409, **request)
    assert owner.owner_of(IDS[0]) == "listening" and not claim.cancel.is_set()
    owner.release(claim)
    send("stop", ticket=request["ticket"])
    send("start", 409, **request)
    assert not samples.started and calibration.applied_ppm(IDS[0]) == 7


def test_stop_health_keeps_previous_result(desk):
    send, samples, owner, _ = desk
    previous = finish(send, request_for(send))["health"]
    samples.mode = "hold"
    request = request_for(send, index=1)
    send("start", **request)
    samples.waiting.wait()
    send("stop", ticket=request["ticket"])
    row = send("progress", ticket=request["ticket"], after=0)
    assert row["state"] == "released" and row["cancelled"]
    assert row["health"] == previous and owner.owner_of(IDS[1]) is None


def test_unconfirmed_clock_with_a_bad_serial_keeps_claim(desk):
    send, samples, owner, _ = desk
    request = request_for(send, "clock")
    samples.mode = "uncertain-clock"
    row = finish(send, request)
    assert row["state"] == "unknown" and row["clock"] is None
    assert owner.owner_of(IDS[0]) == request["ticket"]


def test_unconfirmed_exit_does_not_offer_another_check(desk):
    send, samples, owner, _ = desk
    samples.mode = "uncertain"
    request = request_for(send)
    row = finish(send, request)
    assert row["state"] == "unknown" and owner.owner_of(IDS[0]) == request["ticket"]
    send("find", 409)
    assert len(samples.started) == 1


if __name__ == "__main__":
    output = Lock()

    def serve(number, message):
        reply = client.open(**message)
        with output:
            print(json.dumps(dict(number=number, status=reply.status_code,
                                  contentType=reply.content_type,
                                  body=reply.get_data(as_text=True))), flush=True)

    with (TemporaryDirectory() as folder, ThreadPoolExecutor(2) as requests,
          desktop(Path(folder)) as (client, headers, samples, owner)):
        for line in sys.stdin:
            message = json.loads(line)
            number = message.pop("number")
            assert message["path"].startswith("/work/assets/") or message["path"] in {
                PAGE, COMMANDS, INVOKE, "/api/work/query",
            }
            mode = message.pop("mode")
            if message["path"] == INVOKE:
                action = json.loads(message["data"])["id"]
                if action == PREFIX + "start":
                    samples.mode = mode
                if action == PREFIX + "progress":
                    requests.submit(serve, number, message)
                    continue
            serve(number, message)
