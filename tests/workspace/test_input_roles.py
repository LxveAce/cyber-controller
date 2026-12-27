"""Offline role reviews through the authenticated workspace and local radio services."""

import json
import os
import sys
from contextlib import contextmanager, redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.config import settings
from src.core.drive import service as drive
from src.core.field.observation import Observation
from src.core.hostradio import service
from src.core.storage import paths
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_parity_listener_status import HOME, INTERNAL, USB, desktop, record
from tests.workspace.test_wire_input_state import blocked

REVIEW = "receivers.reviewRoles"
SAVE = "receivers.saveRoles"
BASE = dict(INTERNAL, bands=["2.4", "5", "6"])
SPARE = dict(USB, interface="wifi2", phy="phy2", bands=["5", "6"])
FLEET = (BASE, USB, SPARE)
DRAFT = dict(plan="balanced", adapter="auto", samples="", load="")


@contextmanager
def local(folder):
    with (
        patch.dict(os.environ, CC_DATA_DIR=str(folder)),
        desktop() as app,
    ):
        app.field._services["drive"] = drive.build(app.field)
        record(app, adapters=FLEET)
        yield app


@pytest.fixture
def desk(tmp_path):
    with local(tmp_path) as app:
        boot = bootstrap(app.client, HOME)[1]
        registry = app.client.get(COMMANDS).json
        app.event = dict(documentId=boot["documentId"], revision=boot["revision"],
                         registryRevision=registry["revision"])
        yield app


def post(app, data, command=REVIEW, status=200, token=None):
    headers = app.headers.copy()
    if token:
        headers.update({"X-Workspace-Decision": token, "X-Workspace-Confirm": "true"})
    event = dict(app.event, id=command, request=data)
    response = app.client.post(INVOKE, headers=headers, json=event)
    assert response.status_code == status, response.json
    assert b"private-" not in response.data
    if status == 200:
        return response.json["result"]
    if status == 428:
        return response.json["decision"]
    assert response.json["refused"]


def review(app, **changes):
    return post(app, DRAFT | changes)


def choices(report):
    return dict(**report["draft"], snapshot=report["snapshot"])


@pytest.mark.parametrize("key", ["deep_scan_plan", "deep_scan_adapter"])
def test_damaged_saved_choice(desk, key):
    desk.field.load_settings = settings.load_settings
    settings.patch_settings({"hostradio": {key: 5}})
    post(desk, DRAFT, status=400)


def test_survey(desk):
    rows = ["beacon 10 1 2412 -55", "response 11.5 2 5180 -81", "other 10 1 2412 -65",
            "beacon nan 1 2412 -40", "response 0 1 1234 -30", "beacon 0 1 2412 3", "bad"]
    report = review(desk, samples="\n".join(rows))["survey"]
    assert report["omitted"] == 5
    first, second = map(Observation.from_json, report["records"])
    assert (first.kind, first.band, first.rssi) == ("wifi", "2.4", -55)
    assert first.auth == second.auth == "" and first.auth_raw is None
    assert (second.channel, second.heard_at) == (36, 11.5)
    assert first.source.id == "synthetic" and second.address != first.address
    assert "nan" not in json.dumps(report)


@pytest.mark.parametrize("bad", [
    dict(samples="broken"), dict(samples="beacon 1 1 2412 -3\n" * 129),
    dict(load="10 inf"), dict(load="-1"), dict(load="0 " * 17),
    dict(plan="start"), dict(adapter="../x"),
])
def test_invalid(desk, bad):
    post(desk, DRAFT | bad, status=400)
    assert not paths.file("settings").exists()


def test_local_review_only(desk):
    event = dict(desk.event, id=REVIEW, request=DRAFT)
    assert desk.client.post(INVOKE, json=event).status_code == 403
    foreign = desk.headers | {"Forwarded": "for=192.0.2.1"}
    assert desk.client.post(INVOKE, headers=foreign, json=event).status_code == 403
    post(desk, DRAFT | {"start": True}, status=409)
    desk.event["revision"] += 1
    post(desk, DRAFT, status=409)
    assert not paths.file("settings").exists()


def test_lock_and_save(desk):
    draft = choices(review(desk, plan="flock", adapter="wifi1"))
    token = post(desk, draft, SAVE, 428)
    assert not paths.file("settings").exists()
    post(desk, draft | {"plan": "balanced"}, SAVE, 409, token)
    post(desk, draft, SAVE, 403, token)
    token = post(desk, draft, SAVE, 428)
    claim = service._owners.claim("phy1", "drive")
    try:
        locked = review(desk, **{k: draft[k] for k in ("plan", "adapter")})
        assert "Drive" in locked["lock"] and locked["draft"]["plan"] == "flock"
        post(desk, draft, SAVE, 409, token)
        assert service._owners.owner_of("phy1") == "drive"
        assert not paths.file("settings").exists()
    finally:
        service._owners.release(claim)
    fresh = choices(review(desk, adapter="wifi2"))
    token = post(desk, fresh, SAVE, 428)
    assert post(desk, fresh, SAVE, token=token)["written"]
    post(desk, fresh, SAVE, 409, token)
    prefs = desk.field.service("drive").preferences()["hostradio"]
    assert prefs["deep_scan_adapter"] == "wifi2" and prefs["deep_scan"] is False
    assert review(desk, plan="saved", adapter="saved")["draft"]["adapter"] == "wifi2"


