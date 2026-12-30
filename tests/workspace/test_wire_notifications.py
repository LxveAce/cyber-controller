"""Signed-in notification edits with isolated storage and no alert delivery."""

import json
import os
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from src.config import settings
from src.core.alerts import drive_watch, quiet_hours
from src.core.alerts.classify import Verdict
from src.core.alerts.drive_watch import DriveWatch
from src.core.alerts.evidence_log import EvidenceLog
from src.core.drive.front import Front
from src.core.drive.store import SessionStore
from src.core.field.source import SourceRef
from src.ui.web.workspace.handlers import parity_alert_audio, survey_session, wire_notifications
from tests.workspace.test_dispatch import INVOKE
from tests.workspace.test_route_policy import command, confirm
from tests.workspace.test_wire_appearance import workspace

MONDAY = datetime(2026, 1, 5, 22, 30, tzinfo=timezone.utc)
NIGHT = dict(enabled=True, start="22:00", end="06:00", days=[0])
DAY = dict(enabled=True, start="09:00", end="12:00", days=[1, 3])


@contextmanager
def offline(root):
    with (patch.dict(os.environ, CC_DATA_DIR=str(root)),
          workspace(root) as (app, client, headers),
          patch.object(wire_notifications, "_now", return_value=MONDAY)):
        field = app.extensions["cc_field"]
        hub = Mock()
        hub.publish.side_effect = AssertionError("Unexpected delivery")
        store = SessionStore(root)
        field._services["drive_store"] = store
        watch = DriveWatch(hub, field.load_settings, root, field.patch_settings, front=Front(store, None, ""))
        field._services["alert_watch"] = watch
        with (patch.object(watch, "start", side_effect=AssertionError) as start,
              patch.object(watch, "set_lists", wraps=watch.set_lists) as changes):
            yield client, headers, changes
            start.assert_not_called()
            hub.publish.assert_not_called()
            assert not watch.feed().rows and not watch.running()


@pytest.fixture
def desktop(tmp_path):
    with offline(tmp_path) as opened:
        yield opened


def edit(desktop, action, **request):
    client, headers, changes = desktop
    event = command(client, "notifications." + action, request)
    count = changes.call_count
    review = client.post(INVOKE, headers=headers, json=event)
    assert changes.call_count == count
    reply = confirm(client, headers, event, review)
    assert reply.status_code == 200, reply.json
    result = reply.json["result"]
    assert result["written"] and result["watch"] == result["skip"] == "[withheld]"
    assert request["entry"] not in reply.get_data(as_text=True)
    assert changes.call_count == count + 1
    assert confirm(client, headers, event, review).status_code in (403, 409)
    assert changes.call_count == count + 1
    return result


def test_drive_choices_and_banner(desktop):
    client, headers, changes = desktop
    load = command(client, "notifications.load", {})
    initial = client.post(INVOKE, headers=headers, json=load).json["result"]
    kinds = initial["kinds"]
    assert len(kinds) == 22 and sum(row["default"] for row in kinds) == 5
    event = command(client, "notifications.save", {})
    choices = [(False, "top", ["ring"]), (True, "bottom", ["tile", "mine"])]
    for enabled, position, categories in choices:
        data = dict(initial["prefs"], enabled=enabled, placement=position,
                    categories=json.dumps(categories), sounds="{}", mute="[]")
        event["request"] = data
        review = client.post(INVOKE, headers=headers, json=event)
        assert confirm(client, headers, event, review).json["result"]["written"]
        stored = settings.load_settings()["alerts"]
        assert (stored["enabled"], stored["placement"], stored["categories"]) == (
            enabled, position, categories)
    for invalid in ({"placement": "left"}, {"categories": "[]"}, {"categories": '["other"]'}):
        bad = client.post(INVOKE, headers=headers, json=dict(event, request=data | invalid))
        assert bad.status_code == 400
    before = settings.load_settings()["alerts"]
    review = client.post(INVOKE, headers=headers, json=event)
    settings.patch_settings({"alerts": {"placement": "top"}})
    assert confirm(client, headers, event, review).status_code in (403, 409)
    assert settings.load_settings()["alerts"] == before | {"placement": "top"}
    changes.assert_not_called()


