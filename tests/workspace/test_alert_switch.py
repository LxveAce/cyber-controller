"""Real workspace decisions and recording with generated board and detector input."""

import json
import os
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.config import settings
from src.core.alerts import drive_watch
from src.core.alerts.dragon import DragonLink
from src.core.alerts.drive_watch import DriveWatch
from src.core.drive import service
from src.core.drive.board_feed import BoardSource
from src.core.drive.recorder import latest_alerts
from src.core.drive.store import SessionStore
from src.core.field.alert import Alert
from src.protocols.dragon_detector import DragonDetectorProtocol
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_appearance import workspace

PAGE = "/work/settings/notifications"


class Inputs:
    def __init__(self):
        self.callbacks = []
        self.detector = DragonDetectorProtocol()

    def add_event_observer(self, callback):
        self.callbacks.append(callback)

    def remove_event_observer(self, callback):
        self.callbacks.remove(callback)

    def parser_for(self, port):
        return self.detector if port.startswith("sample-") else self

    def emit(self, n):
        report = self.detector.parse_line(
            f"ALERT Body cameras (axon): Example {n} / -52 dBm / Axon Bluetooth identifier")
        sighting = SimpleNamespace(event_type="ble_found", data={
            "mac": f"C2:00:00:00:00:{n:02X}", "name": "Bodyworn sample", "rssi": -50,
            "address_type": "random", "mfgr_id": 0x034D,
        })
        for callback in self.callbacks:
            callback(report, f"sample-{n}")
            callback(sighting, "USB-A")


def drain(hub):
    # A below-threshold detector input signals when the FIFO reaches it, even
    # when no notices are expected. No timer or test replacement for the worker.
    ready = Event()

    class Marker(tuple):
        def __iter__(self):
            ready.set()
            return super().__iter__()

    hub.publish("detector", Alert(
        "marker", 100, "axon", "Marker", "none", Marker(), "dragon", "marker", "", "",
        None, 1, 100, 100, (), None, 0, "new", "", None))
    assert ready.wait(5)


class Recording:
    def __init__(self, field):
        self.inputs = Inputs()
        self.hub = field.hub
        self.store = field.service("drive_store")
        self.drive = service.build(field)
        self.watch = DriveWatch(self.hub, field.load_settings, self.store.root, store=self.store)
        self.boards = BoardSource(self.inputs, self.hub, field.device_manager)
        self.link = DragonLink(self.inputs, None, self.hub)
        field._services.update(boards=self.boards, alert_watch=self.watch, drive=self.drive,
                               dragon=self.link)
        self.received = []
        self.hub.subscribe("alert", self.received.append)
        self.start()

    def start(self):
        self.record = self.drive.start({"sources": ["boards"]}).id

    def emit(self, n):
        self.inputs.emit(n)
        drain(self.hub)
        assert self.drive.running() and self.boards.running() and self.watch.running()
        assert self.drive.state()["session"]["id"] == self.record
        assert self.hub.callback_errors == 0


@contextmanager
def opened(root, enabled=True):
    with (patch.object(settings, "SETTINGS_DIR", root),
          patch.object(settings, "SETTINGS_PATH", root / "settings.json"),
          workspace(root) as (app, client, headers)):
        settings.patch_settings({"alerts": {"enabled": enabled, "categories": ["axon", "eviltwin"]},
                                 "drive": {"row_policy": "full"}})
        field = app.extensions["cc_field"]
        field.health = lambda: {}
        field._services["drive_store"] = SessionStore(root)
        live = Recording(field)
        try:
            yield client, headers, live
        finally:
            live.drive.cancel_all()
            live.link.close()


class Desktop:
    def __init__(self, client, headers, live):
        self.client, self.headers, self.live = client, headers, live
        _, boot, _ = bootstrap(client, PAGE)
        self.doc = dict(documentId=boot["documentId"], revision=boot["revision"],
                        registryRevision=client.get(COMMANDS).json["revision"])

    def send(self, data=None, token=None, **changes):
        headers = self.headers.copy()
        if token:
            headers.update({"X-Workspace-Confirm": "true", "X-Workspace-Decision": token})
        event = dict(self.doc, id="driveNotices.read" if data is None else "driveNotices.apply",
                     request=data or {})
        return self.client.post(INVOKE, json=event | changes, headers=headers)

    def read(self):
        reply = self.send()
        assert reply.status_code == 200, reply.json
        return reply.json["result"]

    def review(self, mode):
        data = dict(stamp=self.read()["stamp"], mode=mode)
        reply = self.send(data)
        assert reply.status_code == 428, reply.json
        assert "Recording continues" in reply.json["consequences"]
        return data, reply.json["decision"]

    def change(self, mode):
        reply = self.send(*self.review(mode))
        assert reply.status_code == 200, reply.json
        assert reply.json["result"]["mode"] == mode
        return reply.json["result"]


@pytest.fixture
def desktop(tmp_path):
    with opened(tmp_path) as args:
        yield Desktop(*args)


