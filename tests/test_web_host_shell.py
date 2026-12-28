"""Host shell handlers may exist only on a loopback server with explicit opt-in. The enabled
case checks a real echo round trip."""
from __future__ import annotations

import time

import pytest

pytest.importorskip("flask")

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.security.web_auth import new_csrf_token
from src.ui.web.app import create_app
from tests.support.shell_process import stand_in


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    monkeypatch.delenv("CC_WEB_HOST_SHELL", raising=False)
    monkeypatch.delenv("CC_WEB_ALLOW_LAN", raising=False)


def _make(loopback: bool):
    return create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                      host_shell_loopback=loopback)


def _http(app):
    c = app.test_client()
    token = new_csrf_token()
    with c.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = c.application.extensions["cc_web_credentials"].generation
        sess["csrf"] = token
    return c, token


def _sio(app, socketio, token, http_client):
    sio = socketio.test_client(app, flask_test_client=http_client, auth={"csrf": token})
    assert sio.is_connected()
    return sio


def test_probe_disabled_by_default():
    app, _ = _make(loopback=True)
    c, _tok = _http(app)
    r = c.get("/api/host-shell")
    assert r.status_code == 200
    body = r.get_json()
    assert body["enabled"] is False
    assert "CC_WEB_HOST_SHELL" in body["reason"]


def test_probe_enabled_when_loopback_and_opted_in(monkeypatch):
    monkeypatch.setenv("CC_WEB_HOST_SHELL", "1")
    app, _ = _make(loopback=True)
    c, _tok = _http(app)
    body = c.get("/api/host-shell").get_json()
    assert body["enabled"] is True


def test_probe_refused_on_lan_even_when_opted_in(monkeypatch):
    monkeypatch.setenv("CC_WEB_HOST_SHELL", "1")
    monkeypatch.setenv("CC_WEB_ALLOW_LAN", "1")
    app, _ = _make(loopback=False)
    c, _tok = _http(app)
    body = c.get("/api/host-shell").get_json()
    assert body["enabled"] is False
    assert "LAN" in body["reason"]


def test_handlers_absent_when_disabled():
    app, socketio = _make(loopback=True)
    c, token = _http(app)
    sio = _sio(app, socketio, token, c)
    sio.emit("host_shell_open")
    time.sleep(0.5)
    received = sio.get_received()
    kinds = {ev["name"] for ev in received}
    assert "host_shell_status" not in kinds
    assert "host_shell_output" not in kinds
    sio.disconnect()


def test_open_echo_roundtrip_when_enabled(monkeypatch):
    monkeypatch.setenv("CC_WEB_HOST_SHELL", "1")
    app, socketio = _make(loopback=True)
    c, token = _http(app)
    sio = _sio(app, socketio, token, c)

    sio.emit("host_shell_open")
    tok = "CC_C2_ECHO_5B9D"
    seen_open = False
    output = []
    sio.emit("host_shell_input", {"data": f"echo {tok}\n"})
    deadline = time.time() + 12
    while time.time() < deadline:
        for ev in sio.get_received():
            if ev["name"] == "host_shell_status" and ev["args"] and ev["args"][0].get("open"):
                seen_open = True
            if ev["name"] == "host_shell_output" and ev["args"]:
                output.append(ev["args"][0].get("text", ""))
        if tok in "".join(output):
            break
        time.sleep(0.2)

    joined = "".join(output)
    assert seen_open, "never got host_shell_status open"
    assert tok in joined, f"echo token not seen; output={joined!r}"
    sio.emit("host_shell_close")
    sio.disconnect()


def test_input_before_open_is_reported(monkeypatch):
    monkeypatch.setenv("CC_WEB_HOST_SHELL", "1")
    app, socketio = _make(loopback=True)
    c, token = _http(app)
    sio = _sio(app, socketio, token, c)
    sio.emit("host_shell_input", {"data": "echo nope\n"})
    time.sleep(0.4)
    texts = "".join(ev["args"][0].get("text", "")
                    for ev in sio.get_received() if ev["name"] == "host_shell_output" and ev["args"])
    assert "not open" in texts
    sio.disconnect()


