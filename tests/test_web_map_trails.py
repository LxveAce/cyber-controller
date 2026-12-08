"""The web workspace saves and opens only local requests for kept drive trails."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import conftest
import pytest

from src.core import kept_files, map_trails
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.ui.web.app import create_app

TRAILS = "/api/maps/trails"
TOKEN = {"X-CSRF-Token": "tok"}


@pytest.fixture(autouse=True)
def an_empty_store(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    folder = Path(map_trails._STORE.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder)
    folder.mkdir()
    return folder


@pytest.fixture
def rig():
    apps = []

    def make(**how):
        app, _socket = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                                  **how)
        apps.append(app)
        client = app.test_client()
        with client.session_transaction() as session:
            session["authenticated"] = True
            session["cred_gen"] = app.extensions["cc_web_credentials"].generation
            session["csrf"] = "tok"
            session["user"] = "admin"
        return client

    yield make
    for app in apps:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()


def test_save_list_open_and_replace_one_kept_trail(rig, an_empty_store, monkeypatch):
    client = rig()
    points = [[1.0, 2.0], [3.0, 4.0]]
    response = client.post(TRAILS, json={"name": "Morning drive", "points": points},
                           headers=TOKEN)
    assert response.status_code == 200
    assert response.get_json() == {"name": "Morning_drive.geojson", "count": 2}
    name = response.get_json()["name"]
    old = (an_empty_store / name).read_bytes()

    again = client.post(TRAILS, json={"name": "Morning drive", "points": [[5, 6]]},
                        headers=TOKEN)
    assert again.status_code == 409
    assert "exists" in again.get_json()
    assert again.get_json()["exists"] == name
    assert "nothing was saved" in again.get_json()["error"]
    assert (an_empty_store / name).read_bytes() == old
    assert client.post(TRAILS, json={"name": "Morning drive", "points": [[5, 6]],
                                     "replace": True}, headers=TOKEN).status_code == 409

    replaced = client.post(TRAILS, json={"name": "Morning drive", "points": [[5, 6]],
                                         "replace": name}, headers=TOKEN)
    assert replaced.status_code == 200
    assert replaced.get_json() == {"name": name, "count": 1}
    assert client.get(TRAILS).get_json()["trails"][0]["name"] == name
    assert client.get(f"{TRAILS}/{name}").get_json() == {
        "name": name, "count": 1, "points": [[5.0, 6.0]]}
    assert client.get(f"{TRAILS}/missing.geojson").status_code == 404
    assert client.post(TRAILS, json={"name": "bad", "points": [[91, 0]]},
                       headers=TOKEN).status_code == 400
    assert client.post(TRAILS, json={"name": "no token", "points": points}).status_code == 403

    (an_empty_store / "empty.geojson").write_bytes(b"{}")
    bad_file = client.get(f"{TRAILS}/empty.geojson")
    assert bad_file.status_code == 422
    assert bad_file.get_json() == {
        "error": "The file holds no drive trail: no line of points on the map.",
        "name": "empty.geojson"}

    def refused(_part, _target):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(map_trails.os, "replace", refused)
    failed = client.post(TRAILS, json={"name": "new", "points": points}, headers=TOKEN)
    assert failed.status_code == 500
    assert "Permission denied" in failed.get_json()["error"]
    assert sorted(p.name for p in an_empty_store.iterdir()) == ["Morning_drive.geojson",
                                                              "empty.geojson", "names.lock"]


def test_a_full_qt_trail_fits_the_request_and_is_saved_whole(rig):
    client = rig()
    points = [[-37.77492833333333, -122.41923166666667]] * 5000
    body = json.dumps({"name": "full", "points": points}, separators=(",", ":"))
    assert len(body.encode()) < 256 * 1024
    response = client.post(TRAILS, data=body, content_type="application/json", headers=TOKEN)
    assert response.status_code == 200
    assert response.get_json() == {"name": "full.geojson", "count": 5000}
    opened = client.get(f"{TRAILS}/full.geojson")
    assert opened.status_code == 200
    assert opened.get_json()["points"] == points


def test_list_and_open_report_disk_refusals_without_a_path(rig, monkeypatch):
    client = rig()

    def refused(*_args):
        raise OSError(5, "Input/output error", "private-folder")

    monkeypatch.setattr(map_trails, "known", refused)
    listed = client.get(TRAILS)
    assert listed.status_code == 500
    assert listed.get_json() == {
        "error": "The drive trails could not be listed. The system said: Input/output error."}
    monkeypatch.setattr(map_trails, "load", refused)
    opened = client.get(f"{TRAILS}/one.geojson")
    assert opened.status_code == 500
    assert opened.get_json() == {
        "error": "one.geojson could not be read. The system said: Input/output error."}


def test_a_save_that_waited_too_long_for_the_folder_says_so(rig, an_empty_store, monkeypatch):
    client = rig()
    name = map_trails.save("meet", [[0, 0]])
    before = (an_empty_store / name).read_bytes()
    names_locked = kept_files.names_locked
    now = [0.0]

    def past_the_wait(folder):
        def sleep(seconds):
            now[0] += seconds
        return names_locked(folder, clock=lambda: now[0], sleep=sleep)

    monkeypatch.setattr(kept_files, "names_locked", past_the_wait)
    fd = os.open(str(an_empty_store / "names.lock"), os.O_RDWR | os.O_CREAT)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        response = client.post(TRAILS, json={"name": "meet", "points": [[1, 2]],
                                             "replace": name}, headers=TOKEN)
    finally:
        os.close(fd)
    assert response.status_code == 409
    assert response.get_json() == {"error": (
        "Another save of a trail kept the trails folder busy, so meet.geojson was not saved. "
        "Any trail kept under that name is as it was. You can try again.")}
    assert (an_empty_store / name).read_bytes() == before


def test_routes_end_a_wordless_disk_error_before_the_system_said(rig, monkeypatch):
    client = rig()

    def refused(*_args):
        raise OSError()

    monkeypatch.setattr(map_trails, "known", refused)
    listed = client.get(TRAILS)
    assert listed.status_code == 500
    assert listed.get_json()["error"] == "The drive trails could not be listed."
    monkeypatch.setattr(map_trails, "load", refused)
    opened = client.get(f"{TRAILS}/one.geojson")
    assert opened.status_code == 500
    assert opened.get_json()["error"] == "one.geojson could not be read."


@pytest.mark.parametrize("name", [
    "C:%5Cprivate.geojson", "C:private.geojson", "folder%5Cchild.geojson",
    "NUL.geojson", "note.txt", "x:stream.geojson",
])
def test_open_hides_a_name_that_cannot_name_a_trail(rig, name):
    client = rig()
    response = client.get(f"{TRAILS}/{name}")
    assert response.status_code == 404
    assert response.get_json() == {"error": "There is no drive trail under that name."}


def test_open_keeps_the_plain_missing_name_in_its_answer(rig):
    client = rig()
    response = client.get(f"{TRAILS}/missing.geojson")
    assert response.status_code == 404
    assert response.get_json() == {
        "error": "There is no drive trail called missing.geojson."}


@pytest.mark.parametrize("form", ["forwarded", "proxy", "network"])
def test_each_route_checks_who_asks_before_the_store(rig, an_empty_store, monkeypatch, form):
    def touched(*_args, **_kwargs):
        pytest.fail("a remote request reached the trail store")

    monkeypatch.setattr(map_trails, "known", touched)
    monkeypatch.setattr(map_trails, "save", touched)
    monkeypatch.setattr(map_trails, "load", touched)
    client = rig(trusted_proxies=["127.0.0.1"] if form == "proxy" else None)
    kwargs = ({"headers": {"X-Forwarded-For": "198.51.100.9"}} if form == "forwarded"
              else {"environ_overrides": {"REMOTE_ADDR": "192.168.1.50"}}
              if form == "network" else {})
    for method, url in (("get", TRAILS), ("post", TRAILS),
                        ("get", f"{TRAILS}/one.geojson")):
        headers = {**TOKEN, **kwargs.get("headers", {})}
        response = getattr(client, method)(url, headers=headers,
                                            **{k: v for k, v in kwargs.items() if k != "headers"})
        assert response.status_code == 403, (form, url)
        assert response.get_json()["error"] == (
            "Drive trails are listed, opened and saved only at this computer: in the app's "
            "own window, or in a browser on it. Nothing was read or saved.")
    assert list(an_empty_store.iterdir()) == []
