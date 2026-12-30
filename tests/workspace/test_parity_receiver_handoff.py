"""Receiver handoff through the signed-in workspace with offline radio input."""

import json
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from src.core.aircraft import feed, service
from src.core.aircraft.captures import CaptureLibrary
from src.core.alerts.drive_watch import DriveWatch
from src.core.drive.front import Front
from src.core.field.geo import Fix
from src.core.field.sdr import Receiver
from src.core.lora import session
from src.core.sdr import service as sdr
from src.core.sdr.owner import ReceiverOwner
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_drive_live import opened

PAGE = "/work/devices/receivers"
CHECK = "receivers.drive.check"
START = "receivers.drive.start"
CANCEL = "receivers.drive.cancel"
MESH = dict(mesh=True, aircraft=False)
AIR = dict(mesh=False, aircraft=True)
BOTH = dict(mesh=True, aircraft=True)


class DelayedOwner(ReceiverOwner):
    def __init__(self):
        super().__init__()
        self.held = None
        self.delay = False
        self.returning = Event()
        self.resume = Event()
        self.resume.set()
        self.job_released = Event()
        self.job_cancel = None

    def claim(self, receiver_id, job_id, **options):
        claim = super().claim(receiver_id, job_id, **options)
        if job_id != "aircraft":
            self.job_cancel = claim.cancel
        return claim

    def release(self, claim):
        if claim.job_id == "aircraft":
            self.returning.set()
            assert self.resume.wait(10)
        if self.delay and claim.job_id == "aircraft":
            self.held = claim
        else:
            super().release(claim)
            if claim.job_id != "aircraft":
                self.job_released.set()

    def finish(self):
        assert self.held
        super().release(self.held)
        self.held = None


def receiver(index):
    return Receiver(f"rtlsdr:sample{index}", "rtlsdr", index, "", "", "", "",
                    None, None, None, None)


@contextmanager
def desktop(root):
    radios = []
    scanned, decoded = Event(), Event()
    owner = DelayedOwner()
    prefs = {"country": "US", "networks": ["longfast"]}

    def discover():
        result = list(radios)
        scanned.set()
        return result

    def decoder(argv, *, on_bytes=None, should_cancel, **kwargs):
        if argv[0] == "rtl_433":
            assert owner.job_cancel.wait(15) and should_cancel()
            return feed.runner.EndInfo(0, True, True, "Stopped", 0)
        assert argv[0] == "rtl_adsb"
        on_bytes(b"*8D4840D6202CC371C32CE0576098;\n" * 2)
        decoded.set()
        assert aircraft._stop.wait(20) and should_cancel()
        return SimpleNamespace(seen_gone=True)

    with (
        patch.object(feed.discovery, "list_receivers", discover),
        patch.object(feed.programs, "find", lambda name: SimpleNamespace(name=name, path=name, version="1")),
        patch.object(sdr.install, "sdr_dir", return_value=root / "radio"),
        patch.object(feed.runner, "run_program", decoder),
        patch.object(session.radios, "list_radios", return_value=[]),
        patch("serial.tools.list_ports.comports", side_effect=AssertionError),
        opened(root) as (client, headers, field, _),
    ):
        read = field.load_settings
        field.load_settings = lambda: {**read(), "lora": prefs}
        field.service("position").current = lambda: Fix(
            time(), 52, 4, None, None, None, None, 3, "3d", 5, "manual", True)
        store = field.service("drive_store")
        field._services.update(receiver_owner=owner, capture_library=CaptureLibrary(root / "air"),
                               alert_watch=DriveWatch(field.hub, field.load_settings,
                                                      root / "alerts", front=Front(store, None, "")))
        aircraft = field._services["aircraft"] = service.build(field)
        field._services["lora"] = session.build(field)
        field._services["sdr"] = sdr.build(field)
        drive = field.service("drive")
        try:
            yield SimpleNamespace(client=client, headers=headers, field=field, drive=drive,
                                  owner=owner, radios=radios, prefs=prefs, scanned=scanned,
                                  decoded=decoded, store=store, aircraft=aircraft)
        finally:
            drive.cancel_all()


@pytest.fixture
def desk(tmp_path):
    with desktop(tmp_path) as d:
        boot = bootstrap(d.client, PAGE)[1]

        def send(command, data, decision=None, **changes):
            event = dict(id=command, request=data, documentId=boot["documentId"],
                         revision=boot["revision"], registryRevision=d.client.get(COMMANDS).json["revision"])
            extra = {"X-Workspace-Decision": decision, "X-Workspace-Confirm": "true"} if decision else {}
            return d.client.post(INVOKE, headers=d.headers | extra, json=event | changes)

        d.send = send
        yield d


def result(reply):
    assert reply.status_code == 200, reply.json
    return reply.json["result"]


def checked(d, choice):
    status = result(d.send(CHECK, choice))
    assert not status["reason"], status
    return dict(choice, generation=status["generation"], scope=status["scope"])


