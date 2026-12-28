"""Replay saved alerts and recorder faults through the authenticated desktop."""

import base64
import json
import os
import re
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.config import settings
from src.core import install
from src.core.alerts.drive_watch import DriveWatch
from src.core.alerts.recon import Plan, ReconMode
from src.core.drive.recorder import DriveRecorder
from src.core.drive.service import DriveService, _Drive
from src.core.drive.store import SessionStore
from src.core.field import files
from src.core.field.alert import Alert
from tests.survey_rig import Feed
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_appearance import workspace

PAGE = "/work/settings/notifications"
SAMPLES = base64.b64encode(bytes([80, 128, 180, 128]) * 200).decode()


def replay(field, folder, stack):
    drive = DriveService(field)
    watch = DriveWatch(field.hub, field.load_settings, folder)
    survey = ReconMode(field)
    field._services.update(drive=drive, alert_watch=watch, recon=survey, boards=Feed("COM7"))
    assert survey.start(Plan(boards=("COM7",)))["ok"]
    for history, ident in ((watch._history, "drive"), (survey._survey.history, "survey")):
        history.add(Alert(
            id=ident, time_utc=1, category="flock", label="Camera", confidence="high",
            evidence=(), transport="wifi", key="sample", name="", vendor="", rssi_peak=None,
            count=1, first_seen=1, last_seen=1, sources=(), receiver=None, priority=1,
            state="new", incident="", session_id=None))
    store = SessionStore(folder / "drive")
    session = store.create("live", "test")
    recorder = DriveRecorder(store, session, None, {}, {"battery_percent": 3, "disk_free_bytes": 10**9},
                             notices=field.notices)
    drive._active = _Drive(recorder, ExitStack(), {})
    stack.enter_context(patch.object(store, "save", side_effect=OSError("Full")))
    recorder.checkpoint()


@contextmanager
def desktop(folder):
    with (patch.dict(os.environ, CC_DATA_DIR=str(folder)),
          patch.object(install, "alerts_dir", return_value=folder),
          workspace(folder) as (app, client, headers), ExitStack() as stack):
        field = app.extensions["cc_field"]
        replay(field, folder, stack)
        html, boot, _ = bootstrap(client, PAGE)
        assert "fixture" not in boot["capabilities"]
        registry = client.get(COMMANDS).json

        def send(key, data=None, token=None, **changes):
            event = dict(id="alertAudio." + key, request=data or {}, documentId=boot["documentId"],
                         revision=boot["revision"], registryRevision=registry["revision"])
            extra = {"X-Workspace-Decision": token, "X-Workspace-Confirm": "true"} if token else {}
            return client.post(INVOKE, json=event | changes, headers=headers | extra)

        def confirmed(key, data):
            reply = send(key, data)
            assert reply.status_code == 428, reply.json
            result = send(key, data, reply.json["decision"])
            assert result.status_code == 200, result.json
            return result.json["result"]

        yield SimpleNamespace(**locals())


@pytest.fixture
def desk(tmp_path):
    with desktop(tmp_path) as opened:
        yield opened


def selection(state, **overrides):
    return dict(stamp=state["stamp"], category="flock", choice="ping", muted=False, level=35,
                enabled=True, survey=True, volume="medium") | overrides


def test_survey_shares_assignments_and_keeps_visual_faults(desk):
    state = desk.send("load").json["result"]
    for level in [20, 35, 45, 70, 100]:
        cue = desk.send("preview", selection(state, source="Survey", level=level)).json["result"]["cues"][0]
        assert cue["tone"] == "ping" and cue["level"] == level and not cue["reason"]
    for change in ({"level": 101}, {"choice": "missing"}, {"category": "unknown"},
                   {"volume": "bad"}, {"source": "unknown"}):
        assert desk.send("preview", selection(state, source="Drive") | change).status_code == 400
    saved = desk.confirmed("save", selection(state, survey=False))
    assert desk.send("save", selection(state)).status_code == 409
    cues = desk.send("notices").json["result"]["cues"]
    assert [cue["reason"] for cue in cues[:2]] == ["", "Survey audio is off."]
    assert cues[0]["tone"] == cues[1]["tone"] == "ping"
    saved = desk.confirmed("save", selection(saved, muted=True, choice="speech"))
    cues = desk.send("notices").json["result"]["cues"]
    assert all(cue["tone"] == "speech" and cue["reason"] == "Category muted." for cue in cues[:2])
    desk.field.service("alert_watch").quiet(10)
    cues = desk.send("notices").json["result"]["cues"]
    assert all("Quiet" in cue["reason"] for cue in cues if not cue["critical"])
    assert all(not cue["reason"] for cue in cues if cue["critical"])
    assert {cue["label"] for cue in cues if cue["critical"]} == {
        "Drive · Low battery. Save failed.", "Drive · Cannot save the recording."}
    assert desk.send("preview", selection(saved, source="Drive")).json["result"]["cues"][0]["reason"]


