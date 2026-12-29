"""Exercise local drive preferences through the signed-in workspace."""

import json
import os
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest

from src.config import settings
from src.core.alerts.categories import load_categories
from src.core.alerts.drive_watch import DriveWatch
from src.core.field.observation import Observation
from src.core.field.source import SourceRef
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_appearance import workspace

PAGE = "/work/settings/notifications"
FIRST = "C2:00:00:00:00:11"
SECOND = "C2:00:00:00:00:12"
LIMITS = dict(minimum="medium", floor=-90, again=600)
HISTORY = dict(**LIMITS, elapsed=900, pause=360, defaults=False, notice="")


def observe(watch, address, when, signal=-65):
    watch._process("observation", Observation(
        "ble", address, "random", "Private example", None, "", None, None, None,
        "", signal, False, None, 0x034D, "", when, when, None, None, None, None,
        SourceRef("import", "test", via="", hops=None, air=False), None, None,
    ))


@contextmanager
def opened(root):
    with (patch.dict(os.environ, CC_DATA_DIR=str(root)),
          workspace(root) as (app, client, headers)):
        settings.patch_settings({"alerts": {
            "categories": ["axon"], "mute": ["axon"], "sounds": {"axon": "chirp"},
            "tones": False, "again": 600, "volume": "low", "skip": ["Other"],
        }, "drive": {"ignore": ["C2:00:00:00:00:13"]}})
        field = app.extensions["cc_field"]
        watch = DriveWatch(field.hub, field.load_settings, root, field.patch_settings)
        field._services["alert_watch"] = watch
        assert watch.start("sample")["ok"]
        try:
            observe(watch, FIRST, 100)
            observe(watch, SECOND, 110)
            assert watch.status()["evidence_saved"] == 2
            yield client, headers, watch
        finally:
            watch.stop()


class Desktop:
    def __init__(self, client, headers, watch):
        self.client, self.headers, self.watch = client, headers, watch
        _, boot, _ = bootstrap(client, PAGE)
        self.document = dict(documentId=boot["documentId"], revision=boot["revision"],
                             registryRevision=client.get(COMMANDS).json["revision"])
        self.load()

    def post(self, action, data, decision=None, **changes):
        headers = self.headers.copy()
        if decision:
            headers.update({"X-Workspace-Decision": decision, "X-Workspace-Confirm": "true"})
        event = dict(self.document, id="driveAlerts." + action, request=data)
        return self.client.post(INVOKE, headers=headers, json=event | changes)

    def load(self):
        self.state = self.post("load", {}).json["result"]
        self.version = {"versionKey": self.state["versionKey"]}
        return self.state

    def write(self, action, **data):
        request = self.version | data
        review = self.post(action, request)
        assert review.status_code == 428, review.json
        saved = self.post(action, request, review.json["decision"])
        assert saved.status_code == 200, saved.json
        self.version = {"versionKey": saved.json["result"]["versionKey"]}
        return saved.json["result"]

    def preview(self, **changes):
        reply = self.post("preview", self.version | HISTORY | changes)
        assert reply.status_code == 200, reply.json
        return reply.json["result"]


@pytest.fixture
def desktop(tmp_path):
    with opened(tmp_path) as args:
        yield Desktop(*args)


@pytest.mark.parametrize("category,label,expected", [
    ("airtag", "AirTag", "AirTag"),
    ("airtag", "Find My accessory", "Find My accessory"),
    ("airtag", "Private example", "AirTag / Find My"),
    ("axon", "AirTag", "Axon body camera"),
    ("missing", "Private example", "Drive notice"),
])
def test_notice_picker_only_uses_recognized_tracker_names(desktop, category, label, expected):
    feed = desktop.watch.feed()
    feed.rows[-1].update(category=category, label=label)
    before = desktop.state["notices"]
    with patch.object(desktop.watch, "feed", return_value=feed):
        notices = desktop.load()["notices"]
    assert notices == [before[0] | {"label": expected}, before[1]]


