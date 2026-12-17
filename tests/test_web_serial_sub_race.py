"""Socket.IO can run two subscriptions to one port concurrently. If both register callbacks
before either updates the map, only one remains tracked and each line is delivered twice."""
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
    # Keep the gate and credentials in the test directory.
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


class _BarrierConn:
    """The barrier in on_line falls between reading and updating the subscription map. With the
    lock held, the second thread can't reach the barrier until the first times out."""

    is_connected = True

    def __init__(self, barrier: threading.Barrier) -> None:
        self._barrier = barrier
        self._lock = threading.Lock()  # Protect the fake's own list separately.
        self.callbacks: list = []

    def on_line(self, cb) -> None:
        try:
            self._barrier.wait()
        except threading.BrokenBarrierError:
            # The peer is still waiting for the subscription lock.
            pass
        with self._lock:
            self.callbacks.append(cb)

    def remove_line_callback(self, cb) -> None:
        with self._lock:
            try:
                self.callbacks.remove(cb)
            except ValueError:
                pass


def _capture_socket_handlers(monkeypatch) -> dict:
    """Keep the original handlers so both threads can call them without a socket context."""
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


def test_concurrent_subscribe_same_port_keeps_single_callback(monkeypatch):
    captured = _capture_socket_handlers(monkeypatch)
    # Direct calls have no socket context for the acknowledgement.
    monkeypatch.setattr(webapp, "emit", lambda *a, **k: None)
    # Outside a socket there is no room to join or leave either.
    monkeypatch.setattr(webapp, "join_room", lambda *a, **k: None)
    monkeypatch.setattr(webapp, "leave_room", lambda *a, **k: None)

    port = "COM3"
    # The timeout releases a lone waiter when the lock serializes the calls.
    barrier = threading.Barrier(2, timeout=1.0)
    conn = _BarrierConn(barrier)

    dm = DeviceManager()
    dm.add_device(Device(port=port, name="Marauder", firmware="marauder", connected=True))
    monkeypatch.setattr(dm, "get_connection", lambda p: conn if p == port else None)

    app, sio = webapp.create_app(dm, FlashEngine(), EventBus(), TargetPool())
    subscribe = captured["subscribe_serial"]

    errors: list = []

    def worker(ip: str) -> None:
        try:
            with app.test_request_context(environ_base={"REMOTE_ADDR": ip}):
                session["authenticated"] = True
                session["cred_gen"] = app.extensions["cc_web_credentials"].generation
                subscribe({"port": port})
        except Exception as exc:  # pragma: no cover - reported via errors
            errors.append(exc)

    t1 = threading.Thread(target=worker, args=("10.0.0.1",))
    t2 = threading.Thread(target=worker, args=("10.0.0.2",))
    t1.start()
    t2.start()
    t1.join(10)
    t2.join(10)

    assert not (t1.is_alive() or t2.is_alive()), "subscribe threads deadlocked"
    assert not errors, f"subscribe handler raised: {errors!r}"

    assert len(conn.callbacks) == 1, (
        f"serial callback leak: {len(conn.callbacks)} callbacks registered for {port} (expected 1)"
    )

    emits: list = []
    monkeypatch.setattr(sio, "emit", lambda *a, **k: emits.append(a))
    for cb in list(conn.callbacks):
        cb("chip line")
    assert len(emits) == 1, f"one serial line fanned out to {len(emits)} emits (leak amplifies output)"
