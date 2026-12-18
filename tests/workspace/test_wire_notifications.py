"""Signed-in notification edits with isolated storage and no alert delivery."""

import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from src.config import settings
from src.core.alerts.drive_watch import DriveWatch
from src.core.drive.store import SessionStore
from src.ui.web.workspace.handlers import wire_notifications
from tests.workspace.test_dispatch import INVOKE
from tests.workspace.test_route_policy import command, confirm
from tests.workspace.test_wire_appearance import workspace


@contextmanager
def offline(root):
    with (patch.object(settings, "SETTINGS_DIR", root),
          patch.object(settings, "SETTINGS_PATH", root / "settings.json"),
          workspace(root) as (app, client, headers)):
        field = app.extensions["cc_field"]
        hub = Mock()
        hub.publish.side_effect = AssertionError("Unexpected delivery")
        store = SessionStore(root)
        field._services["drive_store"] = store
        watch = DriveWatch(hub, field.load_settings, root, field.patch_settings, store=store)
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
        "notifications.add", "notifications.remove", "notifications.replace"}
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


if __name__ == "__main__":
    root = Path(os.environ["CC_ISO_HOME"])
    assert root.resolve() == Path.home().resolve()
    with offline(root) as (client, _, changes):
        settings.patch_settings({"alerts": {
            "watch": [f"Desk {i}" for i in range(5)],
            "skip": [f"Silent {i}" for i in range(30)],
        }})
        for line in sys.stdin:
            response = client.open(**json.loads(line))
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True), writes=changes.call_count)),
                  flush=True)
            response.close()