def test_personal_rules_and_capacity(desktop):
    settings.patch_settings({"alerts": {"watch": [f"Lab {i}" for i in range(5)]}})
    for index, (entry, kind) in enumerate([("Desk", "Name"), ("Room-?", "Pattern"),
                                           ("02:00:00:00:00:01", "Address")]):
        result = edit(desktop, "add", list="watch", entry=entry)
        assert result["count"] == 6 + index and result["type"] == kind
    client, headers, changes = desktop
    original = client.get("/api/alerts/lists").json
    assert len(original["watch"]) == 8
    for action, data in [("add", {}), ("replace", {"oldest": "Lab 4"})]:
        request = dict(list="watch", entry="Extra", **data)
        event = command(client, "notifications." + action, request)
        assert client.post(INVOKE, headers=headers, json=event).status_code in (400, 409)
    assert changes.call_count == 3 and client.get("/api/alerts/lists").json == original
    assert edit(desktop, "remove", list="watch", entry="Desk")["count"] == 7


def test_silence_replacement_preserves_records(desktop, tmp_path):
    client, headers, changes = desktop
    store = SessionStore(tmp_path)
    session = store.create("live", "Saved example")
    rows_seen = [{"name": "Bench", "count": 3}]
    store.append(session.id, "observations", rows_seen)
    survey = store.session_dir(session.id) / "observations.jsonl"
    record = survey.read_bytes()
    rows = [f"Quiet {i}" for i in range(32)]
    settings.patch_settings({"alerts": {"watch": ["Bench"], "skip": rows},
                             "drive": {"ignore": ["Other"]}})
    data = dict(list="skip", entry="Bench")
    event = command(client, "notifications.add", data)
    assert client.post(INVOKE, headers=headers, json=event).status_code == 409
    event = command(client, "notifications.replace", dict(data, oldest="Quiet 1"))
    assert client.post(INVOKE, headers=headers, json=event).status_code == 409
    changes.assert_not_called()
    result = edit(desktop, "replace", **data, oldest=rows[-1])
    assert result["count"] == 32
    expected = {"watch": ["Bench"], "skip": ["Bench", *rows[:-1]]}
    assert client.get("/api/alerts/lists").json == expected
    assert edit(desktop, "remove", **data)["count"] == 31
    assert client.get("/api/alerts/lists").json == {"watch": ["Bench"], "skip": rows[:-1]}
    assert survey.read_bytes() == record
    assert store.read(session.id, "observations", 0, 10).rows == rows_seen
    assert settings.load_settings()["drive"]["ignore"] == ["Other"]


@pytest.mark.parametrize("target, entry", [
    ("watch", " "), ("watch", "ab\ncd"), ("watch", "a" * 33), ("skip", "a" * 65),
    ("ignore", "Desk"), ("watch", "STRASSE"),
])
def test_invalid_entries_never_reach_engine(desktop, target, entry):
    client, headers, changes = desktop
    settings.patch_settings({"alerts": {"watch": ["Straße"]}})
    event = command(client, "notifications.add", dict(list=target, entry=entry))
    assert client.post(INVOKE, json=event, headers=headers).status_code == 400
    changes.assert_not_called()


def test_stale_denied_and_changed_scope(desktop):
    assert set(wire_notifications.bind(None)) == {
        "notifications.add", "notifications.remove", "notifications.replace",
        "notifications.hours", "notifications.saveHours"}
    client, headers, changes = desktop
    event = command(client, "notifications.add", dict(list="watch", entry="Desk"))
    assert client.post(INVOKE, json=event).status_code == 403
    for invalid in (dict(revision=-1), dict(registryRevision="expired")):
        assert client.post(INVOKE, json=event | invalid, headers=headers).status_code == 409
    with patch("src.ui.web.workspace.kit.dispatch.made_here", return_value=False):
        remote = command(client, "notifications.add", event["request"])
        assert client.post(INVOKE, json=remote, headers=headers).status_code == 403
    review = client.post(INVOKE, json=event, headers=headers)
    altered = dict(event, request=dict(list="skip", entry="Desk"))
    assert confirm(client, headers, altered, review).status_code == 403
    review = client.post(INVOKE, json=event, headers=headers)
    settings.patch_settings({"alerts": {"skip": ["Other"]}})
    assert confirm(client, headers, event, review).status_code in (403, 409)
    changes.assert_not_called()
    assert client.get("/api/alerts/lists").json == {"watch": [], "skip": ["Other"]}


