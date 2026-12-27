"""A stop or a close while a socket event waits must still count."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event, get_ident
from unittest.mock import Mock

import pytest

from src.core.lifecycle import CallbackScope
from src.ui.web import app as webapp
from tests.test_stop_before_a_start import PORT, REFUSED
from tests.test_stop_before_the_body import WAIT, Sender
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401
from tests.workspace.test_wire_terminal import desk  # noqa: F401


@pytest.mark.parametrize("held, meanwhile", [
    ("room", "close"), ("count", "close"), ("count", "password"), ("session", "stop"),
])
def test_waiting_event(desk, monkeypatch, held, meanwhile):  # noqa: F811
    board = desk.board(PORT)
    scope = CallbackScope()
    desk.start(lifecycle=scope)
    sender = Sender(desk.app, desk.client)
    page = desk.sio.test_client(desk.app, flask_test_client=desk.client,
                                auth={"csrf": desk.headers["X-CSRF-Token"]})
    assert page.is_connected()
    reached, resume = Event(), Event()
    questions = []

    def observe(owner, name, question):
        original = getattr(owner, name)

        def ask(*args, **kwargs):
            if get_ident() == worker:
                questions.append(question)
                if question == held:
                    reached.set()
                    assert resume.wait(WAIT)
            return original(*args, **kwargs)

        monkeypatch.setattr(owner, name, ask)

    with ThreadPoolExecutor(1) as pool:
        worker = pool.submit(get_ident).result()
        observe(desk.sio, "taken", "room")
        observe(desk.field, "admit", "count")
        observe(webapp, "csrf_valid", "session")
        pending = pool.submit(page.emit, "send_command", {"port": PORT, "command": "help"})
        try:
            assert reached.wait(WAIT), questions
            if meanwhile == "close":
                desk.app.extensions["cc_begin_close"]()
                if held == "count":
                    with pytest.raises(TimeoutError, match="callbacks did not finish"):
                        scope.close(timeout=0.01)
            elif meanwhile == "password":
                desk.app.extensions["cc_web_credentials"].set_password("replacement-test-password")
            else:
                sender._stop_all()
                assert sender.answers[-1].status_code == 200
        finally:
            resume.set()
            pending.result(timeout=WAIT)
    assert questions == (["room"] if held == "room" else ["room", "count", "session"])
    if held == "count" and meanwhile == "close":
        assert board.wire == ["help\n"]
    else:
        assert all(line == "stopscan\n" for line in board.wire), board.wire
    lines = [event["args"][0]["line"] for event in page.get_received()
             if event["name"] == "serial_output"]
    if meanwhile == "stop":
        assert "[" + REFUSED.format("command") + "]" in lines
    elif board.wire:
        assert lines == ["> help"]
    else:
        assert not lines
    page.disconnect()


def test_server_checks_room_before_opening_a_session(desk, monkeypatch):  # noqa: F811
    desk.start()
    session = Mock(side_effect=AssertionError("opened a session"))
    monkeypatch.setattr(desk.sio, "_handle_event", session)
    server = desk.sio.server
    assert server.handlers["/"]["send_command"]("unknown", {}) is server.not_handled
    session.assert_not_called()


def test_library_receives_a_session_guard_without_a_room_check(desk, monkeypatch):  # noqa: F811
    captured = {}
    original = webapp.SocketIO.on

    def capture(self, message, namespace=None):
        def register(handler):
            captured[message] = handler
            return original(self, message, namespace=namespace)(handler)
        return register

    monkeypatch.setattr(webapp.SocketIO, "on", capture)
    desk.start()
    monkeypatch.setattr(desk.sio, "taken", Mock(side_effect=AssertionError("asked room twice")))
    with desk.app.test_request_context():
        assert captured["subscribe_serial"]({}) == {"following": False, "reason": "signed-out"}
        assert captured["send_command"]({}) is None
