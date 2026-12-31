"""Replay board and receiver input through the signed-in Drive workspace."""

import json
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import reduce
from operator import xor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import pytest

from src.core import gps_tracker
from src.core.alerts.drive_watch import DriveWatch
from src.core.drive import recorder, service
from src.core.drive.board_feed import BoardSource
from src.core.drive.front import Front
from src.core.drive.store import SessionStore
from src.core.geo import position
from src.models.device import Device
from tests.test_board_road import BoardInput
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in
from tests.workspace.test_wire_drive_live import PAGE, preflight, start

RECENT = "drive.recent"
OPTIONS = dict(family="all", storage="silent", position="silent", preview="", board="USB-A")


class Replay:
    def __init__(self, field, root):
        self.now = 100
        self.health = {}
        self.field = field
        self.ingestor = BoardInput()
        self.ingestor.feed.on = Mock(wraps=self.ingestor.feed.on)
        self.tracker = gps_tracker.GpsTracker(lambda _: (), self.monotonic)
        field.device_manager.add_device(Device("receiver", connected=True))
        field.gps_tracker = self.tracker
        field.health = lambda: self.health
        settings = field.load_settings()
        field.load_settings = lambda: settings | {
            "gps": {"source": "nmea:receiver"}, "drive": {"row_policy": "full"},
        }
        self.store = SessionStore(root)
        self.boards = BoardSource(self.ingestor, field.hub, field.device_manager)
        self.watch = DriveWatch(field.hub, field.load_settings, root, front=Front(self.store, None, ""))
        self.drive = service.build(field)
        field._services.update(boards=self.boards, drive_store=self.store,
                               survey=Front(self.store, None, ""),
                               position=position.build(field), alert_watch=self.watch,
                               drive=self.drive)
        field.service("position").start()

    def monotonic(self):
        return self.now

    def time(self):
        return self.epoch + self.now

    def sentence(self, body):
        checksum = reduce(xor, map(ord, body))
        self.tracker.update(f"${body}*{checksum:02X}", "receiver")

    def observe(self, kind, address):
        data = dict(bssid=address, mac=address, ssid="do not display", rssi=-50)
        self.ingestor.publish(kind, data, "USB-A", wall=self.time() - 0.25)

    def change(self, step):
        if step == "conflicts":
            self.other = self.store.create("live", "Earlier")
            self.field.device_manager.get_device("USB-A").connected = False
            self.health.update(disk_free_bytes=1000, battery_percent=4, charging=False)
            self.boards.start("busy", {})
            return
        if step == "available":
            self.boards.stop()
            self.field.device_manager.get_device("USB-A").connected = True
            self.health.clear()
            return
        if step == "reserve":
            self.watch.start(self.other.id)
            return
        record = self.drive.state()["session"]["id"]
        current = recorder.DriveRecorder.active(self.store, record)
        if step == "overflow":
            for i in range(2003):
                self.observe("ap_found", f"02:00:00:00:{i // 256:02X}:{i % 256:02X}")
        elif step == "mixed":
            self.observe("ble_found", "02:00:00:00:00:01")
            for i in range(31):
                self.observe("ap_found", f"02:00:00:00:01:{i:02X}")
        elif step == "receiver":
            self.sentence("GPGGA,235958,,,,,0,00,,,,,,,")
        elif step == "low":
            self.health["disk_free_bytes"] = 64 * 1024**2
        elif step in ("fix", "recover"):
            self.now += 1
            self.health.clear()
            self.sentence("GPRMC,235959,A,4040.000,N,07400.000,W,4,20,311225,,,A")
            self.sentence("GPGGA,000000,4040.000,N,07400.000,W,1,08,0.9,10,M,0,M,,")
            current._sample_position()
            self.now += 3
            current._sample_position()
            suffix = "01" if step == "fix" else "03"
            self.observe("ap_found", "02:00:00:00:00:" + suffix)
        elif step == "loss":
            self.health["disk_free_bytes"] = 64 * 1024**2
            self.now += 6
            current._sample_position()
            self.now += 16
            current._sample_position()
            self.observe("ble_found", "02:00:00:00:00:02")
            self.ingestor.publish("ap_found", dict(run=1, index=1, ssid="no address"),
                                  "USB-A", wall=self.time())
        elif step == "end":
            self.drive.stop(record, keep=True)
            return
        else:
            raise AssertionError(step)
        current.checkpoint()