def review(d, request):
    reply = d.send(START, request)
    assert reply.status_code == 428, reply.json
    assert ("automatically" in reply.json["consequences"]) == request["aircraft"]
    return reply.json["decision"]


def begin(d, choice):
    request = checked(d, choice)
    return result(d.send(START, request, review(d, request)))


def cancel(d, data):
    return result(d.send(CANCEL, {"generation": data["generation"]}))


def test_mid_drive_arrival_needs_opt_in_and_records_replay(desk):
    d = desk
    first = begin(d, MESH)
    assert not d.scanned.is_set() and not d.aircraft.running()
    assert first["progress"]["mesh"].startswith("Pending")
    assert cancel(d, first)["saved"]
    run = begin(d, BOTH)
    assert d.scanned.wait(2)
    assert result(d.send(CHECK, BOTH))["progress"]["aircraft"].startswith("Pending")
    d.radios.append(receiver(0))
    assert d.decoded.wait(7)
    live = result(d.send(CHECK, BOTH))
    assert live["record"] == run["record"] and live["progress"]["aircraft"] == "Listening"
    assert d.drive.state()["counts"]["aircraft"] == 1
    assert cancel(d, live)["saved"]
    assert d.store.read(run["record"], "aircraft", 0, 10).rows[0]["icao"] == "4840D6"
    assert d.owner.owner_of(receiver(0).id) is None


def test_mesh_alone_ignores_an_unrelated_viewer(desk):
    d = desk
    run = begin(d, MESH)
    d.radios.append(receiver(0))
    assert d.aircraft.start_viewer("rtl_adsb")["ok"]
    assert d.decoded.wait(2)
    assert d.aircraft.status()["aircraft"] == 1
    assert d.drive.state()["counts"]["aircraft"] == 0
    assert cancel(d, run)["saved"]
    assert d.aircraft.running()
    d.aircraft.stop_viewer()


def test_competing_jobs_use_separate_receivers_and_cancel_only_the_drive(desk):
    d = desk
    d.radios.extend([receiver(0), receiver(1)])

    def job(index):
        return d.client.post("/api/sdr/jobs", headers=d.headers, json={
            "decoder": "rtl_433", "receiver_id": receiver(index).id,
        })

    other = job(0)
    assert other.status_code == 202, other.json
    job_id = other.json["id"]
    run = begin(d, AIR)
    assert d.decoded.wait(2)
    assert d.owner.owner_of(receiver(1).id) == "aircraft"
    assert job(1).status_code == 409
    assert cancel(d, run)["saved"]
    assert d.owner.owner_of(receiver(1).id) is None
    assert d.owner.owner_of(receiver(0).id) == job_id
    assert d.client.post(f"/api/sdr/jobs/{job_id}/stop", headers=d.headers).status_code == 200
    assert d.owner.job_released.wait(3)
    assert d.owner.owner_of(receiver(0).id) is None


def releasing(d):
    d.radios.append(receiver(0))
    d.owner.delay = True
    run = begin(d, AIR)
    assert d.decoded.wait(2)
    assert cancel(d, run)["saved"]
    assert not d.drive.running() and d.owner.owner_of(receiver(0).id) == "aircraft"


@pytest.mark.parametrize("first,last", [(MESH, BOTH), (BOTH, MESH)])
def test_newest_confirmed_choice_crosses_mesh_boundary(desk, first, last):
    d = desk
    releasing(d)
    old = begin(d, first)
    assert old["queued"] and not d.drive.running()
    stale = checked(d, first)
    approval = review(d, stale)
    new = begin(d, last)
    assert new["queued"] and not d.drive.running()
    assert d.send(START, stale, approval).status_code == 409
    assert d.send(CANCEL, dict(generation=old["generation"])).status_code == 409
    d.owner.finish()
    assert d.send(START, stale).status_code == 409
    assert not d.drive.running()
    selected = begin(d, last)
    assert selected["state"] == "running"
    assert [s.id for s in d.store.load(selected["record"]).sources] == (
        ["lora", "aircraft"] if last["aircraft"] else ["lora"])
    assert cancel(d, selected)["saved"]


def test_reentry_cancellation_voids_restart_even_after_release(desk):
    d = desk
    releasing(d)
    choice = begin(d, BOTH)
    request = checked(d, BOTH)
    approval = review(d, request)
    assert not cancel(d, choice)["saved"]
    d.owner.finish()
    assert d.send(START, request, approval).status_code == 409
    assert not d.drive.running() and not d.aircraft.running()


def test_requests_during_reader_shutdown_do_not_wait_on_the_recorder_lock(desk):
    d = desk
    d.radios.append(receiver(0))
    begin(d, AIR)
    assert d.decoded.wait(2)
    d.owner.resume.clear()
    closing = Thread(target=d.drive.cancel_all)
    closing.start()
    try:
        assert d.owner.returning.wait(2)
        old = begin(d, BOTH)
        last = begin(d, MESH)
        assert old["queued"] and last["queued"] and closing.is_alive()
    finally:
        d.owner.resume.set()
        closing.join(3)
    assert not closing.is_alive()
    assert d.send(START, {key: old[key] for key in (*MESH, "generation", "scope")}).status_code == 409
    retry = {key: last[key] for key in (*MESH, "generation", "scope")}
    running = result(d.send(START, retry, review(d, retry)))
    assert list(running["progress"]) == ["mesh"]
    assert cancel(d, running)["saved"]


