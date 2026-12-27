from contextlib import nullcontext
from functools import wraps
from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask, request

from src.config import settings as app_settings
from src.core.field.codec import Page
from src.core.field.mesh import LoraOperator, MeshMessage
from src.ui.web import lora_api


@pytest.fixture
def web():
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY="test")
    radio, sender = Mock(), Mock()
    radio.submission_lock = RLock()
    radio.radio.return_value = object()
    radio.status.return_value = {"running": False, "session_id": None}
    settings = {"lora": {"country": "US", "tx_dbm": 10}}

    def patch(change):
        settings["lora"].update(change["lora"])
        return settings

    def csrf(view):
        @wraps(view)
        def checked(**given):
            if request.headers.get("X-CSRF-Token") != "test":
                return {}, 403
            return view(**given)
        return checked

    ctx = SimpleNamespace(
        admit=lambda: sender.stopped,
        requires_auth=lambda view: view, requires_csrf=csrf, limited=lambda: False,
        starting=lambda: nullcontext(True),
        local_only=True, behind_proxy=False, load_settings=lambda: settings, patch_settings=patch,
        service={"lora": radio, "lora_sender": sender}.get,
    )
    lora_api.register(app, ctx)
    app.extensions["cc_field"] = ctx
    client = app.test_client()
    with client.session_transaction() as signed_in:
        signed_in["user"] = "operator"

    def post(path, data=None, **kwargs):
        return client.post("/api/lora/" + path, json=data or {},
                           headers={"X-CSRF-Token": "test"}, **kwargs)

    return client, post, radio, sender


def test_saved_plan_is_unreadable(web, data_root):
    client, post, radio, _ = web
    client.application.extensions["cc_field"].load_settings = app_settings.load_settings
    app_settings.patch_settings({"lora": {"country": "US", "networks": "broken"}})
    response = post("listen")
    assert response.status_code == 400
    assert response.json["error"] == "Choose a listening plan."
    radio.start.assert_not_called()


def test_listener_uses_local_radio_and_leaves_drive_in_control(web, monkeypatch):
    client, post, radio, _ = web
    monkeypatch.setattr(lora_api.radios, "list_radios", lambda: [
        {"bus": 1, "address": 2, "product": "USB", "serial": "private"},
    ])
    assert client.get("/api/lora/radios").json["rows"] == [
        {"id": "lora:1-2", "label": "USB (lora:1-2)"}]
    options = {"radio_id": "lora:1-2", "country": "GB", "networks": ["meshcore"], "lorawan": False}
    assert post("listen", options, environ_overrides={"REMOTE_ADDR": "192.0.2.1"}).status_code == 403
    assert post("listen", dict(options, country="ZZ")).status_code == 400
    radio.start.assert_not_called()
    radio.start.return_value = {"ok": True, "running": True}
    assert post("listen", options).json["running"]
    radio.start.assert_called_once_with(None, options)
    assert client.get("/api/lora/state").json["country"] == "GB"
    radio.status.return_value = {"running": True, "session_id": "drive"}
    assert post("listen/stop").status_code == post("listen", options).status_code == 409
    radio.stop.assert_not_called()


def test_live_pages_and_pending_chat_have_independent_progress(web):
    client, _, radio, sender = web
    radio.chat.return_value = Page([], 7, 0)
    sender.messages.return_value = [
        MeshMessage("mine-1", "meshcore", 0, "Me", None, "hello", 1, True, "sending", 0, "")]
    sender.permission.return_value = {"ok": True, "used_s": 2, "allowed_s": 180}
    chat = client.get("/api/lora/chat?cursor=7&limit=900").json
    radio.chat.assert_called_once_with(7, 500)
    assert chat["next_cursor"] == 7 and chat["outgoing"][0]["state"] == "sending"
    assert chat["permissions"]["meshcore"]["used_s"] == 2
    radio.operators.return_value = [LoraOperator("abcdef", "Example", True, 1, 2, 3, -72, True)]
    assert client.get("/api/lora/operators").json["rows"][0]["net_id"] == "abcdef"


def test_chat_uses_signed_in_person_and_explicit_confirmation(web):
    client, post, _, sender = web
    body = {"text": "hello", "network": "meshcore"}
    assert client.post("/api/lora/chat", json=body).status_code == 403
    assert post("chat", dict(body, user="other")).status_code == 400
    assert post("chat", dict(body, confirm="true")).status_code == 400
    sender.submit.assert_not_called()
    sender.submit.return_value = {"error": "confirm_required", "status": 409, "level": "lab-only"}
    response = post("chat", body)
    assert response.status_code == 409 and response.json == sender.submit.return_value
    sender.submit.assert_called_once_with("meshcore", "hello",
                                          user="operator", confirmed=False, stopped=sender.stopped)
    sender.submit.return_value = {"ok": True, "state": "sent"}
    assert post("chat", dict(body, confirm=True)).json == sender.submit.return_value
    sender.submit.assert_called_with("meshcore", "hello",
                                     user="operator", confirmed=True, stopped=sender.stopped)
    assert post("chat/stop").json["ok"]
    sender.cancel_all.assert_called_once_with()


@pytest.mark.parametrize("readings", [(None,), (object(), object())], ids=["absent", "changed"])
def test_chat_refuses_a_missing_or_replaced_radio_even_with_confirmation(web, readings):
    _, post, listener, sender = web
    listener.radio.side_effect = readings
    answer = post("chat", {"text": "hello", "network": "meshcore", "confirm": True})
    assert answer.status_code == 409
    assert answer.json == {"error": "Radio unavailable. Check the listener before sending."}
    sender.submit.assert_not_called()


def test_identity_only_changes_public_preferences(web):
    client, post, _, _ = web
    assert post("identity", {"alias_mc": "a:b"}).status_code == 400
    assert post("identity", {"sending": True, "tx_dbm": 20}).status_code == 400
    assert post("identity", {"short_mt": "  ABC ", "alias_mc": "Test"}).json["ok"]
    assert client.get("/api/lora/identity").json == {
        "short_mt": "ABC", "alias_mt": "", "alias_mc": "Test", "sending": False}
