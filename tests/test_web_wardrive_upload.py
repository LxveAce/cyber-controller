"""Uploading a saved CSV requires no connected device. The response must reveal neither the
token nor the file contents. A fake handles the upload so no traffic leaves."""
from __future__ import annotations

import json
import urllib.request

import pytest

pytest.importorskip("flask")

from src.config import settings as app_settings
from src.core import wardrive_upload
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.uploads import keys
from src.ui.web.app import create_app
from tests.test_wardrive_upload import Replies


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, data_root, tmp_path):
    # Never touch the real machine's gate or settings file.
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


def _client(authed=True, audit=None):
    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                           host_shell_loopback=True, audit=audit)
    c = app.test_client()
    if authed:
        with c.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = c.application.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"
    return c


def _set_token(value="dGVzdDp0b2tlbg=="):
    s = app_settings.load_settings()
    s["uploads"]["wigle_token"] = value
    app_settings.save_settings(s)


def _csv(tmp_path):
    f = tmp_path / "wardrive.csv"
    f.write_text("WigleWifi-1.6\nMAC,SSID\nAA:BB:CC:DD:EE:FF,home\n", encoding="utf-8")
    return f


def test_upload_requires_auth():
    assert _client(authed=False).post("/api/wardrive/upload").status_code == 401


def test_upload_requires_csrf():
    r = _client().post("/api/wardrive/upload", json={"path": "x"})
    assert r.status_code == 403


def test_upload_requires_a_token(tmp_path):
    r = _client().post("/api/wardrive/upload", json={"path": str(_csv(tmp_path))},
                       headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 400
    assert "token" in r.get_json()["error"].lower()


def test_upload_requires_a_real_path():
    _set_token()
    assert _client().post("/api/wardrive/upload", json={}, headers={"X-CSRF-Token": "tok"}).status_code == 400
    r = _client().post("/api/wardrive/upload", json={"path": "/no/such/file.csv"},
                       headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 400


@pytest.fixture
def remote(monkeypatch):
    replies = Replies(monkeypatch)

    def forbid_redirects(request, **kwargs):
        target = urllib.request.HTTPRedirectHandler().redirect_request(
            request, None, 302, "Found", {}, "https://other.invalid/upload")
        pytest.fail(f"used urlopen, would forward auth: {target.has_header('Authorization')}")

    monkeypatch.setattr(urllib.request, "urlopen", forbid_redirects)
    return replies


def post_file(client, path):
    return client.post("/api/wardrive/upload", json={"path": str(path), "donate": True},
                       headers={"X-CSRF-Token": "tok"})


def test_upload_success_returns_transid(tmp_path, remote):
    _set_token()
    remote.replies.append((200, '{"success":true,"transid":"20260812-00042"}'))
    r = post_file(_client(), _csv(tmp_path))
    assert r.status_code == 200
    assert r.json == {"ok": True, "transid": "20260812-00042", "message": "WiGLE took the file",
                      "format": "WiGLE CSV"}
    (host, method, path, headers, body, timeout), = remote.calls
    assert (host, method, path, timeout) == ("api.wigle.net", "POST", "/api/v2/file/upload", 60)
    assert headers["Authorization"] == "Basic dGVzdDp0b2tlbg=="
    assert b'name="donate"\r\n\r\non\r\n' in body
    assert "dGVzdDp0b2tlbg==" not in json.dumps(r.json)


def test_local_upload_never_follows_a_redirect(tmp_path, remote):
    _set_token()
    client, path = _client(), _csv(tmp_path)
    for host in ("api.wigle.net", "other.invalid"):
        remote.location = f"https://{host}/elsewhere"
        for status in (301, 302, 303, 307, 308):
            remote.calls.clear()
            remote.replies.append((status, '{"success":true,"message":"duplicate"}'))
            r = post_file(client, path)
            assert r.status_code == 502 and r.json["state"] == "rejected"
            assert not r.json["ok"] and "redirect" in r.json["error"]
            assert [call[:3] for call in remote.calls] == [
                ("api.wigle.net", "POST", "/api/v2/file/upload")]


def test_upload_error_is_surfaced_not_raised(tmp_path, remote):
    _set_token()
    client, path = _client(), _csv(tmp_path)
    cases = [(401, "bad token", "auth"), (200, "{}", "unconfirmed"),
             (200, '{"success":false,"message":"duplicate"}', "duplicate"),
             (200, '{"success":false,"message":"dGVzdDp0b2tlbg=="}', "rejected"),
             (200, '{"success":true,"extra":"' + "a" * 65536 + '"}', "unconfirmed"),
             (503, "", "retry")]
    for status, text, state in cases:
        remote.replies.append((status, text))
        r = post_file(client, path)
        assert r.status_code == 502 and r.json["state"] == state and r.json["ok"] is False
        assert "WiGLE" in r.json["error"] and "dGVzdDp0b2tlbg==" not in r.text
    assert len(remote.calls) == len(cases)


def test_unreadable_or_empty_file_does_not_make_a_request(tmp_path, remote, monkeypatch):
    _set_token()
    client, path = _client(), _csv(tmp_path)
    path.write_bytes(b"")
    r = post_file(client, path)
    assert r.status_code == 400 and not r.json["ok"] and "empty" in r.json["error"]

    def gone(*args):
        raise FileNotFoundError("private path")

    monkeypatch.setattr(wardrive_upload, "open", gone, raising=False)
    r = post_file(client, path)
    assert r.status_code == 400 and not r.json["ok"] and "private" not in r.text
    assert not remote.calls


def test_malformed_key_is_refused_before_contact(tmp_path, remote, monkeypatch):
    client = _client()
    monkeypatch.setattr(keys, "key", lambda service: "bad key")
    r = post_file(client, _csv(tmp_path))
    assert r.status_code == 400 and not r.json["ok"] and "space" in r.json["error"]
    assert not remote.calls
