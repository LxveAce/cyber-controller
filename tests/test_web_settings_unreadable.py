"""The settings routes when the settings file could not be read, or could not be opened."""
from __future__ import annotations

import json
import os
import re
import types

import pytest

pytest.importorskip("flask")

from src.config import settings as S
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.ui.web.app import create_app

GARBAGE = b'{"serial": {"default_baud": 9600}, \xff\x00 <<'


@pytest.fixture(autouse=True)
def path(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    settings_file = tmp_path / "settings.json"
    monkeypatch.setattr(S, "SETTINGS_DIR", tmp_path)
    monkeypatch.setattr(S, "SETTINGS_PATH", settings_file)
    return settings_file


@pytest.fixture
def client():
    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool())
    c = app.test_client()
    with c.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
    yield c
    app.extensions["cc_begin_close"]()
    app.extensions["cc_finish_close"]()


def kept_name(path):
    (kept,) = [f for f in path.parent.iterdir() if f.name.startswith("settings.unreadable-")]
    return kept.name


def test_the_settings_say_nothing_is_wrong_before_a_file_was_set_aside(client, path):
    path.write_text('{"serial": {"default_baud": 9600}}', encoding="utf-8")

    body = client.get("/api/settings").get_json()

    assert body["ok"] is True and "problem" not in body
    assert S.problem() is None


def test_the_settings_say_where_the_unreadable_file_was_kept(client, path):
    path.write_bytes(GARBAGE)

    body = client.get("/api/settings").get_json()

    assert body["ok"] is True and body["settings"]["serial"]["default_baud"] == 115200
    assert body["problem"] == (
        f"Your settings could not be read. They were kept as {kept_name(path)}, "
        "and the defaults are in use.")


@pytest.mark.skipif(os.name != "nt", reason="Windows holds open files against rename")
def test_a_file_still_held_by_an_outside_reader_stays_run_only(client, path, monkeypatch):
    path.write_bytes(GARBAGE)
    real_rename = S.os.rename
    attempts = []

    def rename(source, target):
        attempts.append(1)
        return real_rename(source, target)

    monkeypatch.setattr(S.os, "rename", rename)
    with open(path, "rb"):
        answer = client.post("/api/settings", json={"serial": {"default_baud": 230400}},
                             headers={"X-CSRF-Token": "tok"})
        assert answer.status_code == 200 and answer.get_json()["run_only"] is True
        assert (client.get("/api/settings").get_json()["settings"]["serial"]
                ["default_baud"] == 230400)
        assert len(attempts) >= 2
        assert path.read_bytes() == GARBAGE and path in S._NOT_TO_WRITE


def test_the_problem_is_said_for_as_long_as_the_run_lasts(client, path):
    path.write_bytes(GARBAGE)
    client.get("/api/settings")

    saved = client.post("/api/settings", json={"serial": {"default_baud": 9600}},
                        headers={"X-CSRF-Token": "tok"})

    assert saved.status_code == 200
    assert client.get("/api/settings").get_json()["problem"].startswith(
        "Your settings could not be read. They were kept as settings.unreadable-")


def test_the_problem_belongs_to_the_file_that_was_set_aside(client, path, monkeypatch):
    path.write_bytes(GARBAGE)
    client.get("/api/settings")
    other = path.parent / "elsewhere" / "settings.json"
    other.parent.mkdir()
    monkeypatch.setattr(S, "SETTINGS_PATH", other)

    assert "problem" not in client.get("/api/settings").get_json()


# -- a file the system refuses to open -------------------------------------------------------------

SAVED = (b'{"_disclaimer_ack": true, "serial": {"default_baud": 9600},'
         b' "uploads": {"wigle_token": "secret"}}')
HELD = ("Your settings could not be opened, so they are not written over. "
        "What you set now holds until the app closes. The system said: Permission denied.")
TOKEN = {"X-CSRF-Token": "tok"}


@pytest.fixture
def refused(path, monkeypatch):
    path.write_bytes(SAVED)
    real_open = open

    def opening(file, mode="r", *args, **how):
        if file == path and "r" in mode:
            raise PermissionError(13, "Permission denied", str(file))
        return real_open(file, mode, *args, **how)

    monkeypatch.setattr(S, "open", opening, raising=False)
    return path


def untouched(path):
    assert path.read_bytes() == SAVED
    assert [f.name for f in path.parent.iterdir() if f.name.startswith("settings")] == [
        "settings.json"]


def notice_is_open(client):
    page = client.get("/reform").get_data(as_text=True)
    return " hidden" not in re.search(r'<div id="first-run"[^>]*>', page).group(0)


