"""Exercise the desktop reception commands with local decoder and clock inputs."""

import json
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core.aircraft import feed, service
from src.core.aircraft.captures import CaptureLibrary
from src.core.field.geo import Fix
from src.core.sdr.owner import ReceiverOwner
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_parity_receiver_handoff import receiver
from tests.workspace.test_wire_drive_live import opened

PAGE = "/work/scan/aircraft"
NOW = 1800000000
FIRST = "ABC123"


def document(d, age):
    rows = [dict(hex=FIRST, flight="TEST", lat=52.1, lon=4, rssi=-10),
            dict(hex="def456", flight="OTHER")]
    d.path.write_text(json.dumps(dict(now=NOW - age, aircraft=rows)), encoding="utf-8")


def reports(d):
    for index, (lat, signal) in enumerate([(52.2, -21), (52, 0), (52.05, -5), (120, -7)], 1):
        d.air._batch("external", NOW + index, [
            dict(hex="abc123", lat=lat, lon=4, rssi=signal),
        ], [])


@contextmanager
def offline(root):
    ready = threading.Event()
    radios = [receiver(0)]
    owner = ReceiverOwner()
    clock = SimpleNamespace(time=lambda: NOW, monotonic=lambda: 0)

    class Delay(threading.Event):
        """Advance the feed's next wait on demand, including immediate cancellation."""

        def __init__(self):
            super().__init__()
            self.advance = threading.Event()

        def set(self):
            super().set()
            self.advance.set()

        def wait(self, timeout=None):
            ready.set()
            assert self.advance.wait(60)
            self.advance.clear()
            return self.is_set()

    def decoder(argv, *, on_bytes, should_cancel, **kwargs):
        assert argv[0] == "rtl_adsb"
        on_bytes(b"*8D4840D6202CC371C32CE0576098;\n" * 2)
        ready.set()
        assert threading.Event.wait(air._stop, 60) and should_cancel()
        return SimpleNamespace(seen_gone=True)

    threads = SimpleNamespace(Event=Delay, Thread=threading.Thread, RLock=threading.RLock,
                              current_thread=threading.current_thread)
    with (
        patch.object(feed, "_FOLDERS", (root,)),
        patch.object(feed, "_HTTP", ()),
        patch.object(feed, "time", clock),
        patch.object(service, "threading", threads),
        patch.object(service, "time", clock),
        patch.object(feed.discovery, "list_receivers", side_effect=lambda: list(radios)) as scan,
        patch.object(feed.programs, "find", side_effect=lambda name:
                     SimpleNamespace(name=name, path=name) if name == "rtl_adsb" else None),
        patch.object(feed.runner, "run_program", decoder),
        patch("serial.tools.list_ports.comports", side_effect=AssertionError),
        opened(root) as (client, headers, field, _),
    ):
        field.service("position").current = lambda: Fix(
            NOW, 52, 4, None, None, None, None, 3, "3d", 5, "manual", True)
        field._services.update(receiver_owner=owner, capture_library=CaptureLibrary(root / "air"))
        air = field._services["aircraft"] = service.build(field)
        drive = field.service("drive")
        desk = SimpleNamespace(client=client, headers=headers, field=field, air=air, drive=drive,
                               owner=owner, radios=radios, scan=scan, ready=ready,
                               path=root / "aircraft.json")
        document(desk, 0)
        try:
            yield desk
        finally:
            drive.cancel_all()
            air.cancel_all()


@pytest.fixture
def desk(tmp_path):
    with offline(tmp_path) as d:
        boot = bootstrap(d.client, PAGE)[1]
        event = dict(documentId=boot["documentId"], revision=boot["revision"],
                     registryRevision=d.client.get(COMMANDS).json["revision"])

        def send(command, data, **changes):
            body = dict(event, id="aircraft." + command, request=data)
            return d.client.post(INVOKE, headers=d.headers, json=body | changes)

        d.send = send
        yield d


