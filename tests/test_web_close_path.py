"""Closing the app waits for a flash, and never waits without limit.

Each test starts the real loopback server with an inert device, puts work in flight through its
real route, then closes the server the way the desktop shell does.
"""

from __future__ import annotations

import inspect
import logging
import math
import threading
import types
from pathlib import Path

import pytest
import werkzeug.serving

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.lifecycle import CallbackScope
from src.models.device import Device
from src.security import physical_key, web_auth
from src.ui.web import app as webapp
from src.ui.web import server_lifecycle
from src.ui.web.server_lifecycle import DesktopCleanupError, WorkTracker

PORT = "COM_CLOSE_TEST"
# How long a close may take and still count as prompt. The waits these tests expect are far shorter.
PROMPT = 5.0


@pytest.fixture(autouse=True)
def isolated_auth(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "close-test")
    monkeypatch.setenv("CC_WEB_PASS", "synthetic-test-credential")
    for name in ("CC_WEB_ALLOW_LAN", "CC_WEB_HOST_SHELL", "CC_WEB_CERT", "CC_WEB_KEY",
                 "CC_WEB_COOKIE_SECURE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(web_auth, "_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(web_auth, "_WEB_AUTH_FILE", tmp_path / "web_auth.json")
    monkeypatch.setattr(web_auth, "_SECRET_KEY_FILE", tmp_path / "web_secret.key")
    monkeypatch.setattr(physical_key, "record_successful_unlock", lambda: None)
    monkeypatch.setattr(werkzeug.serving.WSGIRequestHandler, "log_request", lambda *a, **k: None)


class InertConnection:
    port = PORT
    is_connected = True

    def on_line(self, callback):
        pass

    def remove_line_callback(self, callback):
        pass


@pytest.fixture
def desktop(monkeypatch):
    """Open the real desktop server with one inert device and an authenticated client."""
    servers = []

    def open_desktop():
        dm, engine, bus, conn = DeviceManager(), FlashEngine(), EventBus(), InertConnection()
        dm.add_device(Device(port=conn.port, firmware="marauder"))
        dm._connections[conn.port] = conn
        monkeypatch.setattr(dm, "close_connection", lambda _port: None)
        server = webapp.create_desktop_server(dm, engine, bus, TargetPool(bus),
                                              desktop_token="synthetic-bootstrap")
        servers.append(server)
        server.start()
        assert server.wait_ready()
        client = server._server.app.test_client()
        assert client.get("/desktop-auth?token=synthetic-bootstrap").status_code == 302
        with client.session_transaction() as session:
            csrf = session["csrf"]
        return types.SimpleNamespace(
            server=server, engine=engine,
            post=lambda path, body: client.post(path, json=body, headers={"X-CSRF-Token": csrf}))

    yield open_desktop
    for server in servers:
        server.close()


class Closing:
    """Run ``server.close()`` on its own thread: a close that hangs fails one test, not the run."""

    def __init__(self, server):
        self.error = None
        self._thread = threading.Thread(target=self._close, args=(server,), daemon=True)
        self._thread.start()

    def _close(self, server):
        try:
            server.close()
        except BaseException as error:  # noqa: BLE001 - the test inspects whatever close raised
            self.error = error

    def finished_within(self, seconds):
        self._thread.join(seconds)
        return not self._thread.is_alive()


def start_flash(open_desktop, monkeypatch):
    """Start a flash through the real route. The fake engine holds it until ``release`` is set."""
    flashing, release, finished = threading.Event(), threading.Event(), threading.Event()

    def flash(*_args, **_kwargs):
        flashing.set()
        release.wait()
        finished.set()
        return True

    monkeypatch.setattr(webapp, "_load_profiles", lambda: {"synthetic": Path("synthetic.json")})
    live = open_desktop()
    monkeypatch.setattr(live.engine, "load_profile", lambda _path: types.SimpleNamespace())
    monkeypatch.setattr(live.engine, "flash", flash)
    assert live.post("/api/flash", {"port": PORT, "profile_id": "synthetic"}).status_code == 200
    assert flashing.wait(5)
    return live, release, finished


def test_close_waits_for_a_flash_and_logs_its_port_once(desktop, monkeypatch, caplog):
    # A flash is not held to the short wait that work which can be stopped gets.
    monkeypatch.setattr(server_lifecycle, "STOP_WAIT_SECONDS", 0.2)
    live, release, finished = start_flash(desktop, monkeypatch)
    with caplog.at_level(logging.INFO, logger="src.ui.web.server_lifecycle"):
        closing = Closing(live.server)
        try:
            assert not closing.finished_within(0.5), "close did not wait for the flash"
            assert not finished.is_set()
            release.set()
            assert closing.finished_within(PROMPT)
            assert closing.error is None and finished.is_set()
        finally:
            release.set()
            closing.finished_within(10)
    waiting = [record.getMessage() for record in caplog.records
               if f"flash on {PORT}" in record.getMessage()]
    assert len(waiting) == 1, caplog.text


def test_close_gives_up_on_a_flash_that_never_finishes_and_names_it(desktop, monkeypatch):
    monkeypatch.setattr(server_lifecycle, "FLASH_WAIT_SECONDS", 0.3)
    live, release, finished = start_flash(desktop, monkeypatch)
    closing = Closing(live.server)
    try:
        assert closing.finished_within(PROMPT), "close has no ceiling on the flash wait"
        assert isinstance(closing.error, DesktopCleanupError)
        assert f"flash on {PORT}" in str(closing.error)
        assert not finished.is_set(), "the flash was interrupted"
    finally:
        release.set()
        closing.finished_within(10)
    # The unfinished cleanup kept its owner. Once the flash ends, the same close completes.
    live.server.close()
    assert finished.is_set() and live.server._closed


def test_no_wait_in_the_close_path_is_unbounded(desktop, monkeypatch):
    waits = []

    def record_timeouts(owner):
        real = owner.close

        def close(self, *args, **kwargs):
            call = inspect.signature(real).bind(self, *args, **kwargs)
            call.apply_defaults()
            waits.extend((owner.__name__, name, value) for name, value in call.arguments.items()
                         if "timeout" in name)
            return real(self, *args, **kwargs)

        monkeypatch.setattr(owner, "close", close)

    record_timeouts(CallbackScope)
    record_timeouts(WorkTracker)
    desktop().server.close()
    assert {owner for owner, _name, _value in waits} == {"CallbackScope", "WorkTracker"}
    unbounded = [wait for wait in waits
                 if not isinstance(wait[2], (int, float)) or not math.isfinite(wait[2])]
    assert not unbounded, unbounded
