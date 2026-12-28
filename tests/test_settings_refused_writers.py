"""Exercise settings writers when access fails between reading a choice and saving it."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from werkzeug.exceptions import Conflict

from src.config import settings
from src.core.qmnode import registry
from src.core.storage import paths
from src.ui.web import alerts_api
from src.ui.web.app import create_app
from src.ui.web.workspace.handlers import (
    parity_alert_audio,
    parity_alert_policy,
    parity_receiver_diagnostics,
    wire_notifications,
)


@pytest.fixture
def web(tmp_path, monkeypatch, data_root):
    monkeypatch.setenv("CC_ALERTS_DIR", str(tmp_path / "alerts"))
    monkeypatch.setenv("CC_WEB_USER", "fixture")
    monkeypatch.setenv("CC_WEB_PASS", "inert-test-password-456")
    app, _ = create_app(MagicMock(), MagicMock(), MagicMock(), MagicMock())

    def send(method, path, **kwargs):
        client = app.test_client()
        with client.session_transaction() as session:
            session["authenticated"] = True
            session["cred_gen"] = app.extensions["cc_web_credentials"].generation
            session["csrf"] = "fixture"
        return client.open(path, method=method, headers={"X-CSRF-Token": "fixture"}, **kwargs)

    def request(method, path, *, status=200, **kwargs):
        response = send(method, path, **kwargs)
        assert response.status_code == status
        return response.get_json()

    try:
        yield SimpleNamespace(app=app, field=app.extensions["cc_field"], request=request, send=send)
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()


@contextmanager
def refuse_read(number):
    reads = []

    def opened(path, mode, **kwargs):
        if path == paths.file("settings") and mode == "r":
            reads.append(path)
            if len(reads) == number:
                raise PermissionError("busy")
        return open(path, mode, **kwargs)

    with patch.object(settings, "open", opened, create=True):
        yield reads


def on_disk():
    return json.loads(paths.file("settings").read_text(encoding="utf-8"))


HOME = {"url": "http://127.0.0.1:1", "token": "home-fixture"}
SHED = {"url": "http://127.0.0.1:2", "token": "shed-fixture"}
VAN = {"url": "http://127.0.0.1:3", "token": "van-fixture"}


def test_thirteenth_profile_is_refused(web):
    profiles = {str(i): HOME for i in range(12)}
    settings.save_settings({"ruview": {"profiles": profiles}})
    answer = web.request("POST", "/api/ruview/config", status=400, json=dict(SHED, name="shed"))
    assert answer["error"] == "The profile list is full."
    assert on_disk()["ruview"]["profiles"] == profiles


def test_negative_correction_keeps_its_sign(web):
    reports = parity_receiver_diagnostics.Reports(web.field)
    reports.rows["rtlsdr:first"] = parity_receiver_diagnostics.Report()
    reports.save("rtlsdr:first", -9)
    assert on_disk()["sdr"]["receivers"]["rtlsdr:first"]["ppm_applied"] == -9


def concurrent_adds(web, monkeypatch):
    first_ready, competing = Event(), Event()
    original = settings.patch_settings
    lock = settings._WRITE_LOCK

    class ObservedLock:
        def __enter__(self):
            if not lock.acquire(blocking=False):
                competing.set()
                lock.acquire()

        def __exit__(self, *args):
            lock.release()

    def together(changes):
        # Keep the first request at commit until the second reaches commit or waits for its lock.
        if changes["ruview"]["active"] == "shed":
            first_ready.set()
            assert competing.wait(timeout=30)
        else:
            competing.set()
        return original(changes)

    monkeypatch.setattr(settings, "_WRITE_LOCK", ObservedLock())
    monkeypatch.setattr(settings, "patch_settings", together)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(web.send, "POST", "/api/ruview/config", json=dict(SHED, name="shed"))
        assert first_ready.wait(timeout=30)
        second = pool.submit(web.send, "POST", "/api/ruview/config", json=dict(VAN, name="van"))
        return first.result(timeout=60), second.result(timeout=60)


def test_two_profile_saves_keep_both_and_select_one_complete_server(web, monkeypatch):
    replies = concurrent_adds(web, monkeypatch)
    for reply in replies:
        assert reply.status_code == 200 and reply.json["token_set"]
        assert reply.json["active"] in reply.json["profiles"]
    assert sorted(len(reply.json["profiles"]) for reply in replies) == [1, 2]
    saved = on_disk()["ruview"]
    assert saved["profiles"] == {"shed": SHED, "van": VAN}
    assert saved["profiles"][saved["active"]] == {"url": saved["url"], "token": saved["token"]}


def test_two_adds_share_one_remaining_profile_slot(web, monkeypatch):
    profiles = {str(i): HOME for i in range(11)}
    settings.save_settings({"ruview": {"profiles": profiles}})
    replies = concurrent_adds(web, monkeypatch)
    accepted, rejected = sorted(replies, key=lambda response: response.status_code)
    assert (accepted.status_code, rejected.status_code) == (200, 400)
    assert rejected.json["error"] == "The profile list is full."
    saved = on_disk()["ruview"]
    assert len(saved["profiles"]) == 12
    assert accepted.json["profiles"] == sorted(saved["profiles"])
    assert accepted.json["active"] == saved["active"]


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


RETRY = "Your settings could not be read just now. Nothing was changed. Try again."
BOARD = {"id": "aabbccddee01", "name": "one", "ble": True}
SECOND = "aabbccddee02"


@pytest.fixture
def cold(web, monkeypatch, tmp_path):
    path = tmp_path / "unseen" / "settings.json"
    path.parent.mkdir()
    monkeypatch.setenv("CC_DATA_DIR", str(path.parent))
    path.write_text(json.dumps({
        "scanners": {"nodes": [BOARD]},
        "alerts": dict(ALERTS, skip=["Home"], sounds={"ring": "my:bell"}),
        "sdr": {"receivers": {"rtlsdr:first": {"ppm_applied": 12}}},
        "ruview": {"profiles": {str(i): HOME for i in range(12)}},
    }), encoding="utf-8")
    return path


def test_board_add_retries_a_single_refused_read(web, cold):
    with refuse_read(1):
        registry.build(web.field).save(SECOND, name="two", ble=False, led=None)
    assert [row["name"] for row in on_disk()["scanners"]["nodes"]] == ["one", "two"]


def test_board_add_retains_boards_kept_by_reset(web, cold):
    boards = registry.build(web.field)
    settings.reset_settings()
    boards.save(SECOND, name="two", ble=False, led=None)
    assert [row["name"] for row in on_disk()["scanners"]["nodes"]] == ["one", "two"]
    assert [node.id for node in boards.saved()] == [BOARD["id"], SECOND]


@pytest.mark.parametrize("writer", ["add", "remove", "hub", "lists", "clip", "audio", "receiver",
                                    "notifications", "silence", "profile"])
def test_cold_refusal_cannot_replace_unseen_settings(web, cold, writer, monkeypatch):
    before = on_disk()
    remove = MagicMock()
    if writer == "clip":
        monkeypatch.setattr(alerts_api, "_clips", lambda: ["bell"])
    monkeypatch.setattr(alerts_api.files, "remove_file", remove)
    with web.app.test_request_context(), patch.object(
        settings, "open", create=True, side_effect=PermissionError("busy")
    ):
        if writer == "add":
            reply = web.request("POST", "/api/scanners/nodes", status=400, json={"id": SECOND})
            assert reply["message"] == RETRY
        elif writer == "remove":
            reply = web.request("DELETE", "/api/scanners/nodes/" + BOARD["id"], status=400)
            assert reply["message"] == RETRY
        elif writer == "hub":
            boards = registry.build(web.field)
            with pytest.raises(ValueError) as error:
                boards.set_hub(None)
            assert str(error.value) == RETRY
        elif writer == "lists":
            reply = web.request("POST", "/api/alerts/lists", status=409, json={"watch": ["Van"]})
            assert reply["error"] == RETRY
        elif writer == "clip":
            reply = web.request("DELETE", "/api/alerts/sounds/bell", status=409)
            assert reply["error"] == RETRY
        elif writer == "profile":
            reply = web.request("POST", "/api/ruview/config", status=409, json=dict(SHED, name="shed"))
            assert reply["error"] == RETRY
        else:
            with pytest.raises(Conflict) as error:
                if writer == "audio":
                    choose_sound(web)
                elif writer == "receiver":
                    reports = parity_receiver_diagnostics.Reports(web.field)
                    reports.rows["rtlsdr:first"] = parity_receiver_diagnostics.Report()
                    reports.save("rtlsdr:first", -9)
                elif writer == "notifications":
                    save = wire_notifications.bind(web)["notifications.add"]
                    call = SimpleNamespace(request=dict(list="skip", entry="Van"),
                                           command={"id": "notifications.add"})
                    call.subjects = save.subjects(call)
                    save(call)
                else:
                    save = parity_alert_policy.bind(web)["driveAlerts.silence"]
                    save.subjects(SimpleNamespace(command={"id": "driveAlerts.silence"},
                                                  request={"duration": "saved", "versionKey": ""}))
            assert error.value.description == RETRY
    remove.assert_not_called()
    assert on_disk() == before
    settings.patch_settings({})
    for section, fields in before.items():
        for field, value in fields.items():
            assert on_disk()[section][field] == value


@pytest.mark.parametrize("edited,other", [("watch", "skip"), ("skip", "watch")])
@pytest.mark.parametrize("held", [False, True])
def test_editing_one_list_keeps_an_external_change_to_the_other(web, edited, other, held):
    settings.save_settings({"alerts": {other: ["Home"]}})

    def edit():
        web.request("POST", "/api/alerts/lists", json={edited: ["Van"]})

    def external_change():
        saved = on_disk()
        saved["alerts"][other] = ["New"]
        paths.file("settings").write_text(json.dumps(saved), encoding="utf-8")

    if held:
        with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
            edit()
        external_change()
        settings.patch_settings({})
    else:
        external_change()
        with refuse_read(1):
            edit()
    assert on_disk()["alerts"][other] == ["New"]
    assert on_disk()["alerts"][edited] == ["Van"]


def test_clip_is_kept_when_its_assignment_cannot_be_saved(web, monkeypatch):
    settings.save_settings({"alerts": {"sounds": {"ring": "my:bell"}}})
    remove = MagicMock()
    monkeypatch.setattr(alerts_api, "_clips", lambda: ["bell"])
    monkeypatch.setattr(alerts_api.files, "remove_file", remove)
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        reply = web.request("DELETE", "/api/alerts/sounds/bell", status=503)
        assert "save" in reply["error"]
    remove.assert_not_called()
    settings.patch_settings({})
    assert on_disk()["alerts"]["sounds"] == {"ring": "my:bell"}


def test_refused_audio_readback_does_not_undo_a_successful_save(web):
    settings.save_settings({"alerts": ALERTS})
    with refuse_read(6) as reads:
        assert choose_sound(web) == "Audio choices saved."
    assert len(reads) == 6
    assert_sounds(on_disk())
    assert settings.last_change_written()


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
    before = on_disk()
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        settings.patch_settings({"interface": {"mode": "simple"}})
    reply = web.request("GET", "/api/settings")
    assert reply["recovery"]["state"] == "run_only"
    assert "Save any setting" in reply["recovery"]["message"]
    assert on_disk() == before == {"alerts": ALERTS}
    assert reply["settings"]["interface"]["mode"] == "simple"
    web.request("POST", "/api/settings", json={"updates": {"enabled": False}})
    assert "recovery" not in web.request("GET", "/api/settings")
    assert on_disk()["interface"]["mode"] == "simple"
