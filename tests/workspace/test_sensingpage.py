import copy
import json
import sys
from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from flask import session

from src.config import settings
from src.core import recording_ledger
from src.core.sensing_model import SensingModel
from src.core.storage import paths
from src.ui.web import gate_api
from src.ui.web.app import create_app
from src.ui.web.workspace.kit.dispatch import fixed_view
from tests.ruview_fake import FakeRuView
from tests.workspace.bench import signed_in, workspace_app
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in


def test_sensing_opens_in_the_workspace_with_all_commands():
    with factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, _ = sign_in(app)
        boot = bootstrap(client, "/work/scan/sensing")[1]
        assert "sensing" not in boot["legacyPages"]
        assert "sensing" not in boot["disconnected"]
        registry = client.get(COMMANDS).json
        commands = [item for item in registry["commands"] if item["page"] == "sensing"]
        assert {item["id"] for item in commands} == {
            f"sensing.{key}" for key in (
                "view", "config", "reading", "use", "save", "operations", "catalog", "check",
                "begin", "finish", "start", "stop", "list", "history",
            )
        }
        for item in commands:
            key = item["id"].split(".")[1]
            assert item["handler"] == item["id"] and item["id"] not in registry["disabled"]
            assert item["hosts"] == ["browser", "webview", "qtwebengine"]
            assert item["context"] == ["document"] and not item["prerequisites"]
            writes = key in {"save", "use", "begin", "finish", "start"}
            private = writes or key in {"config", "history", "stop"}
            assert item["roles"] == (["operator"] if private else ["operator", "viewer"])
            assert item["confirmation"] == ("required" if writes else "none")
            danger = "WRITES" if writes else "STOP" if key == "stop" else "READ"
            assert item["dangerClass"] == [danger]


def test_recording_list_distinguishes_unreadable_rows_from_a_complete_list(monkeypatch):
    with factory() as app, FakeRuView() as server:
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        with client.session_transaction() as signed_in:
            identity = dict(signed_in)
        saved = {"ruview": {"url": server.url, "token": ""}}
        monkeypatch.setattr(settings, "load_settings", lambda: saved)
        kept = {"id": "walk", "frames": 0}
        counts = []
        with app.test_request_context(INVOKE, method="POST", headers=headers):
            session.update(identity)
            for rows in ([kept], [kept, {"id": None}, {}]):
                server.instead["/api/v1/recording/list"] = 200, json.dumps(
                    {"recordings": rows}
                ).encode()
                reply = fixed_view(app, "api_ruview_recordings", "/api/ruview/recordings")
                assert reply.status_code == 200
                assert [row["id"] for row in reply.json["recordings"]] == ["walk"]
                counts.append(reply.json.get("left_out"))
        assert counts == [0, 2]


LIST = "/api/v1/recording/list"
START = "/api/v1/recording/start"
STOP = "/api/v1/recording/stop"
CAL = "/api/v1/calibration/"


def answer(**fields):
    return 200, json.dumps(fields).encode()


def capture(server, session_id="first"):
    server.instead[CAL + "status"] = answer(
        status="collecting", frame_count=0, min_frames=120, elapsed_s=0, min_duration_s=30,
        source_node_ids=[0], binding_mode="bound", session_id=session_id,
        boot_epoch="boot", binding_digest="a" * 64,
    )