@pytest.mark.parametrize("instant, active, change", [
    ("2026-01-05T21:59:59", False, "2026-01-05T22:00"),
    ("2026-01-05T22:00:00", True, "2026-01-06T06:00"),
    ("2026-01-06T05:59:59", True, "2026-01-06T06:00"),
    ("2026-01-06T06:00:00", False, "2026-01-12T22:00"),
    ("2026-01-06T23:00:00", False, "2026-01-12T22:00"),
])
def test_local_start_day_and_edges(instant, active, change):
    now = datetime.fromisoformat(instant).replace(tzinfo=timezone.utc)
    assert quiet_hours.timing(NIGHT, now) == (active, change + "+00:00")


class NewYork2026(tzinfo):
    standard = timedelta(hours=-5)
    hour = timedelta(hours=1)
    gap = datetime(2026, 3, 8, 2)
    repeat = datetime(2026, 11, 1, 1)

    def fromutc(self, dt):
        standard = dt.replace(tzinfo=None) + self.standard
        if self.gap <= standard < self.repeat:
            return (standard + self.hour).replace(tzinfo=self)
        repeated = self.repeat <= standard < self.repeat + self.hour
        return standard.replace(tzinfo=self, fold=int(repeated))

    def dst(self, dt):
        local = dt.replace(tzinfo=None)
        if self.gap <= local < self.gap + self.hour:
            return self.hour if dt.fold else timedelta(0)
        if self.repeat <= local < self.repeat + self.hour:
            return timedelta(0) if dt.fold else self.hour
        return self.hour if self.gap <= local < self.repeat else timedelta(0)

    def utcoffset(self, dt):
        return self.standard + self.dst(dt)


@pytest.mark.parametrize("utc, start, end, active, change", [
    ("2026-03-08T06:59", "02:15", "03:30", False, "2026-03-08T03:00-04:00"),
    ("2026-03-08T07:00", "02:15", "03:30", True, "2026-03-08T03:30-04:00"),
    ("2026-11-01T05:50", "01:30", "02:00", True, "2026-11-01T01:00-05:00"),
    ("2026-11-01T06:00", "01:30", "02:00", False, "2026-11-01T01:30-05:00"),
])
def test_skipped_and_repeated_local_minutes(tmp_path, utc, start, end, active, change):
    now = datetime.fromisoformat(utc + "+00:00").astimezone(NewYork2026())
    hours = dict(NIGHT, days=[6], start=start, end=end)
    assert quiet_hours.timing(hours, now) == (active, change)
    watch = _watch(tmp_path, hours)
    with (patch.object(drive_watch, "time") as clock,
          patch.object(drive_watch, "datetime", wraps=datetime) as local):
        local.fromtimestamp.side_effect = lambda stamp, tz=None: datetime.fromtimestamp(stamp, now.tzinfo)
        clock.time.return_value = now.timestamp()
        assert _notice(watch, 1) == ("silenced" if active else "new")


def _watch(tmp_path, hours):
    saved = {"alerts": {"quiet_hours": hours, "categories": ["mine", "ring"]}}
    watch = DriveWatch(Mock(), lambda: saved, tmp_path)
    watch._settings = watch.load_settings()["alerts"]
    watch._evidence = []
    return watch


def _notice(watch, number, category="mine", *, when=None, source=None):
    watch._consider("ble", f"02:00:00:00:00:{number:02X}", "Example", -55, when or 100.0 + number,
                    source, [Verdict(category, "Example", "high", "Example")], None, "public")
    channel, alert = watch.hub.publish.call_args.args
    assert channel == "alert"
    assert watch.feed().rows[-1]["state"] == alert.state == watch._evidence[-1].state
    return alert.state