def test_same_recording_and_evidence(desktop):
    live = desktop.live
    before = settings.load_settings()["alerts"]
    worker = live.watch._worker
    record = live.record
    for n, (mode, count) in enumerate([
        ("all", 2), ("local", 3), ("local", 4), ("paused", 4),
        ("all", 6), ("local", 7), ("all", 9),
    ], 1):
        desktop.change(mode)
        live.emit(n)
        result = desktop.read()
        assert result["recording"] == record and live.watch._worker is worker
        assert result["notices"] == len(live.received) == len(live.watch.feed().rows) == count
        assert result["observations"] == n and result["saved"] == 2 * n
        assert result["missed"] == result["dropped"] == result["errors"] == 0
        assert "sample-" not in json.dumps(result)
    assert settings.load_settings()["alerts"] == before
    assert [row.key for row in live.received if row.transport == "dragon"] == [
        "sample-1:axon", "sample-5:axon", "sample-7:axon"]
    assert live.link.status()["alerts"] == 7
    assert live.drive.stop(record, keep=True).state == "stopped"
    assert [r.id for r in latest_alerts(live.store, record)] == [r.id for r in live.received]
    evidence = list(live.watch._evidence.entries())
    assert len({r.id for r in evidence}) == len(evidence) == 14
    assert all(r.session_id == record for r in evidence)
    assert [r.id for r in evidence if r.transport == "dragon"] == [
        f"dragon-{n}" for n in range(1, 8)]
    assert len(live.store.read(record, "observations", 0, 100).rows) == 7


def test_incident_evidence_spans_pause_and_restore(desktop):
    live = desktop.live

    def sightings(prefix, auth):
        for offset in (0, 0.3, 0.6):
            event = SimpleNamespace(event_type="ap_found", data={
                "ssid": "Shared example", "bssid": prefix + ":20:30:40:50:60",
                "auth": auth, "heard_at": 100 + offset, "rssi": -40,
            })
            for callback in live.inputs.callbacks:
                callback(event, "USB-A")
        drain(live.hub)

    sightings("10", "open")
    desktop.change("paused")
    sightings("20", "WPA2")
    assert not live.received
    assert [r.incident for r in live.watch._evidence.entries()] == ["eviltwin"]
    desktop.change("all")
    sightings("30", "open")
    assert [r.incident for r in live.received] == ["eviltwin"]
    assert desktop.read()["saved"] == 2


def test_cancel_refuse_and_replay(desktop):
    live = desktop.live
    live.emit(1)
    before = desktop.read()
    path = live.watch._evidence.path
    raw = path.read_bytes()
    data, token = desktop.review("local")
    assert desktop.read() == before
    assert desktop.send(data | {"mode": "paused"}, token).status_code == 403
    assert desktop.send(data | {"mode": "invalid"}).status_code == 400
    assert desktop.send(data, revision=-1).status_code == 409
    assert desktop.read() == before and path.read_bytes() == raw
    live.emit(2)
    assert len(live.received) == 4
    data, token = desktop.review("local")
    assert desktop.send(data, token).status_code == 200
    assert desktop.send(data, token).status_code == 409
    desktop.change("all")
    assert desktop.send(data).status_code == 409
    live.emit(3)
    assert len(live.received) == 6


def test_stale_review_and_next_drive(desktop):
    live = desktop.live
    desktop.change("local")
    data, token = desktop.review("paused")
    live.drive.stop(live.record, keep=True)
    assert "No active recording" in desktop.read()["reason"]
    assert desktop.send(data).status_code == 409
    live.start()
    assert desktop.send(data, token).status_code == 409
    assert desktop.read()["mode"] == "all"
    live.emit(1)
    assert len(live.received) == 2
    live.watch.stop()
    assert "not running" in desktop.read()["reason"]
    assert desktop.send(data).status_code == 409
    assert live.drive.running() and live.boards.running()


def test_enable_only_for_this_drive(tmp_path):
    with opened(tmp_path, enabled=False) as args:
        desktop = Desktop(*args)
        live = desktop.live
        live.emit(1)
        assert desktop.read()["mode"] == "off" and not live.received
        desktop.change("local")
        live.emit(2)
        assert [r.transport for r in live.received] == ["ble"]
        assert desktop.read()["saved"] == 2
        live.drive.stop(live.record, keep=True)
        live.start()
        assert desktop.read()["mode"] == "off"


if __name__ == "__main__":
    home = Path(os.environ["CC_ISO_HOME"])
    assert home.resolve() == Path.home().resolve()
    monday = datetime(2026, 1, 5, 22, 30)
    with (opened(home) as (client, _, live),
          patch.object(drive_watch, "time", wraps=time) as clock,
          patch("src.ui.web.workspace.handlers.wire_notifications._now", return_value=monday)):
        clock.time.return_value = monday.timestamp()
        for line in sys.stdin:
            request = json.loads(line)
            if "sample" in request:
                live.emit(request["sample"])
                reply = dict(count=len(live.received), record=live.record)
            elif "finish" in request:
                reply = dict(state=live.drive.stop(live.record, keep=True).state)
            else:
                response = client.open(**request)
                reply = dict(status=response.status_code, contentType=response.content_type,
                             body=response.get_data(as_text=True))
                response.close()
            print(json.dumps(reply), flush=True)