def test_the_notice_can_be_accepted_while_the_settings_cannot_be_opened(client, refused):
    assert notice_is_open(client)

    answer = client.post("/api/first-run", json={}, headers=TOKEN)

    assert answer.status_code == 200
    assert answer.get_json() == {"due": False, "problem": HELD, "run_only": True}
    assert not notice_is_open(client)
    untouched(refused)


def test_what_is_set_while_the_settings_cannot_be_opened_holds_for_the_run(client, refused):
    answer = client.post("/api/settings", json={"serial": {"default_baud": 230400}},
                         headers=TOKEN)

    assert answer.status_code == 200
    assert answer.get_json()["problem"] == HELD
    assert answer.get_json()["run_only"] is True
    assert answer.get_json()["settings"]["serial"]["default_baud"] == 230400
    body = client.get("/api/settings").get_json()
    assert body["settings"]["serial"]["default_baud"] == 230400 and body["problem"] == HELD
    assert "run_only" not in body
    untouched(refused)


def test_theme_held_with_another_edit_is_written_after_the_file_recovers(
        client, refused, monkeypatch):
    held = client.post("/api/settings", json={
        "interface": {"theme": "dark"}, "serial": {"default_baud": 230400},
    }, headers=TOKEN)

    assert held.status_code == 200
    assert held.get_json()["run_only"] is True
    assert held.get_json()["settings"]["interface"]["theme"] == "dark"
    untouched(refused)

    monkeypatch.delattr(S, "open")
    recovered = client.post("/api/settings", json={"updates": {"enabled": False}},
                            headers=TOKEN)

    assert recovered.status_code == 200
    assert "run_only" not in recovered.get_json()
    on_disk = json.loads(refused.read_text(encoding="utf-8"))
    assert on_disk["interface"]["theme"] == "dark"
    assert on_disk["serial"]["default_baud"] == 230400
    assert on_disk["updates"]["enabled"] is False
    assert on_disk["uploads"]["wigle_token"] == "secret"


def test_a_reset_while_the_settings_cannot_be_opened_holds_for_the_run(client, refused):
    client.post("/api/settings", json={"serial": {"default_baud": 230400}}, headers=TOKEN)

    answer = client.post("/api/settings", json={"reset": True}, headers=TOKEN)

    assert answer.status_code == 200 and answer.get_json()["problem"] == HELD
    assert answer.get_json()["run_only"] is True
    assert client.get("/api/settings").get_json()["settings"]["serial"]["default_baud"] == 115200
    untouched(refused)


def test_a_route_that_saves_in_another_file_of_the_app_holds_for_the_run_as_well(client, refused):
    answer = client.post("/api/ruview/config", json={"url": ""}, headers=TOKEN)

    assert answer.status_code == 200
    assert client.get("/api/settings").get_json()["problem"] == HELD
    untouched(refused)


def test_the_ruview_address_saved_while_the_file_is_refused_says_it_holds_for_the_run(client,
                                                                                     refused):
    answer = client.post("/api/ruview/config", json={"url": ""}, headers=TOKEN)

    assert answer.status_code == 200
    assert answer.get_json() == {"url": "", "token_set": False,
                                 "problem": HELD, "run_only": True}
    untouched(refused)


def test_the_ruview_address_saved_as_always_says_nothing_is_wrong(client, path):
    path.write_bytes(SAVED)

    answer = client.post("/api/ruview/config", json={"url": ""}, headers=TOKEN)

    assert answer.status_code == 200
    assert answer.get_json() == {"url": "", "token_set": False}
    assert S.load_settings()["ruview"] == {"url": "", "token": ""}


def test_the_settings_say_the_file_could_not_be_opened_as_soon_as_it_was_tried(client, refused):
    body = client.get("/api/settings").get_json()

    assert body["ok"] is True and body["settings"]["serial"]["default_baud"] == 115200
    assert body["problem"] == HELD


NMAP = r"D:\tools\Nmap\nmap.exe"


class NoRecon:
    """The scan service as far as the Nmap path needs it: nothing is looked for or started."""

    def attach_boards(self, boards):
        pass

    def cancel_all(self):
        pass

    def nmap(self, path):
        return types.SimpleNamespace(path=path)

    def engines(self, path):
        return {"nmap": {"available": bool(path), "path": path}}


@pytest.fixture
def local():
    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                           recon=lambda _start: NoRecon(), host_shell_loopback=True)
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
    yield client
    app.extensions["cc_begin_close"]()
    app.extensions["cc_finish_close"]()


