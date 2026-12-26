"""Exercise settings writers when access fails between reading a choice and saving it."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.config import settings
from src.core.qmnode import registry
from src.ui.web import alerts_api
from src.ui.web.app import create_app
from src.ui.web.workspace.handlers import parity_alert_audio, parity_receiver_diagnostics


@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "SETTINGS_DIR", tmp_path)
    monkeypatch.setattr(settings, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setenv("CC_ALERTS_DIR", str(tmp_path / "alerts"))
    monkeypatch.setenv("CC_WEB_USER", "fixture")
    monkeypatch.setenv("CC_WEB_PASS", "inert-test-password-456")
    app, _ = create_app(MagicMock(), MagicMock(), MagicMock(), MagicMock())

    def request(method, path, **kwargs):
        client = app.test_client()
        with client.session_transaction() as session:
            session["authenticated"] = True
            session["cred_gen"] = app.extensions["cc_web_credentials"].generation
            session["csrf"] = "fixture"
        response = client.open(path, method=method, headers={"X-CSRF-Token": "fixture"}, **kwargs)
        assert response.status_code == 200
        return response.get_json()

    try:
        yield SimpleNamespace(app=app, field=app.extensions["cc_field"], request=request)
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()


@contextmanager
def refuse_read(number):
    reads = []

    def opened(path, mode, **kwargs):
        if path == settings.SETTINGS_PATH and mode == "r":
            reads.append(path)
            if len(reads) == number:
                raise PermissionError("busy")
        return open(path, mode, **kwargs)

    with patch.object(settings, "open", opened, create=True):
        yield reads


def on_disk():
    return json.loads(settings.SETTINGS_PATH.read_text(encoding="utf-8"))


HOME = {"url": "http://127.0.0.1:1", "token": "home-fixture"}
SHED = {"url": "http://127.0.0.1:2", "token": "shed-fixture"}
VAN = {"url": "http://127.0.0.1:3", "token": "van-fixture"}


def test_two_profile_saves_keep_both_and_select_one_complete_server(web, monkeypatch):
    ready = Barrier(2)
    original = settings.patch_settings

    def together(changes):
        ready.wait(timeout=30)
        return original(changes)

    monkeypatch.setattr(settings, "patch_settings", together)
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = [pool.submit(web.request, "POST", "/api/ruview/config", json=dict(data, name=name))
                   for name, data in [("shed", SHED), ("van", VAN)]]
        for reply in replies:
            assert reply.result(timeout=60)["token_set"]
    saved = on_disk()["ruview"]
    assert saved["profiles"] == {"shed": SHED, "van": VAN}
    assert saved["profiles"][saved["active"]] == {"url": saved["url"], "token": saved["token"]}


def test_saving_a_profile_leaves_unusable_neighbors_on_disk(web):
    odd = {"url": "http://127.0.0.1:9"}
    settings.save_settings({"ruview": {"profiles": {"odd": odd, "shed": {"note": 7}}}})
    answer = web.request("POST", "/api/ruview/config", json=dict(SHED, name="shed"))
    assert answer["profiles"] == ["shed"]
    assert "token" not in answer
    assert on_disk()["ruview"]["profiles"] == {"odd": odd, "shed": dict(SHED, note=7)}


def choose_sound(web):
    actions = parity_alert_audio.bind(web)
    with web.app.test_request_context():
        state = actions["alertAudio.load"](None)
        data = dict(stamp=state["stamp"], category="glasses", choice="owl", level=0,
                    volume=state["volume"], muted=False, enabled=True, survey=False)
        call = SimpleNamespace(request=data)
        save = actions["alertAudio.save"]
        call.subjects = save.subjects(call)
        return save(call)["message"]


ALERTS = {"sounds": {"drone": "ping"}, "audio_levels": {"drone": 70},
          "mute": ["ring"], "audio_speech": ["axon"]}


def assert_sounds(saved):
    alerts = saved["alerts"]
    assert alerts["sounds"] == {"drone": "ping", "glasses": "owl"}
    assert alerts["audio_levels"]["drone"] == 70
    assert alerts["mute"] == ["ring"]
    assert alerts["audio_speech"] == ["axon"]


@pytest.mark.parametrize("writer", ["profile", "lists", "clip", "audio", "boards"])
def test_each_read_can_be_refused_once_without_losing_a_choice(web, writer, monkeypatch):
    remove = MagicMock()
    if writer == "clip":
        monkeypatch.setattr(alerts_api, "_clips", lambda: ["bell"])
        monkeypatch.setattr(alerts_api.files, "remove_file", remove)

    def exercise(number):
        node = {"id": "aabbccddee01", "name": "one", "ble": True}
        alerts = dict(ALERTS, skip=["Home"])
        if writer == "clip":
            alerts["sounds"] = {"drone": "ping", "ring": "my:bell"}
        settings.save_settings({"alerts": alerts, "scanners": {"nodes": [node]},
                                "ruview": {"profiles": {"home": HOME}}})
        settings.load_settings()
        with refuse_read(number) as reads:
            if writer == "profile":
                web.request("POST", "/api/ruview/config", json=dict(SHED, name="shed"))
            elif writer == "lists":
                web.request("POST", "/api/alerts/lists", json={"watch": ["Van"]})
            elif writer == "clip":
                remove.reset_mock()
                web.request("DELETE", "/api/alerts/sounds/bell")
                remove.assert_called_once()
            elif writer == "audio":
                choose_sound(web)
            else:
                registry.build(web.field).save("aabbccddee02", name="two", ble=False, led=None)
        saved = on_disk()
        if writer == "profile":
            assert saved["ruview"]["profiles"] == {"home": HOME, "shed": SHED}
        elif writer == "lists":
            assert saved["alerts"]["skip"] == ["Home"]
            assert saved["alerts"]["watch"] == ["Van"]
        elif writer == "clip":
            assert saved["alerts"]["sounds"] == {"drone": "ping"}
        elif writer == "audio":
            assert_sounds(saved)
        else:
            assert {row["name"] for row in saved["scanners"]["nodes"]} == {"one", "two"}
        assert len(reads) >= number
        return len(reads)

    count = exercise(0)
    assert count > 0
    for number in range(1, count + 1):
        exercise(number)


def test_sound_choice_keeps_the_assignments_when_the_read_after_review_fails(web):
    settings.save_settings({"alerts": ALERTS})
    with refuse_read(4) as reads:
        choose_sound(web)
    assert len(reads) >= 4
    assert_sounds(on_disk())


def test_workspace_correction_keeps_a_newer_choice_during_a_refusal(web):
    settings.save_settings({"sdr": {"receivers": {"rtlsdr:first": {"ppm_applied": 5}}}})
    reports = parity_receiver_diagnostics.Reports(web.field)
    reports.choices()
    settings.patch_map_entry("sdr", "receivers", "rtlsdr:second", {"ppm_applied": 7})
    with web.app.test_request_context(), patch.object(
        settings, "open", create=True, side_effect=PermissionError("busy")
    ):
        reports.save("rtlsdr:first", 9)
    settings.patch_settings({})
    assert on_disk()["sdr"]["receivers"] == {
        "rtlsdr:first": {"ppm_applied": 9}, "rtlsdr:second": {"ppm_applied": 7},
    }


def test_audio_edit_during_a_long_refusal_keeps_existing_choices(web):
    settings.save_settings({"alerts": ALERTS})
    settings.load_settings()
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        assert choose_sound(web) == "Changes apply until exit."
        assert_sounds(settings.load_settings())
    settings.patch_settings({"interface": {"mode": "simple"}})
    assert_sounds(on_disk())


def test_preferences_explains_a_held_change_until_a_successful_save(web):
    settings.save_settings({"alerts": ALERTS})
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        settings.patch_settings({"interface": {"mode": "simple"}})
    reply = web.request("GET", "/api/settings")
    assert reply["recovery"]["state"] == "run_only"
    assert "Save any setting" in reply["recovery"]["message"]
    assert on_disk()["interface"]["mode"] == "pro"
    web.request("POST", "/api/settings", json={"updates": {"enabled": False}})
    assert "recovery" not in web.request("GET", "/api/settings")
    assert on_disk()["interface"]["mode"] == "simple"