def result(d, command="reception", **data):
    if command == "reception":
        data.setdefault("selected", "")
    reply = d.send(command, data)
    assert reply.status_code == 200, reply.json
    return reply.json["result"]


def start(d, source="auto"):
    d.ready.clear()
    result(d, "listen", source=source)
    assert d.ready.wait(5)
    return result(d)


def drive(d):
    d.ready.clear()
    run = d.drive.start({"sources": ["aircraft"], "aircraft": {"source": "auto"}})
    assert d.ready.wait(5)
    return run.id


def test_accepted_extrema(desk):
    drive(desk)
    reports(desk)
    desk.air._batch("external", NOW + 5, [dict(hex=FIRST, lat=-42, lon=4)], [])
    data = result(desk, selected=FIRST)
    assert data["contacts"] == [FIRST, "DEF456"]
    row = data["summary"]
    assert row["icao"] == FIRST and row["placements"] == 4
    assert (row["strongest"], row["weakest"]) == (0, -21)
    assert row["nearest"] == dict(lat=52, lon=4, km=0, time=NOW + 2)
    assert row["farthest"]["km"] == pytest.approx(22.239, abs=0.001)
    assert row["farthest"]["lat"] == 52.2
    assert "track" not in row and "route" not in row
    other = result(desk, selected="DEF456")["summary"]
    assert other["nearest"] is other["farthest"] is other["strongest"] is None


def test_local_then_stale_fallback(desk):
    local = start(desk)
    assert local["state"] == "system" and local["source"] == "external"
    assert not local["fallback"] and not desk.scan.called
    assert not result(desk, "detachViewer", viewer=local["viewer"])["viewer"]
    document(desk, 31)
    claim = desk.owner.claim(receiver(0).id, "listen")
    desk.radios.append(receiver(1))
    radio = start(desk)
    assert radio["fallback"] and radio["source"] == "rtl_adsb"
    assert radio["summary"]["icao"] == "4840D6"
    assert desk.owner.owner_of(receiver(1).id) == "aircraft"
    result(desk, "detachViewer", viewer=radio["viewer"])
    assert desk.owner.owner_of(receiver(1).id) is None
    assert desk.owner.owner_of(receiver(0).id) == "listen"
    desk.owner.release(claim)


@pytest.mark.parametrize(("source", "reason", "delay"), [
    ("external", "unavailable", 4), ("readsb", "no_tools", 10), ("auto", "no_dongle", 4),
])
def test_retry_cancel(desk, source, reason, delay):
    document(desk, 31)
    if reason == "no_dongle":
        desk.radios.clear()
    state = start(desk, source)
    assert state["state"] == reason and state["retry"] == delay
    if source == "external":
        desk.scan.assert_not_called()
    result(desk, "detachViewer", viewer=state["viewer"])
    assert not desk.air.running() and not desk.owner.owner_of(receiver(0).id)


def test_conflict_retries_without_stealing(desk):
    document(desk, 31)
    claim = desk.owner.claim(receiver(0).id, "listen")
    data = start(desk)
    assert data["state"] == "busy" and data["retry"] == 10
    assert desk.owner.owner_of(receiver(0).id) == "listen"
    desk.owner.release(claim)
    desk.ready.clear()
    desk.air._stop.advance.set()
    assert desk.ready.wait(5)
    retry = result(desk)
    assert retry["state"] == "running" and retry["viewer"] == data["viewer"]
    assert retry["retry"] is None


def test_shared_close_keeps_recording(desk):
    record = drive(desk)
    original = desk.air._thread
    key = result(desk)["drive"]
    assert desk.send("listen", {"source": "auto"}).status_code == 409
    shared = result(desk, "share", drive=key)
    assert shared["viewer"] and shared["drive"] == key
    closed = result(desk, "detachViewer", viewer=shared["viewer"])
    assert closed["drive"] == key and not closed["viewer"]
    assert desk.air._thread is original and desk.drive.running()
    reports(desk)
    assert result(desk, "endDrive", drive=key)["saved"]
    rows = desk.field.service("drive_store").read(record, "aircraft", 0, 100).rows
    assert len(rows) == 2
    plane = next(r for r in rows if r["icao"] == FIRST)
    assert plane["placements"] == 4 and plane["closest"]["distance_km"] == 0
    assert not desk.air.running()