@pytest.mark.parametrize("temporary", [False, True])
@pytest.mark.parametrize("instant, scheduled", [
    ("2026-01-05T21:59:59", False), ("2026-01-05T22:00:00", True),
    ("2026-01-06T05:59:59", True), ("2026-01-06T06:00:00", False),
    ("2026-01-06T23:00:00", False),
])
def test_watch_combines_schedule_and_temporary_quiet(tmp_path, temporary, instant, scheduled):
    watch = _watch(tmp_path, NIGHT)
    with patch.object(drive_watch, "time") as clock:
        clock.time.return_value = datetime.fromisoformat(instant).timestamp()
        if temporary:
            watch.quiet(10)
        assert _notice(watch, 1) == ("silenced" if temporary or scheduled else "new")
        watch.quiet(0)
        assert _notice(watch, 2, "ring") == ("silenced" if scheduled else "new")
    assert watch.hub.publish.call_count == 2


@pytest.mark.parametrize("temporary", [False, True])
def test_first_sighting_after_quiet_announces_once(tmp_path, temporary):
    watch = _watch(tmp_path, None if temporary else NIGHT)
    with patch.object(drive_watch, "time") as clock:
        def hear(hour, minute):
            clock.time.return_value = datetime(2026, 1, 6, hour, minute).timestamp()
            return _notice(watch, 1, when=clock.time.return_value)

        clock.time.return_value = datetime(2026, 1, 6, 5, 30).timestamp()
        if temporary:
            watch.quiet(30)
        assert hear(5, 31) == hear(5, 50) == "silenced"
        assert len(watch.feed().rows) == 1
        assert hear(6, 30) == hear(7, 0) == hear(9, 0) == "new"
        assert [row["state"] for row in watch.feed().rows] == ["silenced", "new"]
        assert _notice(watch, 2, when=clock.time.return_value) == "new"


def test_held_alert_saves_evidence_without_counting_as_suppressed(tmp_path):
    watch = _watch(tmp_path, NIGHT)
    watch._evidence = EvidenceLog(tmp_path / "alerts.jsonl")
    watch._recorder = Mock()
    with patch.object(drive_watch, "time") as clock:
        def hear(hour, minute):
            now = datetime(2026, 1, 6, hour, minute).timestamp()
            clock.time.return_value = now
            watch._consider("ble", "02:00:00:00:00:01", "Example", -55, now, None,
                            [Verdict("mine", "Example", "high", "Example")], None, "public")
            return watch.status()

        first = hear(5, 31)
        assert first["alerts"] == first["evidence_saved"] == 1
        assert first["delayed"] == first["dropped"] == first["suppressed"] == 0
        held = hear(5, 50)
        assert held["alerts"] == 1 and held["evidence_saved"] == 2 and held["suppressed"] == 0
        assert hear(6, 0)["suppressed"] == 0
        assert [row["state"] for row in watch.feed().rows] == ["silenced", "new"]
        watch._recorder.count_alerts.assert_not_called()
        repeat = hear(6, 1)
        assert repeat["alerts"] == 2 and repeat["evidence_saved"] == 4 and repeat["suppressed"] == 1
        watch._recorder.count_alerts.assert_called_once_with(suppressed=1)


def test_heard_only_during_quiet_stays_one_silenced_row(tmp_path):
    watch = _watch(tmp_path, NIGHT)
    with patch.object(drive_watch, "time") as clock:
        clock.time.return_value = datetime(2026, 1, 6, 5, 31).timestamp()
        assert _notice(watch, 1) == _notice(watch, 1) == "silenced"
        clock.time.return_value += 3600
        assert [row["state"] for row in watch.feed().rows] == ["silenced"]
        assert all(call.args[1].state == "silenced" for call in watch.hub.publish.call_args_list)