def test_listening_clock(desktop):
    selected = desktop.state["notices"][0]["notice"]
    for gap, expected in [(0, 2), (360, 1)]:
        recent = desktop.preview(notice=selected, pause=gap, floor=-66)
        assert recent["selected"]["replay"]["notices"] == expected
        assert recent["cases"]["effective"]["notices"] == 0
        assert SECOND not in json.dumps(recent)
    for pause, count in [(0, 2), (300, 2), (301, 1), (900, 1), (-1, 1)]:
        outcome = desktop.preview(pause=pause)["cases"]["effective"]
        assert outcome["notices"] == count
        assert outcome["observed"] == (900 - pause if pause >= 0 else None)
        if pause == -1:
            assert "Return unknown" in outcome["history"][-1]
        elif pause:
            assert f"{pause} s unobserved" in outcome["history"][1]
    for invalid in ({"pause": 901}, {"pause": -2}, {"elapsed": 0}, {"elapsed": 86401}):
        assert desktop.post("preview", desktop.version | HISTORY | invalid).status_code == 400


def test_damaged_ignore_list_cannot_preview_admission(desktop):
    settings.patch_settings({"drive": {"ignore": "bad"}})
    desktop.load()
    assert desktop.post("preview", desktop.version | HISTORY).status_code == 409


def test_exclusion_scope(desktop):
    cases = desktop.preview(pause=0)["cases"]
    assert [(item["admitted"], item["evidence"], item["notices"]) for item in
            (cases["effective"], cases["silenced"], cases["excluded"])] == [
                (2, 2, 2), (2, 2, 0), (0, 0, 0)]
    assert cases["silenced"]["suppressed"] == 2
    watch = desktop.watch
    observe(watch, "C2:00:00:00:00:13", 1010)
    assert watch.status()["evidence_saved"] == 2
    assert len(watch.feed().rows) == 2
    assert desktop.state["excluded"] == 1


def test_saving_one_exception_cannot_replace_a_damaged_list(desktop):
    settings.patch_settings({"alerts": {"skip": 5}})
    first = desktop.load()["notices"][1]["notice"]
    data = dict(duration="saved", notice=first, undo=False)
    assert desktop.post("silence", desktop.version | data).status_code == 409
    assert "alerts.skip" in settings.read_settings().rejected


def test_notice_duration(desktop):
    watch = desktop.watch
    first = desktop.state["notices"][1]["notice"]
    assert FIRST not in json.dumps(desktop.state)
    assert "Private example" not in json.dumps(desktop.state)
    for duration in ("session", "saved"):
        data = dict(duration=duration, notice=first, undo=False)
        result = desktop.write("silence", **data)
        assert [row["duration"] for row in result["notices"]] == ["off", duration]
        assert settings.load_settings()["alerts"]["skip"] == (
            [FIRST, "Other"] if duration == "saved" else ["Other"])
        assert watch.lists()["skip"] == [FIRST, "Other"]
        restored = desktop.write("silence", **(data | {"undo": True}))
        assert restored["notices"][1]["duration"] == "off"
        assert watch.lists()["skip"] == ["Other"]
    desktop.write("silence", notice=first, duration="session", undo=False)
    observe(watch, FIRST, 1000)
    observe(watch, SECOND, 1010)
    assert [row["key"] for row in watch.feed().rows] == [FIRST, SECOND, SECOND]
    assert [row.state for row in watch._evidence.entries()][-2:] == ["silenced", "new"]
    desktop.write("silence", notice=watch.feed().rows[-1]["id"], duration="saved", undo=False)
    watch.stop()
    assert watch.start("another")["ok"]
    observe(watch, FIRST, 2000)
    observe(watch, SECOND, 2010)
    assert [row["key"] for row in watch.feed().rows] == [FIRST]
    assert len(list(watch._evidence.entries())) == 2


def test_thresholds(desktop):
    assert desktop.preview(floor=-67)["cases"]["effective"]["evidence"] == 0
    assert desktop.preview(again=0, pause=0)["cases"]["effective"]["notices"] == 1
    for invalid in (dict(minimum="none"), dict(floor=1), dict(floor=-128), dict(again=-1),
                    dict(again=86401)):
        response = desktop.post("save", desktop.version | LIMITS | invalid)
        assert response.status_code == 400 and response.json["refused"]
    new = dict(minimum="high", floor=-70, again=1200)
    after = desktop.write("save", **new)
    assert after["written"] and after["active"]["again"] == 600
    local = desktop.load()["local"]
    assert {k: local[k] for k in new} == new
    watch = desktop.watch
    watch.stop()
    assert watch.start("next")["ok"]
    observe(watch, FIRST, 100, -71)
    assert not watch.feed().rows
    for when in (200, 1100, 2300):
        observe(watch, FIRST, when, -70)
    assert [row["time_utc"] for row in watch.feed().rows] == [200, 2300]