def test_the_nmap_path_of_the_recon_routes_holds_for_the_run_while_the_file_is_refused(local,
                                                                                      refused):
    answer = local.post("/api/recon/engines/nmap", json={"path": NMAP}, headers=TOKEN)

    assert answer.status_code == 200
    assert answer.get_json() == {**NoRecon().engines(NMAP), "problem": HELD,
                                 "run_only": True}
    assert local.get("/api/settings").get_json()["problem"] == HELD
    assert S.load_settings()["recon"]["nmap_path"] == NMAP
    untouched(refused)


def test_the_nmap_path_saved_as_always_says_nothing_is_wrong(local, path):
    path.write_bytes(SAVED)

    answer = local.post("/api/recon/engines/nmap", json={"path": NMAP}, headers=TOKEN)

    assert answer.status_code == 200
    assert answer.get_json() == NoRecon().engines(NMAP)
    assert S.load_settings()["recon"]["nmap_path"] == NMAP


URL = "http://127.0.0.1:8080"


def set_aside(client, path):
    """Make the settings file one that cannot be read, and have the app set it aside."""
    path.write_bytes(GARBAGE)
    assert client.get("/api/settings").get_json()["problem"].startswith(
        "Your settings could not be read.")


def on_disk(path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_edits_after_a_successful_set_aside_are_reported_as_written(client, path):
    set_aside(client, path)

    notice = client.post("/api/first-run", json={}, headers=TOKEN).get_json()
    saved = client.post("/api/settings", json={"serial": {"default_baud": 9600}},
                        headers=TOKEN).get_json()
    reset = client.post("/api/settings", json={"reset": True}, headers=TOKEN).get_json()

    assert notice["due"] is False and "run_only" not in notice
    assert saved["ok"] is True and "run_only" not in saved
    assert reset["ok"] is True and "run_only" not in reset
    assert on_disk(path)["serial"]["default_baud"] == 115200
    assert on_disk(path)["_disclaimer_ack"] is True


def test_the_nmap_path_saved_after_the_file_was_set_aside_says_nothing_is_wrong(local, path):
    set_aside(local, path)

    answer = local.post("/api/recon/engines/nmap", json={"path": NMAP}, headers=TOKEN)

    assert answer.status_code == 200
    assert answer.get_json() == NoRecon().engines(NMAP)
    assert on_disk(path)["recon"]["nmap_path"] == NMAP


def test_the_ruview_address_saved_after_the_file_was_set_aside_says_nothing_is_wrong(client,
                                                                                    path):
    set_aside(client, path)

    answer = client.post("/api/ruview/config", json={"url": URL, "token": "abc"}, headers=TOKEN)

    assert answer.status_code == 200
    assert answer.get_json() == {"url": URL, "token_set": True}
    assert on_disk(path)["ruview"] == {"url": URL, "token": "abc"}


def test_the_ruview_address_and_token_saved_while_the_file_is_refused_hold_for_the_run(client,
                                                                                      refused):
    answer = client.post("/api/ruview/config", json={"url": URL, "token": "abc"}, headers=TOKEN)

    assert answer.status_code == 200
    assert answer.get_json() == {"url": URL, "token_set": True,
                                 "problem": HELD, "run_only": True}
    assert S.load_settings()["ruview"] == {"url": URL, "token": "abc"}
    untouched(refused)


def test_the_nmap_path_cleared_while_the_file_is_refused_holds_for_the_run(local, refused):
    answer = local.post("/api/recon/engines/nmap", json={"path": ""}, headers=TOKEN)

    assert answer.status_code == 200
    assert answer.get_json() == {**NoRecon().engines(""), "problem": HELD,
                                 "run_only": True}
    assert S.load_settings()["recon"]["nmap_path"] == ""
    untouched(refused)


def test_each_edit_stays_in_memory_after_the_refused_file_opens_again(local, refused,
                                                                       monkeypatch):
    original = refused.read_bytes()
    assert local.post("/api/first-run", json={}, headers=TOKEN).status_code == 200
    assert local.post("/api/settings", json={"serial": {"default_baud": 230400}},
                      headers=TOKEN).status_code == 200
    assert local.post("/api/recon/engines/nmap", json={"path": NMAP},
                      headers=TOKEN).status_code == 200
    assert local.post("/api/ruview/config", json={"url": URL, "token": "abc"},
                      headers=TOKEN).status_code == 200

    monkeypatch.setattr(S, "open", open, raising=False)
    held = S.load_settings()
    assert held["_disclaimer_ack"] is True
    assert held["serial"]["default_baud"] == 230400
    assert held["recon"]["nmap_path"] == NMAP
    assert held["ruview"] == {"url": URL, "token": "abc"}
    assert refused.read_bytes() == original
    assert not (refused.parent / "gate.json").exists()