def test_other_source_after_quiet_starts_a_new_row(tmp_path):
    watch = _watch(tmp_path, NIGHT)
    with patch.object(drive_watch, "time") as clock:
        for second, expected in [(-2, "silenced"), (-1, "silenced"), (0, "new")]:
            clock.time.return_value = datetime(2026, 1, 6, 6).timestamp() + second
            source = SourceRef("host_ble", f"source{second}", via="", hops=None, air=False)
            assert _notice(watch, 1, when=clock.time.return_value, source=source) == expected
        assert [row["state"] for row in watch.feed().rows] == ["silenced", "new"]


def test_schedule_controls_survey_tones_and_audio_cues_before_a_drive(desktop):
    client, _, _ = desktop
    field = client.application.extensions["cc_field"]
    settings.patch_settings({"alerts": {"quiet_hours": NIGHT, "survey_audio": True}})
    recon = Mock()
    recon.state.return_value = {"history": [{"category": "mine", "state": "new"}]}
    field._services.update(recon=recon, drive=None)
    with patch.object(drive_watch, "time") as clock:
        for hour, expected in [(5, True), (6, False)]:
            clock.time.return_value = datetime(2026, 1, 6, hour, 31).timestamp()
            policy = survey_session._policy(field, field.load_settings())
            cue, = parity_alert_audio._current(field)["cues"]
            assert (not policy["tones"], "Quiet mode" in cue["reason"]) == (expected, expected)


def test_watch_keeps_held_records_without_replaying_them(tmp_path):
    watch = _watch(tmp_path, NIGHT)
    with patch.object(drive_watch, "time") as clock:
        clock.time.return_value = datetime(2026, 1, 6, 5, 55).timestamp()
        assert _notice(watch, 1) == "silenced"
        watch.quiet(10)
        clock.time.return_value += 300
        assert _notice(watch, 2) == "silenced"
        clock.time.return_value += 300
        assert _notice(watch, 3) == "new"
    assert [row["state"] for row in watch.feed().rows] == ["silenced", "silenced", "new"]
    assert watch.hub.publish.call_count == 3


@pytest.mark.parametrize("hours", [None, {}, dict(NIGHT, enabled=False), dict(NIGHT, days=[True])])
def test_disabled_or_damaged_schedule_cannot_hide_alerts(tmp_path, hours):
    watch = _watch(tmp_path, hours)
    with patch.object(drive_watch, "time") as clock:
        clock.time.return_value = datetime(2026, 1, 5, 23).timestamp()
        assert _notice(watch, 1) == "new"
        watch.quiet(10)
        assert _notice(watch, 2) == "silenced"


def _request(hours, revision):
    return dict(hours, days=json.dumps(hours["days"]), revision=revision)


def test_remote_quiet_hours_save_refused(desktop):
    client, headers, _ = desktop
    load = command(client, "notifications.hours", {})
    revision = client.post(INVOKE, headers=headers, json=load).json["result"]["revision"]
    with patch("src.ui.web.workspace.kit.dispatch.made_here", return_value=False):
        event = command(client, "notifications.saveHours", _request(NIGHT, revision))
        assert client.post(INVOKE, json=event, headers=headers).status_code == 403
    assert "quiet_hours" not in settings.load_settings()["alerts"]


@pytest.mark.parametrize("bad", [
    "night", 1, [0], {"enabled": True}, dict(NIGHT, future=True),
    dict(NIGHT, start="06:00"), dict(NIGHT, days=[0.0]),
])
def test_repair_unreadable_hours(desktop, tmp_path, bad):
    client, headers, _ = desktop
    settings.patch_settings({"alerts": {"quiet_hours": bad}})
    load = command(client, "notifications.hours", {})
    with patch.object(drive_watch, "time") as clock:
        clock.time.return_value = datetime(2026, 1, 5, 23).timestamp()
        assert _notice(_watch(tmp_path, bad), 1) == "new"
    response = client.post(INVOKE, headers=headers, json=load)
    assert response.status_code == 200
    current = response.json["result"]
    assert current["unreadable"] and current["hours"] == quiet_hours.DEFAULT_HOURS
    save = dict(load, id="notifications.saveHours", request=_request(NIGHT, current["revision"]))
    review = client.post(INVOKE, headers=headers, json=save)
    settings.patch_settings({"alerts": {"quiet_hours": "changed"}})
    assert confirm(client, headers, save, review).status_code == 409
    settings.patch_settings({"alerts": {"quiet_hours": bad}})
    review = client.post(INVOKE, headers=headers, json=save)
    result = confirm(client, headers, save, review).json["result"]
    assert result["written"] and not result["unreadable"]
    assert settings.load_settings()["alerts"]["quiet_hours"] == NIGHT


