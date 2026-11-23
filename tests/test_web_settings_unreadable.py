"""The settings routes when the settings file could not be read, or could not be opened."""
from __future__ import annotations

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

SAVED = b'{"serial": {"default_baud": 9600}, "uploads": {"wigle_token": "secret"}}'
REFUSED = ("Your settings could not be opened, so they are not written over. "
           "The system said: Permission denied.")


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


@pytest.mark.parametrize("url, body", [
    ("/api/settings", {"serial": {"default_baud": 230400}}),
    ("/api/settings", {"reset": True}),
    ("/api/first-run", {}),
    ("/api/ruview/config", {"url": ""}),
], ids=["a change", "a reset", "the first-run notice", "a RuView address"])
def test_a_route_that_saves_answers_409_with_the_words_and_writes_nothing(
        client, refused, url, body):
    answer = client.post(url, json=body, headers={"X-CSRF-Token": "tok"})

    assert answer.status_code == 409
    assert answer.get_json() == {"ok": False, "error": REFUSED}
    assert refused.read_bytes() == SAVED
    assert [f.name for f in refused.parent.iterdir() if f.name.startswith("settings")] == [
        "settings.json"]


def test_the_page_can_still_read_what_it_shows_while_the_file_is_refused(client, refused):
    body = client.get("/api/settings").get_json()

    assert body["ok"] is True and body["settings"]["serial"]["default_baud"] == 115200
    assert "problem" not in body
