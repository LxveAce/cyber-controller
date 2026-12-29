"""Host shell handlers may exist only on a loopback server with explicit opt-in. The enabled
case checks a real echo round trip."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("flask")

from src.core import host_shell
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


OPEN = ("host_shell_status", {"open": True})
SHUT = ("host_shell_status", {"open": False})
NOT_OPEN = ("host_shell_output", {"text": "[host shell not open]\r\n"})


def _exited(code):
    return ("host_shell_output", {"text": f"\r\n[host shell exited (code {code})]\r\n"})


@pytest.fixture
def older(monkeypatch):
    """A socket of the older page, which has no binding to tell two shells apart by."""
    monkeypatch.setenv("CC_WEB_HOST_SHELL", "1")
    started = stand_in(monkeypatch)
    app, socketio = _make(loopback=True)
    c, token = _http(app)

    def page():
        return _sio(app, socketio, token, c)

    sio = page()
    yield SimpleNamespace(app=app, started=started, socketio=socketio, sio=sio, page=page)
    for process in started:
        process.stubborn = False
        process.closes_its_output()
    if sio.is_connected():
        sio.disconnect()


def _readers():
    return [thread for thread in threading.enumerate() if thread.name == "host-shell-reader"]


def _done(threads):
    for thread in threads:
        thread.join(5)
        assert not thread.is_alive()


def _leaves(process):
    process.leaves(0)


def _leaves_its_output_held(process):
    process.leaves_its_output_held(0)


def _will_not_go(process):
    process.stubborn = True
    process.closes_its_output()


@pytest.mark.parametrize("ends", [_leaves, _leaves_its_output_held, _will_not_go])
def test_an_ended_shell_is_the_last_of_its_socket(older, ends):
    """Nothing marks what a shell of this page says, so a second one could be taken for the first.
    A status that the shell is over would make the page offer to reopen it on the same socket."""
    older.sio.emit("host_shell_open")
    first, = older.started
    ends(first)
    heard = _events(older.sio, lambda events: len(events) > 1)
    words = heard[1][1]["text"]
    assert heard == [OPEN, ("host_shell_output", {"text": words})]
    assert "may still be running" in words if ends is _will_not_go else heard[1] == _exited(0)

    older.sio.emit("host_shell_input", {"data": "dir\n"})
    assert _events(older.sio) == [NOT_OPEN]
    first.stubborn = False
    first.leaves(0)
    older.sio.emit("host_shell_open")
    assert _events(older.sio) == [SHUT]
    assert older.started == [first] and first.typed == b""

    # The page made its connection again, or was loaded again.
    older.sio.disconnect()
    again = older.page()
    again.emit("host_shell_open")
    again.emit("host_shell_input", {"data": "dir\n"})
    assert _events(again) == [OPEN]
    assert [process.typed for process in older.started] == [b"", b"dir\n"]
    again.disconnect()


def test_a_line_for_a_shell_whose_exit_was_not_noticed_yet_is_answered(older):
    older.sio.emit("host_shell_open")
    process, = older.started
    process.code = 0  # It has exited, and the thread that waits for it has not run since.
    older.sio.emit("host_shell_input", {"data": "dir\n"})
    assert _events(older.sio) == [OPEN, NOT_OPEN]
    assert process.typed == b""
    process.leaves(0)


def test_an_ended_shell_whose_process_lives_on_is_ended_too(older):
    older.sio.emit("host_shell_open")
    older.started[0].closes_its_output()
    _events(older.sio, lambda events: len(events) > 1)
    assert older.started[0].poll() is not None


def test_a_closed_shell_says_nothing_once_the_socket_has_another(older):
    older.sio.emit("host_shell_open")
    first = older.started[0]
    reader = _readers()
    first.leaves_its_output_held(0)
    _events(older.sio, lambda events: _exited(0) in events)
    first.says("between")
    said = ("host_shell_output", {"text": "between"})
    assert _events(older.sio, lambda events: said in events) == [said]

    older.sio.emit("host_shell_close")
    older.sio.emit("host_shell_open")
    first.says("late")
    first.closes_its_output()
    _done(reader)
    older.started[1].says("fresh")
    fresh = ("host_shell_output", {"text": "fresh"})
    assert _events(older.sio, lambda events: fresh in events) == [SHUT, OPEN, fresh]


@pytest.fixture
def held_end(monkeypatch):
    """Holds a shell's end between its mark and its words, until go_on is set."""
    words = host_shell.exit_words
    end = SimpleNamespace(threads=[], reached=threading.Event(), go_on=threading.Event())

    def held(*args, **options):
        end.threads.append(threading.current_thread())
        end.reached.set()
        assert end.go_on.wait(5)
        return words(*args, **options)

    monkeypatch.setattr(host_shell, "exit_words", held)
    yield end
    end.go_on.set()


