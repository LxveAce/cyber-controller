"""Only sockets accepted by the app may exchange application messages."""

import ast
import inspect
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

flask_socketio = pytest.importorskip("flask_socketio")

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.security import web_auth
from src.ui.web import app as webapp
from src.ui.web import crack_file_api, tool_lines


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    monkeypatch.setenv("CC_WEB_HOST_SHELL", "1")
    monkeypatch.setenv("CC_WEB_ALLOW_LAN", "0")
    monkeypatch.setattr(web_auth, "_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(web_auth, "_WEB_AUTH_FILE", tmp_path / "web_auth.json")
    monkeypatch.setattr(web_auth, "_SECRET_KEY_FILE", tmp_path / "web_secret.key")


@pytest.fixture
def web(monkeypatch):
    bus, devices, audit = EventBus(), DeviceManager(), Mock()
    shell = Mock()
    monkeypatch.setattr(webapp.host_shell, "HostShellSession", shell)
    monkeypatch.setattr(devices, "scan_ports", lambda: [])
    app, sockets = webapp.create_app(devices, FlashEngine(), bus, TargetPool(bus),
                                     host_shell_loopback=True, audit=audit)
    http = app.test_client()
    with http.session_transaction() as session:
        session.update(authenticated=True, user="admin", csrf="test-token",
                       cred_gen=app.extensions["cc_web_credentials"].generation)

    def connect():
        return sockets.test_client(app, flask_test_client=http, auth={"csrf": "test-token"},
                                   headers={"Host": "localhost"})

    try:
        yield SimpleNamespace(app=app, sockets=sockets, server=sockets.server, bus=bus,
                              devices=devices, audit=audit, shell=shell, http=http, connect=connect)
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()


def test_broadcasts_only_reach_the_accepted_room(web):
    sockets = web.sockets

    @sockets.on("announce")
    def announce():
        flask_socketio.emit("notice", {}, broadcast=True)
        flask_socketio.send("second", broadcast=True)

    page, outside = web.connect(), web.connect()
    assert page.is_connected() and outside.is_connected()
    sid = web.server.manager.sid_from_eio_sid(outside.eio_sid, "/")
    web.server.leave_room(sid, "taken")
    web.bus.publish("target.added", {})
    sockets.emit("os_work", {})
    sockets.emit("serial_open", {})
    sockets.emit("empty", to=[])
    sockets.emit("no_to", to=None)
    sockets.emit("no_room", room=None)
    sockets.send("first")
    page.emit("announce")
    assert [event["name"] for event in page.get_received()] == [
        "target_discovered", "os_work", "serial_open", "empty", "no_to", "no_room",
        "message", "notice", "message",
    ]
    assert outside.get_received() == []


@pytest.mark.parametrize("local,room", [(True, crack_file_api.HERE), (False, tool_lines.ELSEWHERE)])
def test_only_accepted_sockets_join_location_rooms(web, monkeypatch, local, room):
    monkeypatch.setattr(webapp.gate_api, "made_here", lambda proxy: local)
    join = webapp.join_room
    memberships = []

    def joining(name):
        sid = webapp.request.sid
        memberships.append((name, web.server.rooms(sid)))
        join(name)
        web.sockets.emit("progress", {}, to=room)

    monkeypatch.setattr(webapp, "join_room", joining)
    page = web.connect()
    assert page.is_connected()
    assert [name for name, _ in memberships] == [room]
    assert "taken" in memberships[0][1]
    assert [event["name"] for event in page.get_received()] == ["progress"]


def _socket_uses(tree):
    """Check the text of src/ui/web only. Cannot see getattr or the socket server
    itself handed on under another name. The bare SocketIO in src/ui/packaged_smoke.py
    checks the build and serves no pages.
    """
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    listeners = {child for node in ast.walk(tree)
                 if isinstance(node, ast.FunctionDef) and node.name == "_serve_owned"
                 for child in ast.walk(node)}
    allowed = {"eio", "handlers", "shutdown", "disconnect", "enter_room", "get_environ",
               "not_handled", "manager"}
    imports = {"SocketIO", "emit", "join_room", "leave_room"}
    servers, forbidden = [], []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "flask_socketio":
            if any(item.name not in imports or item.asname for item in node.names):
                forbidden.append(node.lineno)
        if isinstance(node, ast.Import) and any(i.name == "flask_socketio" for i in node.names):
            forbidden.append(node.lineno)
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id == "Sockets":
                servers.append(node.lineno)
            if getattr(node.func, "id", None) == "SocketIO":
                forbidden.append(node.lineno)
        if not isinstance(node, ast.Attribute):
            continue
        if node.attr in {"call", "_send_packet", "SocketIO"}:
            forbidden.append(node.lineno)
        if node.attr == "server":
            # _ListenerCleanup owns the Werkzeug listener in _serve_owned.
            if node in listeners and getattr(node.value, "id", None) in {"self", "owner"}:
                continue
            use = parents[node]
            if not isinstance(use, ast.Attribute) or use.attr not in allowed:
                forbidden.append(node.lineno)
            elif use.attr == "manager" and getattr(parents[use], "attr", None) not in {
                "is_connected", "get_participants",
            }:
                forbidden.append(node.lineno)
    return servers, forbidden


def test_only_one_server_and_no_direct_sends():
    servers, forbidden = [], []
    root = Path(webapp.__file__).parent
    for path in root.rglob("*.py"):
        made, problems = _socket_uses(ast.parse(path.read_bytes()))
        servers.extend((path.name, line) for line in made)
        forbidden.extend((path.name, line) for line in problems)
    assert not forbidden
    assert [name for name, _ in servers] == ["app.py"]


def test_direct_sends_are_detected():
    additions = [
        "SocketIO(app)", "sockets.call()", "from flask_socketio import call",
        "import flask_socketio as other", "sockets.server.emit()", "sockets.server.send()",
        "sockets.server.call()", "sockets.server.manager.emit()", "sockets.server._send_packet()",
        "other = sockets.server", "other = sockets.server.manager",
    ]
    tree = ast.parse(Path(webapp.__file__).read_bytes())
    tree.body.extend(ast.parse("\n".join(additions)).body)
    assert set(_socket_uses(tree)[1]) == set(range(1, len(additions) + 1))


def _change_password(web):
    response = web.http.post("/api/web-password", headers={"X-CSRF-Token": "test-token"},
                             json={"username": "admin", "current_password": "test-pass-123",
                                   "new_password": "changed-pass-456"})
    assert response.status_code == 200


def _state(web, name):
    handler = inspect.unwrap(web.server.handlers["/"]["disconnect"])
    return inspect.getclosurevars(handler).nonlocals[name]


def test_all_events_require_room_membership_even_during_close(web, monkeypatch):
    page = web.connect()
    assert page.is_connected()
    sid = web.server.manager.sid_from_eio_sid(page.eio_sid, "/")
    web.server.leave_room(sid, "taken")
    dispatch = Mock()
    monkeypatch.setattr(web.sockets, "_handle_event", dispatch)
    handlers = web.server.handlers["/"]
    assert "host_shell_open" in handlers
    for closing in (False, True):
        if closing:
            web.app.extensions["cc_begin_close"]()
        results = {event: handler(sid) for event, handler in handlers.items()
                   if event not in {"connect", "disconnect"}}
        dispatch.assert_not_called()
        assert all(value is web.server.not_handled for value in results.values()), results


def test_only_the_server_environment_can_start_a_handshake(web, monkeypatch):
    page = web.connect()
    sid = web.server.manager.sid_from_eio_sid(page.eio_sid, "/")
    connect = web.server.handlers["/"]["connect"]
    dispatch = Mock()
    with monkeypatch.context() as patch:
        patch.setattr(web.sockets, "_handle_event", dispatch)
        for data in ((), ({},), ({"csrf": "test-token"},), ({"csrf": "other"},)):
            assert connect(sid, *data) is web.server.not_handled
        assert connect("absent") is False
        dispatch.assert_not_called()
    _change_password(web)
    assert not page.is_connected()


def test_cleanup_still_works_during_password_change(web, monkeypatch):
    page = web.connect()
    page.emit("host_shell_open")
    web.shell.return_value.start.assert_called_once()
    assert page.get_received()[0]["args"] == [{"open": True}]
    disconnect = web.server.disconnect
    held = Mock()
    monkeypatch.setattr(web.server, "disconnect", held)
    _change_password(web)
    held.assert_called_once()
    assert not _state(web, "_connected_sids")
    reply = page.emit("unsubscribe_serial", {"port": "example"}, callback=True)
    assert reply == {"port": "example", "following": False}
    page.emit("host_shell_close")
    web.shell.return_value.kill.assert_called_once()
    disconnect(*held.call_args.args, **held.call_args.kwargs)
    assert not page.is_connected()


@pytest.mark.parametrize("error", [RuntimeError, KeyError, TypeError])
@pytest.mark.parametrize("stage", ["check", "take", "join"])
def test_handshake_error_refuses_once_and_releases_every_room(
        web, monkeypatch, caplog, stage, error):
    owner, name = {
        "check": (webapp, "csrf_valid"),
        "take": (web.sockets, "take"),
        "join": (webapp, "join_room"),
    }[stage]
    original = getattr(owner, name)
    failure = error("handshake failed")
    attempts = []

    def fail_once(*args, **kwargs):
        attempts.append(webapp.request.sid)
        if len(attempts) == 1:
            raise failure
        return original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(owner, name, fail_once)
        page = web.connect()
    assert not page.is_connected()
    assert len(attempts) == 1
    assert any(record.exc_info and record.exc_info[1] is failure for record in caplog.records)
    assert all(call.args[0] != "ws_reject_csrf" for call in web.audit.record_repeat.call_args_list)
    assert not web.server.rooms(attempts[0])
    disconnect = Mock()
    monkeypatch.setattr(web.server, "disconnect", disconnect)
    _change_password(web)
    disconnect.assert_not_called()


@pytest.mark.parametrize("stage", ["check", "taken", crack_file_api.HERE, tool_lines.ELSEWHERE])
def test_disconnect_during_handshake_leaves_no_membership(web, monkeypatch, stage):
    manager = web.server.manager
    enter = manager.basic_enter_room
    valid = webapp.csrf_valid
    ended = []

    def end(sid):
        ended.append(sid)
        web.server.disconnect(sid)

    def checking(*args):
        if stage == "check" and not ended:
            end(webapp.request.sid)
        return valid(*args)

    def entering(sid, namespace, room, eio_sid=None):
        if stage == room:
            eio_sid = manager.eio_sid_from_sid(sid, namespace)
            end(sid)
        enter(sid, namespace, room, eio_sid=eio_sid)

    monkeypatch.setattr(webapp.gate_api, "made_here", lambda proxy: stage != tool_lines.ELSEWHERE)
    monkeypatch.setattr(webapp, "csrf_valid", checking)
    monkeypatch.setattr(manager, "basic_enter_room", entering)
    page = web.connect()
    sid, = ended
    assert not page.is_connected()
    assert not web.server.rooms(sid)
    assert not _state(web, "_connected_sids")


def test_departure_during_port_lookup_cannot_recreate_an_ask(web, monkeypatch):
    asks = _state(web, "_serial_asks")
    scans = []

    def scan():
        scans.append(webapp.request.sid)
        web.server.disconnect(webapp.request.sid)
        return []

    monkeypatch.setattr(web.devices, "scan_ports", scan)
    for ask in range(3):
        page = web.connect()
        assert page.is_connected()
        page.emit("subscribe_serial", {"port": "unknown", "ask": ask})
        assert not page.is_connected()
    assert len(set(scans)) == 3
    assert not asks