@contextmanager
def room(root):
    model = SensingModel()
    model.observe({"node_id": "East", "presence": True}, now=10)
    model.observe({"node_id": "West", "confidence": 0}, now=10)
    for index in range(18):
        model.not_taken_from(f"Replay {index}", 1700000000 + index, "Node link unverified")
    clock = SimpleNamespace(now=10)
    saved = copy.deepcopy(settings.DEFAULTS)
    file = paths.file

    def write(changes):
        saved.update(settings._deep_merge(saved, changes))
        return copy.deepcopy(saved)

    def nodes(now):
        return [replace(node, last_seen=now - node.age(clock.now))
                for node in model.nodes(clock.now)]

    with (
        FakeRuView() as server,
        patch.object(paths, "file", lambda name: root / "starts" if name == "ruview-starts"
                     else file(name)),
        patch.object(settings, "load_settings", lambda: copy.deepcopy(saved)),
        patch.object(settings, "patch_settings", write),
        patch.object(settings, "last_change_written", return_value=True),
        patch("tests.workspace.test_dispatch.create_app",
              partial(create_app, clock=lambda: clock.now, sensing_model=SimpleNamespace(
                  nodes=nodes, summary=lambda now: model.summary(clock.now),
                  not_taken=model.not_taken))),
        workspace_app(specimen=False, clock=lambda: clock.now) as app,
    ):
        app.config["cc_hub"] = SimpleNamespace(sensing=model)
        server.nodes = [{"node_id": 0, "last_seen_ms": 0}, {"node_id": 256}]
        capture(server)
        server.instead[CAL + "start"] = answer(success=True)
        server.instead[CAL + "stop"] = answer(success=True)
        server.instead["/api/v1/models"] = answer(models=[{"id": "Day", "size_bytes": 0}])
        server.instead["/api/v1/models/active"] = answer(active={"id": "Day"})
        server.instead["/api/v1/models/lora/profiles"] = answer(profiles=[{"name": "Quiet"}])
        server.instead["/api/v1/pose/current"] = answer(
            persons=[{"id": 0, "keypoints": [{"name": "Wrist", "x": 0}]}])
        server.instead["/api/v1/train/status"] = answer(active=False, epoch=0)
        server.instead["/api/v1/adaptive/status"] = answer(loaded=False)
        bench = signed_in(app, "sensing")
        yield SimpleNamespace(app=app, bench=bench, server=server, clock=clock, saved=saved)


@pytest.fixture
def rig(tmp_path):
    with room(tmp_path) as rig:
        yield rig


def read(rig, name):
    sent = rig.bench.send("sensing." + name)
    assert sent.state == "done", sent.reason
    return sent.result


def configure(rig, token="", name="Studio"):
    key = read(rig, "config")["selection"]
    result = rig.bench.send("sensing.save", name=name, url=rig.server.url, token=token,
                            selection=key)
    assert result.state == "done", result.reason
    assert rig.server.url in result.review and name in result.review
    return read(rig, "config")["selection"]


def test_room_rejected_stale_and_missing_hub_do_not_imply_clear(rig):
    current = read(rig, "view")
    assert current["supported"] and current["summary"]["any_occupied"]
    assert current["nodes"][0]["motion"] == 0
    assert current["not_taken_dropped"] == 2
    assert current["not_taken"][0]["port"] == "Replay 17"
    rig.clock.now += 16
    assert read(rig, "view")["summary"]["fresh"] == 0
    rig.app.config["cc_hub"] = None
    assert read(rig, "view")["supported"] is False
    assert read(rig, "reading")["configured"] is False
    assert read(rig, "list")["left_out"] is None


def test_profiles_masks_short_token_and_partial_read(rig):
    rig.server.token = "z9"
    with patch.object(rig.app.extensions["cc_field"], "audit") as audit:
        key = configure(rig, "z9")
        assert "z9" not in str(audit.call_args_list)
    assert "z9" not in str(read(rig, "config"))
    assert configure(rig, "••••") == key
    rig.server.broken.add("/api/v1/info")
    rig.server.instead["/api/v1/pose/current"] = answer(persons=[{"pose": "z9"}])
    state = read(rig, "reading")
    assert state["reachable"] and state["info"] is None and state["problem"]
    assert state["nodes"][0]["node_id"] == 0 and state["training"]["active"] is False
    assert state["pose"]["persons"][0]["pose"] is None
    assert "z9" not in str(state)
    assert rig.bench.send("sensing.save", selection=key, name="New", url="http://127.0.0.1",
                          token="****").state == "done"
    assert not read(rig, "config")["token_set"]
    assert rig.bench.send("sensing.stop", selection=key).code == "stale"
    assert rig.server.count(STOP) == 0


def test_role_csrf_cancel_and_stale_decisions(rig):
    key = configure(rig)
    bench = rig.bench
    fields = dict(selection=key, name="walk", exact=True, ending=None)
    assert bench.send("sensing.start", confirm=False, **fields).status == 428
    event = dict(id="sensing.start", revision=bench.boot["revision"], documentId=bench.document,
                 registryRevision=bench.snapshot()["revision"], request=fields)
    assert bench.client.post(INVOKE, json=event).status_code == 403
    headers = {"X-CSRF-Token": bench.csrf}
    extra = {**event, "request": {**fields, "extra": True}}
    assert bench.client.post(INVOKE, json=extra, headers=headers).status_code == 409
    review = bench.client.post(INVOKE, json=event, headers=headers)
    assert review.status_code == 428
    assert "Studio" in review.json["consequences"] and "overwrite" in review.json["consequences"]
    assert bench.client.post(INVOKE, json={**event, "revision": 0},
                             headers=headers).status_code == 409
    assert configure(rig, name="Office") != key
    changed = bench.client.post(INVOKE, json=event, headers={**headers,
                                "X-Workspace-Decision": review.json["decision"],
                                "X-Workspace-Confirm": "true"})
    assert changed.status_code == 409
    with patch.object(gate_api, "state", return_value={"locked": True}):
        for command in ("config", "history", "use", "save", "begin", "finish", "start", "stop"):
            assert bench.send("sensing." + command).status == 403
        assert read(rig, "view")["supported"]
    assert rig.server.count(START) == 0


