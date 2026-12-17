"""A reconnect between inventory polls leaves the client unaware that its connection changed.
The subscription must follow the replacement without a new request. Use the device manager's
open or attach methods with fake links. Editing the connection map directly skips the
notification."""
from __future__ import annotations

import threading

import pytest

pytest.importorskip("flask")

from flask import session

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.models.device import Device
from src.ui.web import app as webapp


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


class FakeLink:
    """A fake link with the same callback registration and removal as SerialConnection."""

    is_connected = True

    def __init__(self, port: str) -> None:
        self.port = port
        self.callbacks: list = []

    def on_line(self, cb) -> None:
        self.callbacks.append(cb)

    def remove_line_callback(self, cb) -> None:
        try:
            self.callbacks.remove(cb)
        except ValueError:
            pass

    def on_state_change(self, cb) -> None:  # attach_connection wires state mirroring; no-op here
        pass

    def connect(self) -> None:
        self.is_connected = True

    def disconnect(self) -> None:
        self.is_connected = False

    def write(self, text) -> None:  # pragma: no cover - guard: this UI path never writes
        raise AssertionError("no device writes in this test")

    def emit_line(self, text: str) -> None:
        for cb in list(self.callbacks):
            cb(text)


def _capture_socket_handlers(monkeypatch) -> dict:
    captured: dict = {}
    orig_on = webapp.SocketIO.on

    def patched_on(self, message, namespace=None):
        deco = orig_on(self, message, namespace=namespace)

        def capturing(handler):
            captured[message] = handler
            return deco(handler)

        return capturing

    monkeypatch.setattr(webapp.SocketIO, "on", patched_on)
    return captured


def _build(monkeypatch, ports):
    captured = _capture_socket_handlers(monkeypatch)
    monkeypatch.setattr(webapp, "emit", lambda *a, **k: None)  # neutralize the ack (no socket ctx)
    # Outside a socket there is no room to join or leave either.
    monkeypatch.setattr(webapp, "join_room", lambda *a, **k: None)
    monkeypatch.setattr(webapp, "leave_room", lambda *a, **k: None)

    dm = DeviceManager()
    links: dict = {}
    for port in ports:
        dev = Device(port=port, name="Sim " + port, firmware="generic", connected=True)
        dm.add_device(dev)
        link = FakeLink(port)
        dm.attach_connection(dev, link)
        links[port] = link

    app, sio = webapp.create_app(dm, FlashEngine(), EventBus(), TargetPool())
    emits: list = []
    monkeypatch.setattr(sio, "emit", lambda *a, **k: emits.append(a))
    subscribe = captured["subscribe_serial"]

    def do_subscribe(port, ip="10.0.0.1"):
        with app.test_request_context(environ_base={"REMOTE_ADDR": ip}):
            session["authenticated"] = True
            session["cred_gen"] = app.extensions["cc_web_credentials"].generation
            subscribe({"port": port})

    def lines_for(port):
        return [a[1]["line"] for a in emits if a[0] == "serial_output" and a[1].get("port") == port]

    return dm, links, emits, do_subscribe, lines_for


def _replace(dm, port, links):
    """Replace the connection without an intervening disconnect sample."""
    dev = dm.get_device(port)
    new_link = FakeLink(port)
    dm.attach_connection(dev, new_link)
    links[port] = new_link
    return new_link


def test_fast_reconnect_delivers_on_replaced_connection(monkeypatch):
    dm, links, emits, do_subscribe, lines_for = _build(monkeypatch, ["COM7"])
    do_subscribe("COM7")
    old = links["COM7"]
    old.emit_line("BEFORE")
    assert lines_for("COM7") == ["BEFORE"]

    new = _replace(dm, "COM7", links)
    emits.clear()
    new.emit_line("C7_FAST_RECONNECT")
    assert lines_for("COM7") == ["C7_FAST_RECONNECT"]

    emits.clear()
    old.emit_line("SHOULD_NOT_APPEAR")
    assert lines_for("COM7") == []