@pytest.mark.parametrize("bad", [[" Desk "], "desk", ["Lab", "lab"]])
def test_repair_bad_list_preserves_other_list(desktop, bad):
    client, headers, _ = desktop
    settings.patch_settings({"alerts": {"watch": bad, "skip": ["Other"]}})
    assert client.get("/api/alerts/lists").json == {
        "watch": [], "skip": ["Other"], "unreadable": ["watch"]}
    event = command(client, "notifications.add", dict(list="watch", entry="New"))
    review = client.post(INVOKE, headers=headers, json=event)
    assert "My alerts could not be read" in review.json["consequences"]
    settings.patch_settings({"alerts": {"watch": ["changed "]}})
    assert confirm(client, headers, event, review).status_code in (403, 409)
    edit(desktop, "add", list="watch", entry="New")
    assert client.get("/api/alerts/lists").json == {"watch": ["New"], "skip": ["Other"]}


@pytest.mark.parametrize("key", ["watch", "skip"])
def test_changed_damage_requires_another_review(desktop, key, caplog):
    client, headers, changes = desktop
    first = "private-damaged-value"
    settings.patch_settings({"alerts": {key: first}})
    legacy = client.post("/api/alerts/lists", json={"watch": ["New"]}, headers=headers)
    assert legacy.status_code == 409
    assert "Notifications in the workspace" in legacy.json["error"]
    event = command(client, "notifications.add", dict(list=key, entry="New"))
    review = client.post(INVOKE, headers=headers, json=event)
    before = settings.read_settings()
    settings.patch_settings({"alerts": {key: {"other": first}}})
    reply = confirm(client, headers, event, review)
    assert reply.status_code in (403, 409)
    changes.assert_not_called()
    after = settings.read_settings()
    assert before.values == after.values
    assert before.digests.keys() == after.digests.keys() == {"alerts." + key}
    assert before.digests != after.digests
    visible = [repr(before), repr(after), caplog.text, settings.rejected_words(),
               *(r.get_data(as_text=True) for r in (legacy, review, reply, client.get("/api/alerts/lists")))]
    for output in visible:
        assert first not in output
        for digest in [*before.digests.values(), *after.digests.values()]:
            assert digest.hex() not in output and repr(digest) not in output


def test_unreadable_assignments_keep_the_clip(desktop):
    client, headers, _ = desktop
    client.application.extensions["cc_field"].load_settings = settings.load_settings
    settings.patch_settings({"alerts": {"sounds": 3}})
    api = parity_alert_audio.alerts_api
    with patch.object(api, "_clips", return_value=["bell"]), patch.object(api, "remove_clip") as remove:
        assert client.delete("/api/alerts/sounds/bell", headers=headers).status_code == 409
        remove.assert_not_called()


def test_unrelated_damage_does_not_expire_a_list_review(desktop):
    client, headers, changes = desktop
    settings.patch_settings({"alerts": {"sounds": 3}})
    event = command(client, "notifications.add", dict(list="watch", entry="New"))
    review = client.post(INVOKE, headers=headers, json=event)
    settings.patch_settings({"alerts": {"sounds": 4}})
    assert confirm(client, headers, event, review).status_code == 200
    changes.assert_called_once()


def test_reviewed_changes_apply_to_the_open_watch(desktop, tmp_path):
    client, headers, _ = desktop
    watch = _watch(tmp_path, None)
    client.application.extensions["cc_field"]._services["alert_watch"] = watch
    load = command(client, "notifications.hours", {})
    current = client.post(INVOKE, headers=headers, json=load).json["result"]
    with patch.object(drive_watch, "time") as clock:
        clock.time.return_value = datetime(2026, 1, 5, 22, 30).timestamp()
        for index, hours in enumerate((NIGHT, DAY)):
            save = dict(load, id="notifications.saveHours",
                        request=_request(hours, current["revision"]))
            review = client.post(INVOKE, headers=headers, json=save)
            assert _notice(watch, 2 * index) == ("new" if index == 0 else "silenced")
            current = confirm(client, headers, save, review).json["result"]
            assert current["written"]
            assert _notice(watch, 2 * index + 1) == ("silenced" if current["active"] else "new")
    assert [row["state"] for row in watch.feed().rows] == ["new", "silenced", "silenced", "new"]