def test_quiet_keeps_failures_audible_but_respects_acknowledgement(desk):
    desk.field.service("alert_watch").quiet(10)
    book = desk.field.notices
    for i, (kind, state) in enumerate([("battery_saved", "new"), ("evidence_failed", "new"),
                                      ("start_failed", "new"), ("save_failed", "acknowledged"),
                                      ("save_failed", "ended")]):
        book.warning(str(i) * 32, kind, f"Example {i}", first=10, at=20, state=state)
    cues = {cue["label"]: cue for cue in desk.send("notices").json["result"]["cues"]}
    assert "Quiet" in cues["Drive · Example 0"]["reason"]
    for index in (1, 2):
        cue = cues[f"Drive · Example {index}"]
        assert cue["critical"] and cue["tone"] == "siren" and not cue["reason"]
    assert cues["Drive · Example 3"]["reason"] == "Acknowledged."
    assert "Drive · Example 4" not in cues


def test_clip_review_rechecks_assignments_and_contents(desk):
    state = desk.send("load").json["result"]
    upload = dict(stamp=state["stamp"], filename="bell.wav", content=SAMPLES)
    for change in (dict(filename="../bad.wav"), dict(filename="bell.txt"),
                   dict(content="!!!"), dict(content="AAAA"), dict(content="")):
        assert desk.send("add", upload | change).status_code == 400
    state = desk.confirmed("add", upload)
    assert desk.send("add", dict(upload, stamp=state["stamp"], filename="Bell.mp3")).status_code == 409
    for category in ["flock", "axon"]:
        state = desk.confirmed("save", selection(state, category=category, choice="my:bell"))
    data = dict(clip="bell", stamp=state["stamp"])
    review = desk.send("remove", data)
    assert all(name in review.json["consequences"] for name in ["Flock camera", "Axon body camera"])
    assert set(desk.client.get("/api/alerts/sounds").json["rows"][0]["used_by"]) == {"flock", "axon"}
    path = desk.folder / "sounds/bell.wav"
    original = path.read_bytes()
    path.write_bytes(original + b"x")
    assert desk.send("remove", data, review.json["decision"]).status_code == 409
    path.write_bytes(original)
    data["stamp"] = desk.send("load").json["result"]["stamp"]
    token = desk.send("remove", data).json["decision"]
    with patch.object(files, "remove_file", side_effect=OSError("Locked")):
        assert desk.send("remove", data, token).status_code == 409
    assert path.read_bytes() == original
    assert settings.load_settings()["alerts"]["sounds"] == {"flock": "my:bell", "axon": "my:bell"}
    restored = desk.confirmed("remove", data)
    assert not restored["clips"] and not path.exists()
    assert [row["choice"] for row in restored["categories"][:2]] == ["", ""]


def test_local_access_and_stale_review(desk):
    state = desk.send("load").json["result"]
    data = selection(state)
    assert desk.send("save", data, revision=-1).status_code == 409
    token = desk.send("save", data).json["decision"]
    settings.patch_settings({"alerts": {"mute": ["axon"]}})
    assert desk.send("save", data, token).status_code == 409
    assert "flock" not in settings.load_settings()["alerts"]["sounds"]
    desk.field.local_only = False
    assert desk.send("load").status_code == 403


@pytest.mark.parametrize("key", ["sounds", "mute"])
def test_damaged_assignments_cannot_be_replaced_by_editing_one_category(desk, key):
    desk.field.load_settings = settings.load_settings
    data = selection(desk.send("load").json["result"])
    settings.patch_settings({"alerts": {key: 5}})
    assert desk.send("save", data).status_code == 409
    assert "alerts." + key in settings.read_settings().rejected


def test_unseen_assignments_block_edits_but_not_recording_warnings(desk, tmp_path):
    # The offline fixture normally copies settings into a plain dict to acknowledge the notice.
    desk.field.load_settings = settings.load_settings
    with (patch.dict(os.environ, CC_DATA_DIR=str(tmp_path / "cold")),
          patch.object(settings, "open", create=True, side_effect=PermissionError("busy"))):
        assert desk.send("load").status_code == 409
        cues = desk.send("notices").json["result"]["cues"]
        assert len([cue for cue in cues if cue["critical"]]) == 2


def test_warnings_do_not_depend_on_clip_storage(desk):
    with patch.object(install, "alerts_dir", side_effect=OSError("Storage unavailable")):
        assert desk.send("load").status_code == 503
        cues = desk.send("notices").json["result"]["cues"]
        assert [cue["label"] for cue in cues if cue["critical"]] == [
            "Drive · Low battery. Save failed.", "Drive · Cannot save the recording."]


def browser():
    with TemporaryDirectory() as folder, desktop(Path(folder)) as desk:
        assets = {path: desk.client.get(path).get_data(as_text=True)
                  for path in re.findall(r'"(/work/assets/[^"]+)"', desk.html)}
        print(json.dumps(dict(html=desk.html, assets=assets)), flush=True)
        for line in sys.stdin:
            message = json.loads(line)
            path = message["path"]
            assert path in (COMMANDS, INVOKE, "/api/work/describe?page=notifications") or path.startswith("/api/alerts/sounds/")
            if path == INVOKE:
                assert message["json"]["id"].startswith(("alertAudio.", "policy.load", "notices.read"))
            reply = desk.client.open(**message)
            body = dict(json=reply.json) if reply.is_json else dict(wav=base64.b64encode(reply.data).decode())
            print(json.dumps(dict(status=reply.status_code, **body)), flush=True)


if __name__ == "__main__":
    browser()