@contextmanager
def offline(root):
    with (
        patch("socket.socket.connect", side_effect=AssertionError),
        patch("subprocess.Popen", side_effect=AssertionError),
        patch("serial.Serial.open", side_effect=AssertionError),
        factory() as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        replay = Replay(app.extensions["cc_field"], root)
        replay.epoch = int(service.time.time()) - replay.now
        with (
            patch.object(gps_tracker, "time", replay),
            patch.object(position, "time", replay),
            patch.object(recorder, "time", replay),
            patch("src.core.drive.store.time", replay),
            patch("src.ui.web.workspace.handlers.parity_drive_live.time", replay),
            patch.object(service, "time", replay),
        ):
            client, headers = sign_in(app)
            try:
                yield client, headers, replay
            finally:
                replay.drive.cancel_all()
                replay.watch.stop()


@pytest.fixture
def workspace(tmp_path):
    with offline(tmp_path) as (client, headers, replay):
        boot = bootstrap(client, PAGE)[1]
        revision = client.get(COMMANDS).json["revision"]

        def send(command, data=None, decision=None, **changes):
            event = dict(id=command, documentId=boot["documentId"], revision=boot["revision"],
                         registryRevision=revision, request=data or {})
            extra = {"X-Workspace-Decision": decision,
                     "X-Workspace-Confirm": "true"} if decision else {}
            return client.post(INVOKE, headers=headers | extra, json=event | changes)

        def reopen():
            nonlocal revision
            boot.update(bootstrap(client, PAGE)[1])
            revision = client.get(COMMANDS).json["revision"]

        replay.reopen = reopen
        yield send, replay


def recent(send, record, **changes):
    reply = send(RECENT, OPTIONS | dict(record=record) | changes)
    assert reply.status_code == 200, reply.json
    return reply.json["result"]


def test_all_failures_before_acquisition(workspace):
    send, replay = workspace
    replay.health.update(disk_free_bytes=1000, battery_percent=4)
    replay.field.device_manager.get_device("USB-A").connected = False
    replay.boards.start("busy", {})
    load = replay.field.load_settings
    replay.field.load_settings = lambda: {**load(), "uploads": {"auto_upload": True}}
    try:
        assert not send("drive.preflight", {"board": "USB-A"}).json["result"]["ok"]
        failures = " ".join(recent(send, "")["issues"])
        assert "uploads" not in failures
        for reason in ("32 MiB", "Battery", "already running", "Connect"):
            assert reason in failures
        assert replay.boards.status()["session_id"] == "busy"
        assert not replay.drive.running() and not replay.watch.running()
        replay.ingestor.feed.on.assert_called_once()
    finally:
        replay.boards.stop()


def test_rollback_and_reuse(workspace):
    send, replay = workspace
    other = replay.store.create("live", "Earlier")
    replay.reopen()
    data = preflight(send)
    decision = send("drive.begin", data).json["decision"]
    replay.watch.start(other.id)
    assert send("drive.begin", data, decision).status_code == 409
    assert not replay.ingestor.feed.handlers()
    assert recent(send, "")["inputs"] == {"boards": "free", "alerts": "busy"}
    replay.watch.stop()
    replay.reopen()
    record = start(send)
    assert replay.drive.start({"sources": ["boards"]}).id == record
    assert not send("drive.preflight", {"board": "USB-A"}).json["result"]["ok"]
    assert send("drive.monitor", {"record": "", "cursor": 0}).json["result"]["record"] == record
    assert replay.ingestor.feed.on.call_count == 2
    assert send("drive.halt").status_code == 200
    assert recent(send, "")["inputs"] == {"boards": "free", "alerts": "free"}


def test_receiver_clocks_loss_recovery_and_report(workspace):
    send, replay = workspace
    record = start(send)
    assert recent(send, record)["gps"]["reason"] == "missing"
    replay.tracker.update("$GPRMC,235959,A,4040.000,N,07400.000,W,4,20,311225,,,A*XX",
                          "receiver")
    assert not recent(send, record)["gps"]["usable"]
    replay.change("receiver")
    assert recent(send, record)["gps"]["reason"] == "finding_satellites"
    replay.change("fix")
    gps = recent(send, record)["gps"]
    assert gps["quality"] == "3d" and gps["usable"] and gps["satellites"] == 8
    assert gps["input"] == datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()
    assert gps["receipt"] == replay.time() - 3
    replay.change("loss")
    lost = recent(send, record, family="ble", preview="storage", position="high")
    assert lost["total"] == 2 and len(lost["rows"]) == 1
    assert not lost["rows"][0]["placed"] and not lost["gps"]["usable"]
    assert lost["sources"][0]["skipped"] == 1
    assert {w["code"] for w in lost["warnings"]} == {"position", "storage"}
    assert "02:00:" not in str(lost) and "do not display" not in str(lost)
    replay.change("recover")
    restored = recent(send, record, family="wifi", preview="position", storage="low")
    assert restored["recovery"] and not restored["warnings"]
    assert restored["total"] == 3 and len(restored["rows"]) == 2
    assert restored["counts"]["unplaced"] == 1 and restored["counts"]["placed"] == 2
    assert send("drive.finish", {"record": record}).status_code == 200
    assert send("drive.summary", {"record": record, "choice": 0}).json["result"]["rows"] == 3
    rows = replay.store.read(record, "observations", 0, 10).rows
    assert [row["lat"] is None for row in rows] == [False, True, False]
    assert all(row["received_at"] == row["heard_at"] for row in rows)


def test_live_eviction_is_not_recording_loss(workspace):
    send, replay = workspace
    record = start(send)
    replay.change("overflow")
    view = recent(send, record)
    assert view["evicted"] == 3 and view["counts"]["dropped"] == 0
    assert view["total"] == view["counts"]["unplaced"] == 2003
    assert len(view["rows"]) == 24 and view["rows"][0]["seq"] == 2003
    assert send("drive.finish", {"record": record}).status_code == 200
    assert send("drive.summary", {"record": record, "choice": 0}).json["result"]["rows"] == 2003


def test_family_limit_follows_filter_across_live_pages(workspace):
    send, replay = workspace
    record = start(send)
    for i in range(2080):
        kind = "ble_found" if i % 32 == 0 else "ap_found"
        replay.observe(kind, f"02:00:00:00:{i // 256:02X}:{i % 256:02X}")
    view = recent(send, record, family="ble")
    assert view["total"] == 2080 and view["evicted"] == 80
    assert [row["seq"] for row in view["rows"]] == [1 + i * 32 for i in range(64, 40, -1)]
    assert all(row["family"] == "ble" for row in view["rows"])
    assert recent(send, record, family="bt")["rows"] == []
    assert recent(send, record)["rows"][0]["seq"] == 2080


def test_elapsed_uses_the_recording_clock(workspace):
    send, replay = workspace
    record = start(send)
    replay.change("fix")
    replay.change("loss")
    assert recent(send, record)["elapsed"] == 26


def test_stale_or_invalid_view_is_refused(workspace):
    send, replay = workspace
    assert send("drive.begin", preflight(send), revision=-1).status_code == 409
    old = start(send)
    replay.change("end")
    replay.reopen()
    record = start(send)
    assert send(RECENT, OPTIONS | dict(record=old)).status_code == 409
    assert send(RECENT, OPTIONS | dict(record="")).status_code == 409
    for key in ("family", "storage", "position", "preview"):
        assert send(RECENT, OPTIONS | {"record": record, key: "unknown"}).status_code == 400
    assert replay.drive.state()["session"]["id"] == record


if __name__ == "__main__":
    with TemporaryDirectory() as folder, offline(Path(folder)) as (client, _, replay):
        print("ready", flush=True)
        for line in sys.stdin:
            message = json.loads(line)
            if "step" in message:
                replay.change(message["step"])
                result = {}
            else:
                path = message["path"]
                assert path.startswith("/work/assets/") or path in {
                    PAGE, COMMANDS, INVOKE, "/api/work/status", "/api/work/query", "/api/drive/warnings",
                }
                reply = client.open(**message)
                result = dict(status=reply.status_code, contentType=reply.content_type,
                              body=reply.get_data(as_text=True))
            print(json.dumps(result), flush=True)