def test_review_quiet_hours_and_reject_stale(desktop):
    client, headers, _ = desktop
    watch = client.application.extensions["cc_field"].service("alert_watch")
    event = command(client, "notifications.hours", {})

    def read():
        return client.post(INVOKE, headers=headers, json=event).json["result"]

    current = read()
    assert not current["active"] and current["nextChange"] is None
    with patch.object(settings, "patch_settings", wraps=settings.patch_settings) as writes:
        for hours, active, change in [(NIGHT, True, "2026-01-06T06:00+00:00"),
                                      (DAY, False, "2026-01-06T09:00+00:00")]:
            save = dict(event, id="notifications.saveHours",
                        request=_request(hours, current["revision"]))
            count = writes.call_count
            assert client.post(INVOKE, json=save).status_code == 403
            invalid = dict(save, revision=-1)
            assert client.post(INVOKE, headers=headers, json=invalid).status_code == 409
            review = client.post(INVOKE, headers=headers, json=save)
            assert review.status_code == 428 and hours["start"] in review.json["consequences"]
            assert "next time that device is heard" in review.json["consequences"]
            assert writes.call_count == count
            result = confirm(client, headers, save, review).json["result"]
            assert result["written"] and result["hours"] == hours
            assert result["active"] == active and result["nextChange"] == change
            assert settings.load_settings()["alerts"]["quiet_hours"] == hours
            assert watch._settings["quiet_hours"] == hours
            current = read()
            assert current["hours"] == hours and current["revision"] == result["revision"]
            assert client.post(INVOKE, headers=headers, json=save).status_code == 409
            assert writes.call_count == count + 1
        save["request"] = _request(NIGHT, current["revision"])
        review = client.post(INVOKE, headers=headers, json=save)
        writes({"alerts": {"quiet_hours": dict(DAY, enabled=False)}})
        assert confirm(client, headers, save, review).status_code == 409
        assert writes.call_count == 3
        assert watch._settings["quiet_hours"] == DAY
        assert read()["hours"] == dict(DAY, enabled=False)


@pytest.mark.parametrize("bad", [
    {"start": "6:00"}, {"end": "24:00"}, {"start": "06:00"}, {"end": "03:60"},
    {"days": []}, {"days": [7]}, {"days": [-1]}, {"days": [True]}, {"days": [2, 2]},
])
def test_refuse_bad_quiet_hours(desktop, bad):
    client, headers, _ = desktop
    event = command(client, "notifications.hours", {})
    revision = client.post(INVOKE, headers=headers, json=event).json["result"]["revision"]
    save = dict(event, id="notifications.saveHours", request=_request(NIGHT | bad, revision))
    response = client.post(INVOKE, headers=headers, json=save)
    assert response.status_code == 400 and response.json["refused"]
    assert "quiet_hours" not in settings.load_settings()["alerts"]


if __name__ == "__main__":
    root = Path(os.environ["CC_ISO_HOME"])
    assert root.resolve() == Path.home().resolve()
    with offline(root) as (client, _, changes):
        settings.patch_settings({"alerts": {
            "quiet_hours": quiet_hours.DEFAULT_HOURS,
            "watch": [f"Desk {i}" for i in range(5)],
            "skip": [f"Silent {i}" for i in range(30)],
        }})
        if os.environ.get("TEST_DAMAGED_NOTICES"):
            settings.patch_settings({"alerts": {"quiet_hours": "night", "watch": [" Desk "]}})
        for line in sys.stdin:
            response = client.open(**json.loads(line))
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True), writes=changes.call_count)),
                  flush=True)
            response.close()
