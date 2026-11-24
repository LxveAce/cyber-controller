"""The firmware list as a route, and the flash route that asks it before anything starts.

Runs against the real shipped profiles. The tool check is stood in for at
``flash_badges.tool_installed``, the engine at ``flash_outcome``, and the ports at the device
manager, so no tool, port, drive or network is reached.
"""
from __future__ import annotations

import json
import socket
import subprocess
from dataclasses import fields
from pathlib import Path

import pytest

pytest.importorskip("flask")

from conftest import PROFILES_DIR

from src.core import flash_badges, qflipper_tool
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine, FlashOutcome
from src.models.device import Device
from src.ui.web import server_lifecycle
from src.ui.web.app import create_app

PORT = "COM-FAKE-LIST"


def _no_tools(_backend):
    return False


def _all_tools(_backend):
    return True


MACHINES = pytest.mark.parametrize("tools", [_no_tools, _all_tools], ids=["no tools", "every tool"])


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


@pytest.fixture(autouse=True)
def _no_qflipper(monkeypatch):
    """No qFlipper of any kind, whatever the machine has."""
    monkeypatch.setattr(qflipper_tool, "find_qflipper",
                        lambda directory=None: qflipper_tool.QFlipperTools(None, None, ""))


class _Records:
    """Stands in for the activity log, and keeps what was recorded."""

    def __init__(self):
        self.made = []

    def record(self, action, details):
        self.made.append((action, {key: value for key, value in details.items() if key != "ip"}))


class _Devices(DeviceManager):
    """One board registered on PORT. Notes every connection closed and every scan for ports."""

    def __init__(self):
        super().__init__()
        self.add_device(Device(port=PORT, name="fake board"))
        self.closed = []
        self.scans = 0

    def close_connection(self, port, owner=None):
        self.closed.append(port)

    def scan_ports(self):
        self.scans += 1
        return []


class _Engine(FlashEngine):
    """Notes every port asked about and every flash, and ends each flash at once."""

    def __init__(self):
        super().__init__()
        self.asked = []
        self.flashed = []

    def is_port_busy(self, port):
        self.asked.append(port)
        return False

    def flash_outcome(self, port, profile, progress_callback=None, **_kw):
        self.flashed.append((port, profile.name))
        return FlashOutcome(True, wrote=True, verified=True)


class _Rig:
    """The real app with every stand-in, signed in."""

    def __init__(self, monkeypatch, tools):
        monkeypatch.setattr(flash_badges, "tool_installed", tools)
        self.dispatched = []
        real_dispatch = server_lifecycle.WorkTracker.dispatch

        def dispatch(tracker, start, work, label="", **kw):
            self.dispatched.append(label)
            return real_dispatch(tracker, start, work, label, **kw)

        monkeypatch.setattr(server_lifecycle.WorkTracker, "dispatch", dispatch)
        self.devices, self.engine, self.records = _Devices(), _Engine(), _Records()
        self.app, sio = create_app(self.devices, self.engine, EventBus(), TargetPool(),
                                   audit=self.records)
        self.events = []
        sio.emit = lambda name, payload=None, **_kw: self.events.append((name, payload))
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"
            sess["user"] = "admin"

    def close(self):
        self.app.extensions["cc_begin_close"]()
        self.app.extensions["cc_finish_close"]()

    def nothing_left(self):
        """Nothing closed, held, recorded, dispatched or scanned for."""
        return (self.devices.closed, self.engine.asked, self.records.made, self.dispatched,
                self.engine.flashed, self.devices.scans) == ([], [], [], [], [], 0)


@pytest.fixture
def rig(monkeypatch):
    """A rig on a machine with every tool."""
    made = _Rig(monkeypatch, _all_tools)
    yield made
    made.close()


def _shipped_names():
    return sorted(flash_badges.profiles())


# -- GET /api/firmware-list ---------------------------------------------------------------------

def test_signed_out_the_list_is_answered_as_every_route_is(rig):
    signed_out = rig.app.test_client()

    listed = signed_out.get("/api/firmware-list")
    other = signed_out.get("/api/variants?profile=Bruce")

    assert listed.status_code == other.status_code == 401
    assert listed.get_data() == other.get_data()
    assert listed.headers["WWW-Authenticate"] == other.headers["WWW-Authenticate"]


def test_the_list_gives_every_shipped_profile_once_with_the_fields_of_a_row(rig):
    answer = rig.client.get("/api/firmware-list")

    assert answer.status_code == 200
    listed = answer.get_json()
    assert set(listed) == {"rows", "cats"}
    names = [row["name"] for row in listed["rows"]]
    assert sorted(names) == _shipped_names()
    assert len(names) == len(list(PROFILES_DIR.glob("*.json")))
    assert all(set(row) == {field.name for field in fields(flash_badges.Row)}
               for row in listed["rows"])


@MACHINES
def test_the_list_is_the_rows_of_the_core_in_their_order_with_the_groups_in_order(monkeypatch,
                                                                                 tools):
    made = _Rig(monkeypatch, tools)
    try:
        listed = made.client.get("/api/firmware-list").get_json()
    finally:
        made.close()
    listing = flash_badges.rows(tools)

    assert listed["rows"] == json.loads(json.dumps([row.as_dict() for row in listing]))
    assert listed["cats"] == flash_badges.categories(listing)
    assert listed["cats"] == [cat for cat in flash_badges.CATEGORIES if cat in listed["cats"]]


@pytest.mark.parametrize("tools, flashable, unavailable", [(_no_tools, 26, 26),
                                                           (_all_tools, 31, 21)],
                         ids=["no tools", "every tool"])
def test_the_list_counts_what_this_machine_can_flash(monkeypatch, tools, flashable, unavailable):
    made = _Rig(monkeypatch, tools)
    try:
        listed = made.client.get("/api/firmware-list").get_json()["rows"]
    finally:
        made.close()

    can = [row for row in listed if not row["reason"]]
    cannot = [row for row in listed if row["reason"]]
    assert (len(can), len(cannot)) == (flashable, unavailable)
    assert all(row["why"] == "" for row in can) and all(row["why"] for row in cannot)


def test_the_list_asks_the_tools_of_this_machine(monkeypatch):
    made = _Rig(monkeypatch, lambda backend: backend == "rtl8720")
    try:
        listed = made.client.get("/api/firmware-list").get_json()["rows"]
    finally:
        made.close()

    found = {row["backend"]: row["tool_found"] for row in listed if row["tool"]}
    assert found["rtl8720"] is True and found["qflipper"] is False


def test_reading_the_list_starts_nothing_and_records_nothing(rig, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("reading the list must not start a process or open a socket")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)

    assert rig.client.get("/api/firmware-list").status_code == 200
    assert rig.nothing_left()
    assert rig.events == []


def test_the_list_takes_no_request_token(rig):
    with rig.client.session_transaction() as sess:
        del sess["csrf"]

    assert rig.client.get("/api/firmware-list").status_code == 200


def test_the_list_gives_no_path_of_the_computer(rig):
    text = rig.client.get("/api/firmware-list").get_data(as_text=True)

    for place in (PROFILES_DIR, Path.home(), Path(flash_badges.__file__).parent):
        for spelled in (str(place), place.as_posix(), json.dumps(str(place))[1:-1]):
            assert spelled not in text
    assert ".json" not in text