def test_damaged_sound_changed_after_reset_review(desktop):
    settings.patch_settings({"alerts": {"sounds": 2}})
    desktop.load()
    review = desktop.post("reset", desktop.version)
    settings.patch_settings({"alerts": {"sounds": 3}})
    assert desktop.post("reset", desktop.version, review.json["decision"]).status_code in (403, 409)
    assert "alerts.sounds" in settings.read_settings().rejected


def test_reset_and_cancel(desktop):
    path = desktop.watch._evidence.path
    before = path.read_bytes()
    prior = settings.load_settings()["alerts"]
    preview = desktop.preview(defaults=True)
    expected = [item for item in load_categories() if item["default"]]
    assert preview["policy"]["categories"] == [item["label"] for item in expected]
    assert preview["policy"]["muted"] == preview["policy"]["overrides"] == 0
    assert "Axon body camera · siren" in preview["fallbacks"]
    cancelled = desktop.post("reset", desktop.version)
    assert cancelled.status_code == 428 and "unmute" in cancelled.json["consequences"]
    assert prior == settings.load_settings()["alerts"] and path.read_bytes() == before
    applied = desktop.write("reset")
    assert applied["written"] and applied["active"]["muted"] == 1
    assert settings.load_settings()["alerts"] == prior | dict(
        categories=[item["key"] for item in expected], tones=True, mute=[], sounds={})
    assert path.read_bytes() == before


def test_stale_and_ineligible(desktop):
    watch = desktop.watch
    data = desktop.version | dict(notice=watch.feed().rows[0]["id"], duration="session", undo=False)
    assert desktop.post("load", {}, revision=-1).status_code == 200
    assert desktop.post("silence", data, revision=-1).status_code == 409
    assert desktop.post("preview", desktop.version | HISTORY | {"notice": "missing"}).status_code == 409
    assert desktop.post("silence", data | {"notice": "missing"}).status_code == 409
    assert desktop.post("silence", data | {"duration": "forever"}).status_code == 400
    watch._flood_notice("axon", 200, None, "ble", 16)
    flood = watch.feed().rows[-1]["id"]
    assert desktop.post("silence", data | {"notice": flood}).status_code == 400
    review = desktop.post("silence", data)
    assert review.status_code == 428
    watch.dismiss(data["notice"])
    assert desktop.post("silence", data, review.json["decision"]).status_code == 400
    assert watch.lists()["skip"] == ["Other"]
    challenge = desktop.post("reset", desktop.version)
    settings.patch_settings({"alerts": {"mute": ["flock"]}})
    assert desktop.post("reset", desktop.version, challenge.json["decision"]).status_code == 409
    assert settings.load_settings()["alerts"]["mute"] == ["flock"]
    assert desktop.post("preview", desktop.version | HISTORY).status_code == 409
    assert desktop.post("save", desktop.version | LIMITS).status_code == 409


if __name__ == "__main__":
    root = Path(os.environ["CC_ISO_HOME"])
    assert root.resolve() == Path.home().resolve()
    with opened(root) as (client, _, watch), ExitStack() as stack:
        for line in sys.stdin:
            item = json.loads(line)
            if item == {"input": "trackers"}:
                feed = watch.feed()
                feed.rows[0].update(category="airtag", label="AirTag")
                feed.rows[1].update(category="airtag", label="Find My accessory")
                stack.enter_context(patch.object(watch, "feed", return_value=feed))
                reply = [row["id"] for row in reversed(feed.rows)]
            elif item == {"input": "changed"}:
                settings.patch_settings({"alerts": {"floor": -82}})
                reply = {}
            elif item == {"input": "loss"}:
                watch.dropped += 1
                reply = {}
            else:
                response = client.open(**item)
                reply = dict(status=response.status_code, contentType=response.content_type,
                             body=response.get_data(as_text=True))
                response.close()
            print(json.dumps(reply), flush=True)