def test_calibration_checks_measured_capture_and_uncertain_acknowledgement(rig):
    key = configure(rig)
    send = rig.bench.send
    assert send("sensing.begin", selection=key, node_id=256).code == "invalid"
    assert send("sensing.begin", selection=key, node_id=1).code == "stale"
    assert rig.server.count(CAL + "start") == 0
    rig.server.lost.add(CAL + "start")
    assert send("sensing.begin", selection=key, node_id=0).result["acknowledged"] is None
    before = read(rig, "check")
    assert before["frame_count"] == 0 and before["min_frames"] == 120
    capture(rig.server, "second")
    result = send("sensing.finish", selection=key, capture=before["capture"]).result
    assert result["acknowledged"] is False and "capture changed" in result["problem"]
    assert rig.server.count(CAL + "stop") == 0
    assert send("sensing.finish", selection=key, capture="bad").code == "invalid"
    result = send("sensing.finish", selection=key, capture=read(rig, "check")["capture"])
    assert result.result["acknowledged"] and rig.server.count(CAL + "stop") == 1


def test_recording_shares_state_and_history_with_older_view(rig):
    key = configure(rig)
    send = rig.bench.send
    result = send("sensing.start", selection=key, name="walk", exact=False, ending="a1b2c3")
    assert result.result["outcome"] == "started"
    assert result.result["requested_id"] == result.result["reported_id"] == "walk_a1b2c3"
    assert rig.bench.get("/api/ruview/state").json["recording"]["id"] == "walk_a1b2c3"
    assert read(rig, "history")["requests"][0]["outcome"] == "started"
    assert read(rig, "list")["recordings"][0]["id"] == "walk_a1b2c3"
    again = send("sensing.start", selection=key, name="other", exact=True)
    assert again.result["outcome"] == "already recording"
    assert send("sensing.stop", selection=key).result["outcome"] == "stopped"
    assert send("sensing.stop", selection=key).result["outcome"] == "nothing recording"
    collision = send("sensing.start", selection=key, name="walk_a1b2c3", exact=True)
    assert "overwrite" in collision.result["problem"]
    assert rig.server.count(START) == 2


def test_incomplete_list_full_history_and_unchecked_automatic_name(rig, monkeypatch):
    key = configure(rig)
    send = rig.bench.send
    rig.server.instead[LIST] = answer(recordings=[{}, {"id": None}])
    assert read(rig, "list")["left_out"] == 2
    assert "could not read" in send("sensing.start", selection=key, name="a",
                                    exact=True).result["problem"]
    rig.server.broken.add(LIST)
    del rig.server.instead[LIST]
    assert read(rig, "list")["recordings"] is None
    assert send("sensing.start", selection=key, name="a", exact=True).result["problem"]
    monkeypatch.setattr(recording_ledger, "LIMIT", 1)
    automatic = send("sensing.start", selection=key, name="a", exact=False)
    assert "automatic" in automatic.review and "not checked" in automatic.result["note"]
    full = send("sensing.start", selection=key, name="b", exact=True)
    assert "full" in full.result["problem"]
    assert read(rig, "history")["last_refusal"]["name"] == "b"
    assert send("sensing.stop", selection=key).result["outcome"] == "stopped"
    assert rig.server.count(START) == 1


def test_lost_replies_clear_last_name_and_never_retry(rig):
    key = configure(rig)
    rig.server.lost.update({START, STOP})
    result = rig.bench.send("sensing.start", selection=key, name="walk", exact=True)
    assert result.result["outcome"] == "unknown"
    assert read(rig, "history")["requests"][0]["outcome"] == "unanswered"
    assert read(rig, "reading")["recording"] is None
    rig.server.lost.remove(START)
    rig.bench.send("sensing.start", selection=key, name="other", exact=True)
    assert read(rig, "reading")["recording"]["id"] == "walk"
    assert rig.bench.send("sensing.stop", selection=key).result["outcome"] == "unknown"
    assert read(rig, "reading")["recording"] is None
    assert rig.server.count(START) == 2 and rig.server.count(STOP) == 1