def test_repeated_replacement_never_duplicates(monkeypatch):
    dm, links, emits, do_subscribe, lines_for = _build(monkeypatch, ["COM7"])
    do_subscribe("COM7")
    first = links["COM7"]
    second = _replace(dm, "COM7", links)
    third = _replace(dm, "COM7", links)

    emits.clear()
    third.emit_line("ONCE")
    assert lines_for("COM7") == ["ONCE"]
    assert len(third.callbacks) == 1

    emits.clear()
    first.emit_line("stale1")
    second.emit_line("stale2")
    assert lines_for("COM7") == []


def test_output_isolation_across_ports_after_replace(monkeypatch):
    dm, links, emits, do_subscribe, lines_for = _build(monkeypatch, ["COM7", "COM8"])
    do_subscribe("COM7", ip="10.0.0.1")
    do_subscribe("COM8", ip="10.0.0.2")
    _replace(dm, "COM8", links)

    emits.clear()
    links["COM7"].emit_line("A_LINE")
    assert lines_for("COM7") == ["A_LINE"] and lines_for("COM8") == []

    emits.clear()
    links["COM8"].emit_line("B_LINE")
    assert lines_for("COM8") == ["B_LINE"] and lines_for("COM7") == []


def test_resubscribe_stays_single_callback(monkeypatch):
    dm, links, emits, do_subscribe, lines_for = _build(monkeypatch, ["COM7"])
    do_subscribe("COM7")
    do_subscribe("COM7")
    link = links["COM7"]
    assert len(link.callbacks) == 1

    emits.clear()
    link.emit_line("ONE")
    assert lines_for("COM7") == ["ONE"]


def test_ordinary_disconnect_then_reconnect_recovers(monkeypatch):
    dm, links, emits, do_subscribe, lines_for = _build(monkeypatch, ["COM7"])
    do_subscribe("COM7")
    dm.close_connection("COM7")
    assert dm.get_connection("COM7") is None

    new = _replace(dm, "COM7", links)
    emits.clear()
    new.emit_line("AFTER_RECONNECT")
    assert lines_for("COM7") == ["AFTER_RECONNECT"]


def test_hook_ignores_stale_out_of_order_open_callback(monkeypatch):
    # A late notification can name a stale link. Look up the current connection before binding
    # the callback.
    dm, links, emits, do_subscribe, lines_for = _build(monkeypatch, ["COM7"])
    do_subscribe("COM7")
    old = links["COM7"]
    new = _replace(dm, "COM7", links)

    dm._fire_conn_opened("COM7", old)
    emits.clear()
    new.emit_line("NEW")
    assert lines_for("COM7") == ["NEW"]
    emits.clear()
    old.emit_line("OLD")
    assert lines_for("COM7") == []

    stray = FakeLink("COM7")
    dm._fire_conn_opened("COM7", stray)
    emits.clear()
    stray.emit_line("STRAY")
    assert lines_for("COM7") == []
    emits.clear()
    new.emit_line("STILL")
    assert lines_for("COM7") == ["STILL"]


def test_concurrent_subscribe_and_replace_delivers_on_current(monkeypatch):
    # Resolve and bind under the same lock. Otherwise a replacement between those calls leaves
    # the subscription on the old link.
    for _ in range(40):
        dm, links, emits, do_subscribe, lines_for = _build(monkeypatch, ["COM7"])
        do_subscribe("COM7")
        first = links["COM7"]
        gate = threading.Barrier(2, timeout=5.0)
        errors: list = []

        def resubscribe():
            try:
                gate.wait()
                do_subscribe("COM7")
            except Exception as exc:  # pragma: no cover - surfaced via errors
                errors.append(exc)

        def replace():
            try:
                gate.wait()
                _replace(dm, "COM7", links)
            except Exception as exc:  # pragma: no cover - surfaced via errors
                errors.append(exc)

        t1 = threading.Thread(target=resubscribe)
        t2 = threading.Thread(target=replace)
        t1.start()
        t2.start()
        t1.join(10)
        t2.join(10)
        assert not (t1.is_alive() or t2.is_alive()), "subscribe/replace deadlocked"
        assert not errors, f"race raised: {errors!r}"

        current = dm.get_connection("COM7")
        emits.clear()
        current.emit_line("X")
        assert lines_for("COM7") == ["X"], "delivery is not on the current connection"
        emits.clear()
        first.emit_line("STALE")
        assert lines_for("COM7") == []