def test_cancelling_decoder_delays_handoff_only_until_another_receiver_is_free(desk):
    d = desk
    d.radios.append(receiver(0))
    pending = d.owner.claim(receiver(0).id, "decoder")
    pending.cancel.set()
    assert d.client.get("/api/sdr/receivers").status_code == 200
    queued = begin(d, AIR)
    assert queued["queued"] and not d.drive.running()
    d.radios.append(receiver(1))
    assert d.client.get("/api/sdr/receivers").status_code == 200
    updated = checked(d, AIR)
    assert updated["scope"] != queued["scope"]
    run = result(d.send(START, updated, review(d, updated)))
    assert d.decoded.wait(2) and d.owner.owner_of(receiver(1).id) == "aircraft"
    assert cancel(d, run)["saved"]
    assert d.owner.owner_of(receiver(0).id) == "decoder"
    d.owner.release(pending)


def test_inventory_change_during_release_requires_new_review(desk):
    d = desk
    releasing(d)
    begin(d, BOTH)
    request = checked(d, BOTH)
    token = review(d, request)
    d.owner.finish()
    d.radios.append(receiver(1))
    assert d.client.get("/api/sdr/receivers").status_code == 200
    assert d.send(START, request, token).status_code == 409
    assert d.send(START, request).status_code == 409
    fresh = checked(d, BOTH)
    assert fresh["scope"] != request["scope"]
    assert not d.drive.running()
    assert result(d.send(START, fresh, review(d, fresh)))["record"]


def test_refuse_stale_unreviewed_or_changed_inputs(desk):
    d = desk
    req = checked(d, BOTH)
    assert d.send(START, req, revision=-1).status_code == 409
    assert d.send(START, req, review(d, req), registryRevision="expired").status_code == 409
    assert d.send(START, req | MESH, review(d, req)).status_code == 409
    assert d.send(START, req, "unissued").status_code == 403
    assert d.client.post(INVOKE, json={}).status_code == 403
    assert not d.drive.running()


def test_the_switch_starts_a_receiver_drive_and_its_stop_keeps_the_files(desk):
    d = desk
    req = checked(d, MESH)
    decision = review(d, req)
    assert "Upload on its own" not in d.send(START, req).json["consequences"]
    load = d.field.load_settings
    d.field.load_settings = lambda: {**load(), "uploads": {"auto_upload": True}}
    assert d.send(START, req, decision).status_code == 409
    req = checked(d, MESH)
    assert ("Upload on its own is on. Stopping here keeps the files on this computer."
            in d.send(START, req).json["consequences"])
    uploads = d.field._services["uploads"] = Mock()
    begun = result(d.send(START, req, review(d, req)))
    assert d.drive.running()
    cancel(d, begun)
    uploads.offer.assert_not_called()


@pytest.mark.parametrize(("status", "message"), [
    (409, "Drive could not start. A recording was kept. Check saved drives."),
    (503, "Drive could not start. Recording or input status is uncertain. "
          "Check saved drives and inputs before retrying."),
])
def test_refused_drive_reports_what_was_kept(desk, monkeypatch, status, message):
    data = checked(desk, MESH)
    token = review(desk, data)
    watch = desk.field.service("alert_watch")
    source = desk.field.service("lora")
    stop = source.stop

    def close():
        stop()
        return {"lost": 1, "ok": status != 503}

    monkeypatch.setattr(source, "stop", close)
    monkeypatch.setattr(watch, "start", lambda *_: {"ok": False, "reason": "private refusal"})
    reply = desk.send(START, data, token)
    assert reply.status_code == status, reply.json
    assert reply.json["error"] == message
    assert "private refusal" not in reply.get_data(as_text=True)


if __name__ == "__main__":
    with TemporaryDirectory() as folder, desktop(Path(folder)) as d:
        d.owner.delay = True
        d.radios.append(receiver(0))
        for line in sys.stdin:
            message = json.loads(line)
            if message.pop("release"):
                d.owner.finish()
            d.prefs["country"] = message.pop("country")
            path = message["path"]
            assert path.startswith("/work/assets/") or path in {PAGE, COMMANDS, INVOKE}
            reply = d.client.open(**message)
            if path == INVOKE and reply.status_code == 200:
                value = reply.json["result"]
                if value.get("record") and value.get("aircraft"):
                    assert d.decoded.wait(3)
            print(json.dumps(dict(status=reply.status_code, contentType=reply.content_type,
                                  body=reply.get_data(as_text=True))), flush=True)
        assert not d.drive.running()