def test_changed_preferences_invalidate_confirmation(desk):
    draft = choices(review(desk, adapter="wifi1"))
    token = post(desk, draft, SAVE, 428)
    settings.patch_settings({"hostradio": {"deep_scan_plan": "flock"}})
    post(desk, draft, SAVE, 409, token)
    assert review(desk)["saved"] == dict(plan="flock", adapter="auto")


def test_readiness(desk):
    result = review(desk)
    assert result["helper"]["state"] == "absent" and "sweep" in result["helper"]["desktop"]
    info = dict(version="1.2", operations=["sweep"], owner="system")
    desk.field.hostradio_helper = SimpleNamespace(describe=lambda: info, sweep=blocked)
    assert review(desk)["helper"]["state"] == "ready"
    info["missing_permissions"] = ["private-path", "radio"]
    settings.patch_settings({"hostradio": {"temporary_tuning": True}})
    result = review(desk)
    assert result["helper"]["state"] == "denied" and not result["helper"]["connected"]
    assert result["tuning"]["requested"] and not result["tuning"]["available"]
    assert result["tuning"]["reason"]


def test_reservations(desk):
    record(desk, adapters=[BASE, USB, dict(SPARE, connected=True)])
    result = review(desk)
    assert [row["interface"] for row in result["work"]] == ["wifi1"]
    assert "connection" in result["reasons"]["wifi2"].lower()
    assert "ordinary" in result["reasons"]["wifi0"].lower()
    record(desk, adapters=[USB, dict(BASE, phy=USB["phy"])])
    assert not review(desk)["work"]
    record(desk, adapters=[USB, SPARE])
    assert not review(desk)["work"]
    record(desk, adapters=[BASE, USB, dict(SPARE, phy=USB["phy"], connected=True)])
    assert not review(desk)["work"]


def test_inventory_and_retry(desk):
    draft = choices(review(desk, adapter="wifi1"))
    token = post(desk, draft, SAVE, 428)
    record(desk, adapters=[BASE, dict(USB, mac="private-replacement"), SPARE])
    post(desk, draft, SAVE, 409, token)
    assert not paths.file("settings").exists()
    with patch("src.ui.web.workspace.handlers.input_roles.monotonic") as clock:
        clock.return_value = 100
        claim = service._owners.claim("phy1", "sweep")
        try:
            assert "sweep" in review(desk)["reasons"]["wifi1"].lower()
        finally:
            service._owners.release(claim)
        record(desk, adapters=[BASE])
        assert not review(desk)["work"]
        record(desk, adapters=FLEET)
        clock.return_value = 101
        assert "wait" in review(desk)["reasons"]["wifi1"].lower()
        clock.return_value = 131
        assert len(review(desk)["work"]) == 2
        assert not service._owners._claims


def test_workload(desk):
    light = review(desk, load="10 10")
    assert len(light["work"]) == 2 and all(w["steps"] for w in light["work"])
    assert not light["lost"]
    heavy = review(desk, load="90")
    assert len(heavy["work"]) == 1 and heavy["lost"] == ["5", "6"]
    assert heavy["capacity"] == 1
    assert review(desk, load="90 5 5")["capacity"] == 1
    recovered = review(desk, load="90 5 5 5")
    assert recovered["capacity"] == light["capacity"] and len(recovered["work"]) == 1
    fallback = review(desk, load="90 90 90 90 90")
    assert not fallback["work"] and fallback["lost"] == ["2.4", "5", "6"]
    assert desk.deep.status()["cap"] == light["capacity"]


def browser(app):
    for line in sys.stdin:
        req = json.loads(line)
        path, headers = req["path"], req["headers"]
        if path == INVOKE:
            event = json.loads(req["body"])
            assert event["id"] in (REVIEW, SAVE)
            if req["stage"] == "loss":
                record(app, adapters=(BASE, USB))
            claim = service._owners.claim("phy2", "drive") if req["stage"] == "busy" else None
            try:
                reply = app.client.post(path, data=req["body"], headers=headers)
            finally:
                if claim:
                    service._owners.release(claim)
            assert b"private-" not in reply.data
        else:
            assert path in (HOME, COMMANDS) or path.startswith("/work/assets/")
            reply = app.client.get(path, headers=headers)
        with reply:
            print(json.dumps(dict(status=reply.status_code, contentType=reply.content_type,
                                  body=reply.get_data(as_text=True))), flush=True)


if __name__ == "__main__":
    with redirect_stderr(StringIO()), TemporaryDirectory() as folder, local(Path(folder)) as app:
        browser(app)