def test_stale_ownership_and_independent_drive_stop(desk):
    drive(desk)
    key = result(desk)["drive"]
    viewer = result(desk, "share", drive=key)["viewer"]
    assert desk.send("detachViewer", {"viewer": "wrong"}).status_code == 409
    assert desk.send("endDrive", {"drive": "wrong"}).status_code == 409
    assert desk.air.status()["shared"]
    stopped = result(desk, "endDrive", drive=key)
    assert stopped["saved"] and not stopped["drive"] and stopped["viewer"] == viewer
    result(desk, "detachViewer", viewer=viewer)
    drive(desk)
    assert desk.send("share", {"drive": key}).status_code == 409
    assert desk.send("endDrive", {"drive": key}).status_code == 409
    assert desk.drive.running() and not desk.air.status()["viewer"]


def test_refusals_leave_receiver_idle(desk):
    data = {"source": "auto"}
    assert desk.send("listen", {"source": "../other"}).status_code == 400
    assert desk.send("listen", data, revision=-1).status_code == 409
    assert desk.send("listen", data, registryRevision="old").status_code == 409
    assert desk.send("share", {"drive": ""}).status_code == 409
    assert desk.client.post(INVOKE, json={}).status_code == 403
    desk.headers["Forwarded"] = "for=192.0.2.1"
    assert desk.send("listen", data).status_code == 403
    assert not desk.air.running() and not desk.scan.called


def test_unrelated_drive_cannot_acquire_an_unrequested_feed(desk):
    desk.drive.start({"sources": ["boards"], "boards": {"ports": ["USB-A"]}})
    state = result(desk)
    assert state["otherDrive"] and not state["drive"]
    assert desk.send("listen", {"source": "auto"}).status_code == 409
    assert desk.send("endDrive", {"drive": ""}).status_code == 409
    assert desk.drive.running() and not desk.air.running()


def test_shared_radio_keeps_its_claim_after_close(desk):
    document(desk, 31)
    drive(desk)
    key = result(desk)["drive"]
    shared = result(desk, "share", drive=key)
    assert shared["source"] == "rtl_adsb"
    result(desk, "detachViewer", viewer=shared["viewer"])
    assert desk.owner.owner_of(receiver(0).id) == "aircraft"
    assert desk.drive.running() and desk.scan.call_count == 1
    assert result(desk, "endDrive", drive=key)["saved"]
    assert desk.owner.owner_of(receiver(0).id) is None


if __name__ == "__main__":
    with TemporaryDirectory() as folder, offline(Path(folder)) as desk:
        for line in sys.stdin:
            message = json.loads(line)
            action = message.pop("input", "")
            if action == "drive":
                drive(desk)
            elif action == "stale":
                document(desk, 31)
            elif action == "busy":
                desk.claim = desk.owner.claim(receiver(0).id, "listen")
            elif action == "release":
                assert not desk.air.running()
                assert desk.owner.owner_of(receiver(0).id) == "listen"
                desk.owner.release(desk.claim)
            elif action == "reports":
                assert desk.drive.running() and not desk.air.status()["viewer"]
                reports(desk)
            elif action == "fresh":
                document(desk, 0)
            else:
                assert not action
            assert message["path"].startswith("/work/assets/") or message["path"] in {
                PAGE, COMMANDS, INVOKE}
            starting = message.get("json", {}).get("id") == "aircraft.listen"
            if starting:
                desk.ready.clear()
            response = desk.client.open(**message)
            if starting and response.status_code == 200:
                assert desk.ready.wait(5)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)
