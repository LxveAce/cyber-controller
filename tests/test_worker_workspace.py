import ctypes
import threading
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from src.core.alerts import drive_watch
from src.core.drive.front import Front
from src.core.drive.recorder import DriveRecorder
from src.core.drive.store import SessionStore
from src.core.field.alert import Alert
from src.core.field.hub import FieldHub
from src.core.field.observation import Observation
from src.core.field.source import SourceRef
from tests.workspace.test_dispatch import factory, sign_in


def observation(when, name=""):
    return Observation.from_json(dict(
        kind="wifi", address="02:00:00:00:00:01", address_type="", name=name,
        auth="", band="", rssi=-50, rcois="", rssi_estimated=False,
        heard_at=when, received_at=when,
        source=SourceRef("host_wifi", "replay", via="", hops=None, air=False).to_json(),
    ))


@pytest.mark.parametrize("success", [True, False])
def test_windows_requests_below_normal_on_the_alert_thread(tmp_path, monkeypatch, success):
    monkeypatch.setattr(drive_watch, "sys", SimpleNamespace(platform="win32"))
    kernel = Mock()
    kernel.GetCurrentThread.side_effect = threading.get_native_id
    kernel.SetThreadPriority.return_value = int(success)
    pauses = Mock()
    monkeypatch.setattr(drive_watch, "sleep", pauses)
    hub = FieldHub()
    watch = drive_watch.DriveWatch(hub, dict, tmp_path)
    item = observation(100)
    with patch.object(ctypes, "WinDLL", return_value=kernel, create=True):
        watch.start("replay")
        try:
            for _ in range(33):
                hub.publish("observation", item)
        finally:
            assert watch.stop() is None
    assert watch._worker.native_id != threading.get_native_id()
    kernel.SetThreadPriority.assert_called_once_with(watch._worker.native_id, -1)
    assert pauses.call_count == (0 if success else 2)
    assert watch.status()["errors"] == 0


def test_macos_uses_background_qos_when_available(monkeypatch):
    monkeypatch.setattr(drive_watch, "sys", SimpleNamespace(platform="darwin"))
    request = Mock(return_value=0)
    with patch.object(ctypes, "CDLL", return_value=SimpleNamespace(pthread_set_qos_class_self_np=request)):
        assert drive_watch._lower_thread_priority()
    request.assert_called_once_with(0x09, 0)
    with patch.object(ctypes, "CDLL", return_value=SimpleNamespace()):
        assert not drive_watch._lower_thread_priority()


def test_denied_priority_yields_without_losing_drive_rows(tmp_path, monkeypatch):
    ready = threading.Event()
    release = threading.Event()
    yielded = threading.Event()
    resume = threading.Event()
    pauses = []

    def deny_priority(which, tid, priority):
        ready.set()
        release.wait(5)
        raise PermissionError

    scheduler = SimpleNamespace(PRIO_PROCESS=0, getpriority=Mock(return_value=2),
                                setpriority=Mock(side_effect=deny_priority))
    monkeypatch.setattr(drive_watch, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(drive_watch, "os", scheduler)

    def pause(seconds):
        pauses.append((watch._inbox.qsize(), seconds))
        yielded.set()
        resume.wait(5)

    monkeypatch.setattr(drive_watch, "sleep", pause)
    with factory() as app:
        client, _ = sign_in(app)
        field = app.extensions["cc_field"]
        field.load_settings = lambda: {"alerts": {"categories": ["mine"]}}
        store = SessionStore(tmp_path)
        session = store.create("live", "synthetic")
        recorder = DriveRecorder(store, session, None, {"row_policy": "full"}, None)
        watch = drive_watch.DriveWatch(field.hub, field.load_settings, tmp_path, front=Front(store, None, ""))
        field._services["alert_watch"] = watch
        field.hub.subscribe("observation", recorder.on_observation)
        field.hub.subscribe("alert", recorder.on_alert)
        now = session.started_at
        urgent = Alert(
            id="urgent", time_utc=now, category="mine", label="Test alert", confidence="high",
            evidence=("Synthetic record",), transport="wifi", key="urgent", name="", vendor="",
            rssi_peak=-50, count=1, first_seen=now, last_seen=now, sources=(), receiver=None,
            priority=100, state="new", incident="", session_id=session.id,
        )
        try:
            assert watch.start(session.id)["ok"]
            assert ready.wait(5)
            scheduler.getpriority.assert_called_once_with(0, watch._worker.native_id)
            scheduler.setpriority.assert_called_once_with(0, watch._worker.native_id, 7)
            for name in ("", "Routine"):
                item = observation(now, name)
                for _ in range(300):
                    field.hub.publish("observation", item)
            field.hub.publish("detector", replace(urgent, session_id="other"))
            field.hub.publish("detector", urgent)
            assert client.get("/api/alerts/state").json["dropped"] == 600 - 496
            release.set()
            assert yielded.wait(5)
            field.hub.publish("observation", observation(now + 1))
            recorder.checkpoint()
            assert len(store.read(session.id, "observations", 0, 1000).rows) == 601
            assert not watch.feed().rows
        finally:
            release.set()
            resume.set()
            stopped = watch.stop()
            saved = recorder.finish(keep=True)

        assert stopped is None
        assert field.hub.callback_errors == 0
        assert saved.counts["alerts"] == 1 and saved.counts["dropped"] == 0
        assert [remaining for remaining, _ in pauses] == list(range(497 - 16, 0, -16))
        assert all(seconds > 0 for _, seconds in pauses)
        assert list(recorder.evidence.entries()) == [urgent]
        feed = client.get("/api/alerts/feed").json
        assert feed["input_dropped"] == 105 and feed["dropped"] == 0
        assert feed["errors"] == 0 and feed["evidence_saved"] == 1
        assert [row["key"] for row in feed["rows"]] == ["urgent"]
        assert client.get("/api/alerts/feed?limit=0").status_code == 400

        monkeypatch.setattr(drive_watch, "os", SimpleNamespace())
        next_session = store.create("live", "next")
        next_item = observation(next_session.started_at)
        pauses.clear()
        assert watch.start(next_session.id)["ok"]
        try:
            for _ in range(16):
                field.hub.publish("observation", next_item)
        finally:
            assert watch.stop() is None
        assert len(pauses) == 1
        assert client.get("/api/alerts/state").json["dropped"] == 0
