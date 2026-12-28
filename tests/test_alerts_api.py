import struct
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from unittest.mock import MagicMock

import pytest

from src.core.alerts import drive_watch
from src.core.alerts.finder import Radio
from src.core.field.alert import Alert
from src.core.field.files import LiveRing
from src.core.field.observation import Observation
from src.core.field.source import SourceRef
from src.core.geo.position import PositionService
from src.ui.web import alerts_api
from src.ui.web.app import create_app


@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_ALERTS_DIR", str(tmp_path))
    app, _ = create_app(MagicMock(), MagicMock(), MagicMock(), MagicMock(), desktop_token="once")
    ctx = app.extensions["cc_field"]
    settings = {"alerts": {}}
    ctx.load_settings = lambda: settings
    monkeypatch.setattr(alerts_api.app_settings, "read_settings", lambda:
                        alerts_api.app_settings.Reading(settings, frozenset(), frozenset(), False))
    ctx.patch_settings = lambda patch: settings["alerts"].update(patch["alerts"])
    client = app.test_client()
    try:
        assert client.get("/desktop-auth?token=once").status_code == 302
        with client.session_transaction() as session:
            headers = {"X-CSRF-Token": session["csrf"]}
        yield client, headers, ctx
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()


def test_a_hunt_begun_in_the_workspace_reads_through_the_older_view(web, monkeypatch):
    client, _, ctx = web
    monkeypatch.setattr(PositionService, "nearest", lambda self, at: None)
    finder = ctx.service("finder")
    finder.begin(Radio("bluetooth", "", "A4:C1:38:0B:22:7F"))
    now = time.time()
    ctx.hub.publish("observation", Observation.ble(
        address="A4:C1:38:0B:22:7F", address_type="public", name="Beacon", rssi=-60,
        heard_at=now, received_at=now, source=SourceRef("host_ble", "default")))
    data = client.get("/api/alerts/finder").json
    assert {"key", "address", "state", "level", "word", "rssi", "smoothed", "peak", "age_s", "trend", "trace",
            "trail", "sources", "next_cursor", "history"} <= data.keys()
    assert (data["key"], data["address"], data["state"], data["rssi"]) == (
        "A4:C1:38:0B:22:7F", "A4:C1:38:0B:22:7F", "live", -60)
    source, = data["sources"]
    assert (source["name"], source["rssi"], source["rate"]) == ("host_ble:default", -60, 0.1)
    assert source["age_s"] < 5


def test_scheduled_feed_keeps_the_temporary_timer_separate(web, monkeypatch):
    client, headers, ctx = web
    watch = ctx.service("alert_watch")
    watch.load_settings = ctx.load_settings
    ctx.patch_settings({"alerts": {"quiet_hours": dict(enabled=True, start="22:00", end="06:00", days=[0])}})
    clock = MagicMock()
    monkeypatch.setattr(drive_watch, "time", clock)
    clock.time.return_value = datetime(2026, 1, 5, 23).timestamp()
    feed = client.get("/api/alerts/feed").json
    assert not feed["quiet"] and feed["quiet_seconds"] == 0
    assert feed["quiet_hours_until"] == "2026-01-06 06:00"
    clock.time.return_value = datetime(2026, 1, 6, 5).timestamp()
    for enabled in (True, False):
        reply = client.post("/api/alerts/quiet", headers=headers, json={"quiet": enabled}).json
        assert reply["quiet"] is enabled and reply["temporary_quiet"] is enabled
        assert reply["quiet_hours_until"] == "06:00"
        assert (reply["quiet_seconds"] > 0) is enabled


@pytest.mark.parametrize("list_name", ["skip", "watch"])
def test_unreviewed_list_save_cannot_replace_damaged_entries(web, list_name):
    client, headers, ctx = web
    damaged = ["Lab", "lab", "Other"]
    ctx.patch_settings({"alerts": {"skip": damaged}})
    assert client.get("/api/alerts/lists").json["unreadable"] == ["skip"]
    response = client.post("/api/alerts/lists", json={list_name: ["New"]}, headers=headers)
    assert response.status_code == 409
    assert "Notifications in the workspace" in response.json["error"]
    assert ctx.load_settings()["alerts"] == {"skip": damaged}


def test_quiet_and_dismiss_preserve_feed_and_redact_export(web):
    client, headers, ctx = web
    watch = ctx.service("alert_watch")
    watch._history = LiveRing(2)
    for key in ("first", "second", "third"):
        watch._history.add(Alert(
            id=key, time_utc=10, category="mine", label="My alert", confidence="high",
            evidence=("private",), transport="wifi", key="private", name="=private", vendor="",
            rssi_peak=-70, count=1, first_seen=10, last_seen=10, sources=(), receiver=None,
            priority=10, state="new", incident="", session_id="drive"))
    assert client.application.test_client().get("/api/alerts/feed").status_code == 401
    assert client.post("/api/alerts/quiet", json={"quiet": True}).status_code == 403
    quiet = client.post("/api/alerts/quiet", json={"quiet": True}, headers=headers).json
    assert quiet["quiet"] and 599 <= quiet["quiet_seconds"] <= 600
    assert client.post("/api/alerts/second/dismiss", headers=headers).status_code == 200
    first = client.get("/api/alerts/feed?limit=1").json
    assert first["next_cursor"] == 2 and first["dropped"] == 1
    assert first["rows"][0]["state"] == "dismissed"
    assert client.get("/api/alerts/feed?cursor=2").json["rows"][0]["id"] == "third"
    assert len(client.get("/api/alerts/feed?cursor=2&session_id=old").json["rows"]) == 2
    assert b"private" not in client.get("/api/alerts/evidence/export").data
    assert b"'=private" in client.get("/api/alerts/evidence/export?addresses=1&format=csv").data
    assert not client.post("/api/alerts/quiet", json={"quiet": False}, headers=headers).json["quiet"]