def test_refusals_and_failed_outcome_save(rig):
    key = configure(rig, token="q7")
    send = rig.bench.send
    refusal = send("sensing.start", selection=key, name="walkq7", exact=True)
    assert refusal.result["problem"] == "Choose a different recording name."
    assert "q7" not in str(refusal.result)
    assert not read(rig, "history")["requests"]
    with patch.object(recording_ledger.Ledger, "check_room",
                      side_effect=recording_ledger.Unavailable):
        failure = send("sensing.start", selection=key, name="walk", exact=True)
        assert "could not read or save" in failure.result["problem"]
    assert rig.server.count(START) == 0
    with patch.object(recording_ledger.Ledger, "resolve", side_effect=recording_ledger.Unavailable):
        made = send("sensing.start", selection=key, name="walk", exact=True)
    assert "could not save" in made.result["note"]
    assert read(rig, "history")["requests"][0]["outcome"] == "unanswered"
    assert rig.server.count(START) == 1


def test_profile_changed_just_before_start_and_read_ends(rig):
    key = configure(rig)

    def switch(action, **details):
        if action == "workspace_started":
            rig.saved["ruview"]["active"] = ""

    with patch.object(rig.app.extensions["cc_field"], "audit", switch):
        result = rig.bench.send("sensing.start", selection=key, name="walk", exact=True)
    assert result.code == "stale" and rig.server.count(START) == 0
    original = rig.app.view_functions["api_ruview_state"]

    def changed():
        reply = original()
        rig.saved["ruview"]["active"] = "Studio"
        return reply

    with patch.dict(rig.app.view_functions, api_ruview_state=changed):
        assert rig.bench.send("sensing.reading").code == "stale"


def test_save_refuses_credentials_in_the_address_before_review(rig):
    key = read(rig, "config")["selection"]
    for address in ("http://user:q7@127.0.0.1", "http://127.0.0.1/q7", "http://127.0.0.1?k=q7"):
        result = rig.bench.send("sensing.save", selection=key, url=address, token="q7")
        assert result.code == "invalid" and not result.review
        assert "q7" not in result.reason
    assert not read(rig, "config")["token_set"]


def test_save_refuses_a_token_in_the_profile_name_before_review(rig):
    key = read(rig, "config")["selection"]
    result = rig.bench.send("sensing.save", selection=key, url=rig.server.url,
                            name="Studio-q7", token="q7")
    assert result.code == "invalid" and not result.review
    assert "q7" not in result.reason
    assert not read(rig, "config")["profiles"]


if __name__ == "__main__":
    import os

    from tests.workspace.panel_shell import respond

    # The page sends its token mask as UTF-8; a console's own encoding would save it as a token.
    sys.stdin.reconfigure(encoding="utf-8")
    os.environ.update(CC_WEB_USER="test", CC_WEB_PASS="offline-test-only")
    with TemporaryDirectory() as folder, room(Path(folder)) as rig:
        viewer = False
        rig.server.instead.pop("/api/v1/adaptive/status")
        for line in sys.stdin:
            request = json.loads(line)
            if "tell" in request:
                action = request["tell"]
                if action == "configure":
                    configure(rig, token="q7")
                if action == "viewer":
                    viewer = True
                if action == "many":
                    for index in range(254):
                        rig.app.config["cc_hub"].sensing.observe({"node_id": f"Node {index}"}, 10)
                if action == "empty":
                    rig.clock.now += 20
                    rig.app.config["cc_hub"] = None
                if action == "live":
                    rig.clock.now += 20
                    rig.server.source_state = "live_verified"
                    rig.server.source = "csi"
                if action == "simulation":
                    rig.server.source_state = "synthetic"
                    rig.server.source = "simulated"
                if action == "literal":
                    rig.server.instead["/api/v1/sensing/latest"] = answer(
                        classification={"motion_level": "<b>still</b>", "presence": False},
                        age_ms=0)
                    rig.server.privacy = True
                result = rig.server.url
            elif viewer:
                with patch.object(gate_api, "state", return_value={"locked": True}):
                    result = respond(rig.bench.client, request)
            else:
                result = respond(rig.bench.client, request)
            print(json.dumps(result), flush=True)