def test_a_shell_that_ends_as_it_starts_still_says_how(older, monkeypatch, held_end):
    begin = host_shell.HostShellSession.start

    def over_at_once(session):
        begin(session)
        older.started[0].leaves(3)
        assert held_end.reached.wait(5)

    monkeypatch.setattr(host_shell.HostShellSession, "start", over_at_once)
    older.sio.emit("host_shell_open")
    held_end.go_on.set()
    _done(held_end.threads)
    assert _events(older.sio) == [OPEN, _exited(3)]


@pytest.mark.parametrize("during_the_start", [False, True])
def test_a_slow_answer_that_a_shell_is_closed_comes_before_the_next_one_opens(
        older, monkeypatch, during_the_start):
    begin, send, said = host_shell.HostShellSession.start, older.socketio.emit, []
    opens = threading.Thread(target=older.sio.emit, args=("host_shell_open",), daemon=True)
    last_answer = threading.Event()

    def closed_at_once(session):
        begin(session)
        if during_the_start and len(older.started) == 1:
            older.sio.emit("host_shell_close")
            last_answer.set()

    def slow(event, data=None, **where):
        if (event, data) == SHUT and last_answer.is_set() and not opens.ident:
            opens.start()
            opens.join(0.5)
        said.append((event, data))
        send(event, data, **where)

    monkeypatch.setattr(host_shell.HostShellSession, "start", closed_at_once)
    monkeypatch.setattr(older.socketio, "emit", slow)
    older.sio.emit("host_shell_open")
    if not during_the_start:
        last_answer.set()
        older.sio.emit("host_shell_close")
    _done([opens])
    assert len(older.started) == 2 and older.started[1].poll() is None
    assert [event for event in said if event[0] == "host_shell_status"][-1] == OPEN


def test_a_closed_shell_s_end_is_not_told_after_the_next_one_opened(older, held_end):
    older.sio.emit("host_shell_open")
    older.sio.emit("host_shell_close")
    assert held_end.reached.wait(5)
    older.sio.emit("host_shell_open")
    held_end.go_on.set()
    _done(held_end.threads)
    assert _events(older.sio) == [OPEN, SHUT, OPEN]


def test_a_close_that_ends_late_says_nothing_of_the_next_shell(older, monkeypatch):
    kill = host_shell.HostShellSession.kill
    reached, go_on = threading.Event(), threading.Event()

    def slow_at_first(session):
        if not reached.is_set():
            reached.set()
            assert go_on.wait(5)
        kill(session)

    monkeypatch.setattr(host_shell.HostShellSession, "kill", slow_at_first)
    older.sio.emit("host_shell_open")
    late = threading.Thread(target=older.sio.emit, args=("host_shell_close",), daemon=True)
    late.start()
    assert reached.wait(5)
    older.sio.emit("host_shell_close")
    older.sio.emit("host_shell_open")
    go_on.set()
    _done([late])
    assert older.started[1].poll() is None
    assert [event for event in _events(older.sio) if event[0] == "host_shell_status"] == [
        OPEN, SHUT, OPEN]


def test_a_page_found_gone_as_its_shell_speaks_holds_up_no_other(older, monkeypatch):
    """Engine.IO runs the disconnect on the thread whose send finds the page gone."""
    older.sio.emit("host_shell_open")
    reader = _readers()
    other = older.page()

    def asks_and_opens():
        with older.app.test_request_context(environ_base={"REMOTE_ADDR": "127.0.0.1"}):
            assert older.app.extensions["cc_host_shell"].state("another") is False
        other.emit("host_shell_open")

    opens = threading.Thread(target=asks_and_opens, daemon=True)
    send = older.socketio.emit

    def finds_it_gone(event, data=None, **where):
        if (data or {}).get("text") == "anyone there":
            opens.start()
            opens.join(0.5)  # It waits here for the lock this send holds.
            older.sio.disconnect()
            return
        send(event, data, **where)

    monkeypatch.setattr(older.socketio, "emit", finds_it_gone)
    older.started[0].says("anyone there")
    _done([*reader, opens])
    assert older.started[0].poll() is not None
    assert _events(other) == [OPEN]
    other.disconnect()