def test_personal_lists_and_preferences_are_bounded(web):
    client, headers, _ = web
    for invalid in (["x", "X"], ["a" * 33], list("abcdefghi")):
        assert client.post("/api/alerts/lists", json={"watch": invalid}, headers=headers).status_code == 400
    assert client.post("/api/alerts/lists", json={"watch": ["Local*"]}, headers=headers).status_code == 200
    client.post("/api/alerts/lists", json={"skip": ["Other"]}, headers=headers)
    assert client.get("/api/alerts/lists").json == {"watch": ["Local*"], "skip": ["Other"]}
    for invalid in ({"volume": "max"}, {"sounds": {"mine": "my:missing"}}, {"categories": ["unknown"]}):
        assert client.post("/api/alerts/prefs", json=invalid, headers=headers).status_code == 400


def test_device_views_use_existing_services_and_reject_invalid_controls(web):
    client, headers, _ = web
    assert client.get("/api/alerts/recon/devices?view=all&sort=signal").json["rows"] == []
    assert client.get("/api/alerts/recon/devices/missing").status_code == 404
    assert client.get("/api/alerts/finder").json["state"] == "listening"
    assert client.post("/api/alerts/finder", json={"action": "trim", "amount": True},
                       headers=headers).status_code == 400


def wav(samples):
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(samples), b"WAVE", b"fmt ",
                       16, 1, 1, 22050, 44100, 2, 16, b"data", len(samples)) + samples


def test_removing_a_clip_keeps_a_concurrent_sound_choice(web, monkeypatch):
    client, headers, ctx = web
    ctx.patch_settings({"alerts": {"sounds": {"mine": "my:bell"}}})
    monkeypatch.setattr(alerts_api, "_clips", lambda: ["bell"])
    lock = alerts_api.app_settings._WRITE_LOCK

    def change_other_sound():
        if not lock.acquire(blocking=False):
            return False
        try:
            sounds = ctx.load_settings()["alerts"]["sounds"]
            ctx.patch_settings({"alerts": {"sounds": sounds | {"drone": "ping"}}})
            return True
        finally:
            lock.release()

    changed = False
    with ThreadPoolExecutor(max_workers=1) as pool:
        def remove(path, *, reason):
            nonlocal changed
            changed = pool.submit(change_other_sound).result(timeout=10)

        monkeypatch.setattr(alerts_api.files, "remove_file", remove)
        response = client.delete("/api/alerts/sounds/bell", headers=headers)
        assert response.status_code == 200
        if not changed:
            assert pool.submit(change_other_sound).result(timeout=10)
    assert ctx.load_settings()["alerts"]["sounds"] == {"drone": "ping"}


def test_clip_removal_reads_assignments_after_taking_the_settings_lock(web, monkeypatch):
    client, headers, ctx = web
    ctx.patch_settings({"alerts": {"sounds": {"mine": "my:bell"}}})
    monkeypatch.setattr(alerts_api, "_clips", lambda: ["bell"])
    monkeypatch.setattr(alerts_api.files, "remove_file", MagicMock())
    lock = alerts_api.app_settings._WRITE_LOCK

    class EditBeforeLock:
        def __enter__(self):
            ctx.patch_settings({"alerts": {"sounds": {"mine": "my:bell", "drone": "ping"}}})
            lock.acquire()

        def __exit__(self, *args):
            lock.release()

    monkeypatch.setattr(alerts_api.app_settings, "_WRITE_LOCK", EditBeforeLock())
    assert client.delete("/api/alerts/sounds/bell", headers=headers).status_code == 200
    assert ctx.load_settings()["alerts"]["sounds"] == {"drone": "ping"}


def test_wav_upload_uses_header_and_its_own_limit(web, monkeypatch):
    client, headers, _ = web
    url = "/api/alerts/sounds?name=bell"
    data = wav(b"\x00\x10" * 150000)
    assert client.post(url, data=data, content_type="audio/wav").status_code == 403
    for bad in (b"RIFF", wav(b"\0" * 128), data[:-2]):
        assert client.post(url, headers=headers, data=bad, content_type="audio/wav").status_code == 400
    assert client.post(url, headers=headers, data=b"x" * 2097153, content_type="audio/wav").status_code == 413
    assert client.post("/api/alerts/sounds?name=../bell", headers=headers,
                       data=data, content_type="audio/wav").status_code == 400
    assert client.post(url, headers=headers, data=data, content_type="audio/wav").status_code == 201
    assert client.post(url, headers=headers, data=data, content_type="audio/wav").status_code == 409
    sound = client.get("/api/alerts/sounds/bell")
    assert sound.data == data and sound.mimetype == "audio/wav"
    assert sound.headers["Cross-Origin-Resource-Policy"] == "same-origin"
    client.post("/api/alerts/prefs", json={"sounds": {"mine": "my:bell"}}, headers=headers)
    assert client.get("/api/alerts/sounds").json["rows"][0]["used_by"] == ["mine"]
    remove = MagicMock(side_effect=OSError)
    monkeypatch.setattr(alerts_api.files, "remove_file", remove)
    assert client.delete("/api/alerts/sounds/bell", headers=headers).status_code == 503
    assert client.get("/api/alerts/prefs").json["prefs"]["sounds"] == {"mine": "my:bell"}
    remove.side_effect = None
    assert client.delete("/api/alerts/sounds/bell", headers=headers).status_code == 200
    assert client.get("/api/alerts/prefs").json["prefs"]["sounds"] == {}