def test_typing_in_the_host_terminal_is_counted_in_the_activity_log_not_written_key_by_key(
        monkeypatch, tmp_path):
    from src.security import win_acl
    from src.security.audit_trail import AuditTrail

    monkeypatch.setenv("CC_WEB_HOST_SHELL", "1")
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)
    trail = AuditTrail(tmp_path / "audit-trail.jsonl")
    app, socketio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                               host_shell_loopback=True, audit=trail)
    c, token = _http(app)
    sio = _sio(app, socketio, token, c)

    sio.emit("host_shell_open")
    deadline = time.time() + 12
    opened = False
    while time.time() < deadline and not opened:
        opened = any(ev["name"] == "host_shell_status" and ev["args"] and ev["args"][0].get("open")
                     for ev in sio.get_received())
        time.sleep(0.1)
    assert opened, "never got host_shell_status open"
    for letter in "echo ":
        sio.emit("host_shell_input", {"data": letter})
    sio.emit("host_shell_close")
    sio.disconnect()

    typed = [entry for entry in trail.entries if entry.action == "host_shell_input"]
    assert len(typed) == 1, "a line for every key"
    trail.flush()
    assert trail.entries[-1].details["repeats"] == 4


def _events(sio, until=lambda events: True, seconds=5):
    """What the socket heard. A shell's end is told from its reader thread."""
    events, deadline = [], time.time() + seconds
    while True:
        events += [(ev["name"], ev["args"][0]) for ev in sio.get_received()]
        if until(events) or time.time() > deadline:
            return events
        time.sleep(0.02)


def test_a_shell_that_ended_says_so_and_a_new_one_can_be_opened(monkeypatch):
    monkeypatch.setenv("CC_WEB_HOST_SHELL", "1")
    started = stand_in(monkeypatch)
    app, socketio = _make(loopback=True)
    c, token = _http(app)
    sio = _sio(app, socketio, token, c)
    sio.emit("host_shell_open")
    assert _events(sio) == [("host_shell_status", {"open": True})]
    sio.emit("host_shell_input", {"data": "exit\n"})
    assert started[0].typed == b"exit\n"
    started[0].leaves(0)
    ended = ("host_shell_status", {"open": False, "code": 0})
    assert _events(sio, lambda events: ended in events) == [
        ("host_shell_output", {"text": "\r\n[host shell exited (code 0)]\r\n"}), ended]

    sio.emit("host_shell_input", {"data": "echo late\n"})
    assert _events(sio) == [("host_shell_output", {"text": "[host shell not open]\r\n"})]
    assert started[0].typed == b"exit\n"
    sio.emit("host_shell_open")
    assert _events(sio) == [("host_shell_status", {"open": True})]
    sio.emit("host_shell_input", {"data": "dir\n"})
    assert [process.typed for process in started] == [b"exit\n", b"dir\n"]
    sio.disconnect()


def test_an_ended_shell_whose_process_lives_on_is_ended_too(monkeypatch):
    monkeypatch.setenv("CC_WEB_HOST_SHELL", "1")
    started = stand_in(monkeypatch)
    app, socketio = _make(loopback=True)
    c, token = _http(app)
    sio = _sio(app, socketio, token, c)
    sio.emit("host_shell_open")
    _events(sio)
    started[0].closes_its_output()
    heard = _events(sio, lambda events: any(name == "host_shell_status" for name, _ in events))
    assert ("host_shell_status", {"open": False, "code": None}) in heard
    assert started[0].poll() is not None
    sio.disconnect()


def test_an_end_is_told_although_the_process_will_not_go(monkeypatch):
    monkeypatch.setenv("CC_WEB_HOST_SHELL", "1")
    started = stand_in(monkeypatch)
    app, socketio = _make(loopback=True)
    c, token = _http(app)
    sio = _sio(app, socketio, token, c)
    sio.emit("host_shell_open")
    _events(sio)
    started[0].stubborn = True
    started[0].closes_its_output()
    ended = ("host_shell_status", {"open": False, "code": None, "running": True})
    heard = _events(sio, lambda events: ended in events)
    assert ended in heard
    assert not any("exited" in data.get("text", "") for _name, data in heard)
    sio.emit("host_shell_input", {"data": "echo late\n"})
    late = ("host_shell_output", {"text": "[host shell not open]\r\n"})
    assert late in _events(sio, lambda events: late in events)
    assert started[0].typed == b""
    started[0].stubborn = False
    sio.disconnect()
