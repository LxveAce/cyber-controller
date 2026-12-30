"""Every way the workspace writes to a device goes through one gate on the server.

A port waiting at its Dead Man's Switch prompt takes no command (409). A dangerous command needs
a literal ``confirm: true`` unless the user turned confirmations off (403). What is sent goes out
with the terminator its firmware reads.
"""
from __future__ import annotations

import copy
import functools
import logging
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("flask")

from flask import session

from src.config import settings as app_settings
from src.core import device_manager as dm_module
from src.core import safety
from src.core.cross_comm import EventBus, TargetPool
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.macro_recorder import Macro, MacroRecorder, MacroRun, MacroStep, Playback
from src.core.node_link import NodeLink
from src.core.port_arbitration import PortArbiter
from src.models.device import Device
from src.models.target import Target, TargetType
from src.protocols import PROTOCOLS, get_protocol
from src.ui.web import app as webapp
from tests.marauder_lines import start_scanall
from tests.ports import identified
from tests.support.sim_devices import SimConnection
from tests.support.sim_gate import CONFIRM, Gate, Printed

PROMPT_LINE = "suicide-gate: enter `unlock <password>` (or just the password). `wipe` to erase."
HDR = {"X-CSRF-Token": "tok"}


class FakeSerial:
    """Stands in for SerialConnection and records what reaches the wire, terminator included."""

    #: Its DTR line, low as a port opens unless a person said the board is a Flipper.
    dtr = False

    @property
    def dtr_taken(self):
        """The line as the port took it: a stand-in takes every line it is asked for."""
        return self.dtr

    #: The line as the last write went, as the real connection reads it.
    dtr_at_write = False

    def __init__(self, port, line_ending="\n", reply=()):
        self.port = port
        self.line_ending = line_ending
        self.is_connected = False
        self.wire: list[str] = []
        self._cbs: list = []
        self._state_callbacks: list = []
        self._reply = list(reply)

    def on_line(self, cb):
        self._cbs.append(cb)

    def remove_line_callback(self, cb):
        if cb in self._cbs:
            self._cbs.remove(cb)

    def on_state_change(self, cb):
        self._state_callbacks.append(cb)

    def connect(self):
        self.is_connected = True
        for callback in tuple(self._state_callbacks):
            callback("connected")

    def disconnect(self):
        self.is_connected = False
        for callback in tuple(self._state_callbacks):
            callback("disconnected")

    def emit(self, line):
        for cb in list(self._cbs):
            cb(line)

    def set_dtr(self, value):
        self.dtr = value

    def write(self, text):
        self.dtr_at_write = self.dtr_taken
        self.wire.append(text + self.line_ending)
        for line in self._reply:
            self.emit(line)

    def write_bytes(self, payload):
        """Bytes as they are, one write as one item."""
        self.dtr_at_write = self.dtr_taken
        self.wire.append(payload)


class Audit:
    def __init__(self):
        self.records: list[tuple[str, dict]] = []

    def record(self, action, details):
        self.records.append((action, dict(details)))

    def actions(self):
        return [action for action, _details in self.records]


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


@pytest.fixture
def settings(monkeypatch):
    """Set what the two Safety switches and the one-time notice say."""
    state = copy.deepcopy(app_settings.DEFAULTS)
    monkeypatch.setattr(app_settings, "load_settings", lambda: copy.deepcopy(state))

    def set_(confirm=True, suppress=False, acknowledged=False, identify=False):
        state["safety"] = {"confirm_dangerous": confirm, "suppress_all_warnings": suppress,
                           "identify_on_connect": identify}
        state["_disclaimer_ack"] = acknowledged
    return set_


@pytest.fixture
def socket_handlers(monkeypatch):
    captured: dict = {}
    original = webapp.SocketIO.on

    def patched(self, message, namespace=None):
        register = original(self, message, namespace=namespace)

        def capture(handler):
            captured[message] = handler
            return register(handler)
        return capture

    monkeypatch.setattr(webapp.SocketIO, "on", patched)
    return captured


class Rig:
    def __init__(self, monkeypatch, apps):
        self._monkeypatch = monkeypatch
        self._apps = apps
        # Each simulated app owns its fake ports, even when another rig uses the same names.
        self.dm = DeviceManager(arbiter=PortArbiter())
        self.bus = EventBus()
        self.pool = TargetPool(self.bus)
        self.audit = Audit()
        self.conns: dict[str, FakeSerial] = {}
        self.app = None
        self.client = None

    def open(self, port="COM7", firmware="marauder", reply=()):
        self._monkeypatch.setattr(
            dm_module, "SerialConnection",
            lambda port_, baud=115200, line_ending="\n", dtr=False:
            FakeSerial(port_, line_ending, reply))
        self.dm.add_device(Device(port=port, firmware=firmware))
        conn = self.dm.open_connection(port, owner="web")
        self.conns[port] = conn
        return conn

    def start(self, **kwargs):
        # The engine asks the manager's port owner, as the app's two share the desktop's.
        self.app, self.sio = webapp.create_app(
            self.dm, FlashEngine(arbiter=self.dm.port_arbiter), self.bus, self.pool,
            audit=self.audit, **kwargs)
        self._apps.append(self.app)
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"
        return self.client

    def post(self, path, body):
        return self.client.post(path, json=body, headers=HDR)

    def unlock(self, port, password):
        """An unlock by a person who was just shown the gate."""
        return self.post("/api/device/gate-unlock", {
            "port": port, "password": password, "reviewed": self.dm.gate_standing(port)})

    def socket(self, handler, payload, monkeypatch):
        emitted: list[tuple[str, dict]] = []
        monkeypatch.setattr(
            webapp, "emit", lambda event, data=None, **_k: emitted.append((event, data or {})))
        with self.app.test_request_context(environ_base={"REMOTE_ADDR": "127.0.0.1"}):
            session["authenticated"] = True
            session["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
            handler(payload)
        return emitted


@pytest.fixture
def rig(monkeypatch, settings):
    settings()
    apps: list = []
    yield Rig(monkeypatch, apps)
    for app in apps:
        app.extensions["cc_begin_close"]()
    for app in apps:
        app.extensions["cc_finish_close"]()


def test_command_to_a_gated_port_is_refused_with_409(rig):
    conn = rig.open()
    rig.start()
    conn.emit(PROMPT_LINE)

    response = rig.post("/api/command", {"port": "COM7", "command": "unlock hunter2"})
    assert response.status_code == 409
    body = response.get_json()
    assert body["gated"] is True and "Dead Man's Switch" in body["error"]
    assert body["gate"]["prompt"] == PROMPT_LINE
    assert conn.wire == []
    assert not any("hunter2" in str(details) for _action, details in rig.audit.records)


def test_command_to_a_node_is_refused_while_its_gateway_is_gated(rig):
    # A node link's frames are written onto its gateway's serial port.
    gateway = rig.open()
    link = NodeLink(gateway, bytes(32), 5)
    rig.dm.attach_connection(Device(port=link.port, firmware="node"), link)
    rig.start()
    gateway.emit(PROMPT_LINE)

    response = rig.post("/api/command", {"port": link.port, "command": "scanap"})
    assert response.status_code == 409
    body = response.get_json()
    assert body["gated"] is True and body["gate"]["prompt"] == PROMPT_LINE
    assert gateway.wire == []


def test_socket_command_to_a_gated_port_is_refused(rig, socket_handlers, monkeypatch):
    conn = rig.open()
    rig.start()
    conn.emit(PROMPT_LINE)

    emitted = rig.socket(socket_handlers["send_command"],
                         {"port": "COM7", "command": "help", "confirm": True}, monkeypatch)
    assert conn.wire == []
    assert any("Dead Man's Switch" in data.get("line", "") for _event, data in emitted)


def test_dangerous_command_without_confirm_is_refused_with_its_danger_class(rig):
    conn = rig.open()
    rig.start()

    response = rig.post("/api/command", {"port": "COM7", "command": "attack -t deauth"})
    assert response.status_code == 403
    body = response.get_json()
    assert body["needs_confirm"] is True
    assert body["danger"] == "lab-only"
    assert "attack -t deauth" in body["label"]
    assert conn.wire == []


def test_only_a_literal_true_confirms(rig):
    conn = rig.open()
    rig.start()
    for value in ("true", 1, "yes"):
        response = rig.post(
            "/api/command", {"port": "COM7", "command": "attack -t deauth", "confirm": value})
        assert response.status_code == 403
    assert conn.wire == []


def test_confirmed_dangerous_command_is_written_once(rig):
    conn = rig.open()
    rig.start()

    response = rig.post(
        "/api/command", {"port": "COM7", "command": "attack -t deauth", "confirm": True})
    assert response.status_code == 200
    assert conn.wire == ["attack -t deauth\n"]
    assert "serial_command" in rig.audit.actions()


def test_a_filled_in_template_is_gated_like_its_catalog_entry(rig):
    conn = rig.open()
    rig.start()
    assert rig.post("/api/command", {"port": "COM7", "command": "spoofat -t 0"}).status_code == 403
    assert conn.wire == []


def test_a_listener_typed_with_the_flag_that_makes_it_transmit_is_gated(rig):
    conn = rig.open()
    rig.start()

    refused = rig.post("/api/command", {"port": "COM7", "command": "sniffpmkid -c 6 -d"})
    assert refused.status_code == 403
    assert refused.get_json()["needs_confirm"] is True
    assert refused.get_json()["danger"] == "lab-only"
    assert conn.wire == []

    sent = rig.post(
        "/api/command", {"port": "COM7", "command": "sniffpmkid -c 6 -d", "confirm": True})
    assert sent.status_code == 200
    assert conn.wire == ["sniffpmkid -c 6 -d\n"]


def test_danger_follows_the_firmware_of_the_port(rig):
    marauder = rig.open("COM7", "marauder")
    stress = rig.open("COM8", "bluestress")
    rig.start()

    assert rig.post("/api/command", {"port": "COM7", "command": "START"}).status_code == 200
    refused = rig.post("/api/command", {"port": "COM8", "command": "START"})
    assert refused.status_code == 403 and refused.get_json()["danger"] == "illegal-tx"
    assert marauder.wire == ["START\n"] and stress.wire == []


def test_a_known_device_name_asks_before_a_catalog_only_transmit(rig):
    conn = rig.open("COM7", "")
    rig.dm.get_device("COM7").name = "bluestress"
    rig.start()

    asked = rig.post("/api/command", {"port": "COM7", "command": "START"})
    assert (asked.status_code, asked.get_json()["danger"]) == (403, "illegal-tx")
    assert conn.wire == []


def test_name_fallback_never_lowers_the_base_reading_of_any_catalog_line(rig, monkeypatch):
    monkeypatch.setattr(webapp.RateLimiter, "allow", lambda self, *_a, **_k: True)
    conn = rig.open("COM7", "")
    device = rig.dm.get_device("COM7")
    rig.start()

    for firmware in PROTOCOLS:
        device.name = firmware
        for info in get_protocol(firmware).cached_commands():
            old = safety.command_danger(info.name, "")
            aligned = safety.command_danger(info.name, firmware)
            answer = rig.post("/api/command", {"port": "COM7", "command": info.name})
            if old or aligned:
                assert answer.status_code == 403, (firmware, info.name, old, aligned)
                assert answer.get_json()["danger"] == safety.worst_of(old, aligned)
            elif info.changes:
                assert answer.status_code == 403, (firmware, info.name)
                assert answer.get_json()["change"] == info.changes
            else:
                assert answer.status_code == 200, (firmware, info.name)
    assert len(conn.wire) == sum(
        not safety.command_danger(info.name, "")
        and not safety.command_danger(info.name, firmware) and not info.changes
        for firmware in PROTOCOLS for info in get_protocol(firmware).cached_commands())


def test_a_partial_target_action_audit_uses_the_web_danger_reading():
    from src.core.action_resolver import ActionRun
    from src.ui.web.target_actions_api import transmits

    run = ActionRun("COM7", "Stop", ("evilportal stop", "scan"), 1, "partly", "", "")
    assert transmits(run, lambda _line: "lab-only") is True


def test_a_name_fallback_keeps_a_previously_asked_broadcast(rig):
    conn = rig.open("COM7", "")
    rig.dm.get_device("COM7").name = "lxveos"
    rig.start()
    asked = rig.post("/api/broadcast", {"command": "evilportal stop", "ports": ["COM7"]})
    assert (asked.status_code, asked.get_json()["danger"]) == (403, "lab-only")
    assert conn.wire == []


def test_a_name_fallback_keeps_a_previously_asked_macro(rig, tmp_path, monkeypatch):
    conn = rig.open("COM7", "")
    rig.dm.get_device("COM7").name = "lxveos"
    _macros(rig, tmp_path, monkeypatch, _steps("evilportal stop"))
    asked = rig.post("/api/macros/run", {"name": "Recorded", "port": "COM7"})
    assert (asked.status_code, asked.get_json()["danger"]) == (403, "lab-only")
    assert conn.wire == []


def test_a_name_fallback_keeps_a_previously_asked_rule(rig, monkeypatch):
    hub, conn, _emitted = _rules(rig, monkeypatch, firmware="")
    rig.dm.get_device("COM7").name = "lxveos"
    asked = _add_rule(rig, "evilportal stop")
    assert (asked.status_code, asked.get_json()["danger"]) == (403, "lab-only")
    assert conn.wire == []
    hub.close()


def test_with_confirmations_turned_off_no_confirm_is_needed(rig, settings):
    conn = rig.open()
    rig.start()
    settings(confirm=False)

    response = rig.post("/api/command", {"port": "COM7", "command": "attack -t deauth"})
    assert response.status_code == 200
    assert conn.wire == ["attack -t deauth\n"]


def test_suppressing_warnings_counts_only_after_the_notice_was_acknowledged(rig, settings):
    conn = rig.open()
    rig.start()

    settings(suppress=True, acknowledged=False)
    assert rig.post(
        "/api/command", {"port": "COM7", "command": "attack -t deauth"}).status_code == 403
    settings(suppress=True, acknowledged=True)
    assert rig.post(
        "/api/command", {"port": "COM7", "command": "attack -t deauth"}).status_code == 200
    assert conn.wire == ["attack -t deauth\n"]


@pytest.mark.parametrize("sd", [True, False])
def test_read_marauder_version_accepts_only_this_requests_reply(rig, monkeypatch, sd):
    from pathlib import Path

    fixture = Path(__file__).parent / "fixtures/marauder/v1_21_1_protocolinfo_647_657.txt"
    replies = fixture.read_text(encoding="utf-8").splitlines()
    token = "0123456789abcdef0123456789abcdef"
    command = "protocolinfo --machine " + token
    good = replies[0 if sd else 1]
    foreign = good.replace(token, "f" * 32).replace("v1.21.1", "v9.9.9")
    conn = rig.open(reply=[foreign, "> #" + command, good, foreign])
    rig.start()
    callbacks = list(conn._cbs)
    monkeypatch.setattr(webapp.secrets, "token_hex", lambda length: token)

    response = rig.post("/api/command", {"port": "COM7", "command": "protocolinfo",
                                         "read_version": True})
    assert response.status_code == 200
    assert conn.wire == [command + "\n"]
    assert response.get_json()["running"] == "v1.21.1"
    assert conn._cbs == callbacks


def test_version_read_does_not_send_to_another_firmware(rig):
    conn = rig.open(firmware="ghostesp")
    rig.start()
    response = rig.post("/api/command", {"port": "COM7", "command": "protocolinfo",
                                         "read_version": True})
    assert response.status_code == 400
    assert not conn.wire


@pytest.mark.parametrize("closed", [False, True], ids=["connected", "connection closed"])
def test_a_version_read_of_another_firmware_is_refused_as_such(rig, closed):
    """The Firmware card offers an update only where the app knows the board runs Marauder, so
    the refusal names the reason before a connection or busy answer could hide it."""
    conn = rig.open(firmware="ghostesp")
    rig.start()
    if closed:
        rig.dm.close_connection("COM7")

    response = rig.post("/api/command", {"port": "COM7", "command": "protocolinfo",
                                         "read_version": True})

    assert response.status_code == 400
    assert response.get_json() == {"error": "not_marauder", "firmware": "ghostesp", "message": (
        "The app knows the board on COM7 as ghostesp, not Marauder, so its version was not read. "
        "An update writes only to a board that runs Marauder.")}
    assert not conn.wire


STALE_READ = {"error": "stale_read", "message": (
    "The connection or the board on COM7 changed after its version was read, so that reading is "
    "not the board's now. Nothing was written. Read the version again.")}

# The read line has gone to the board by the time this refusal is given, so it does not say
# that nothing was written.
STALE_VERSION_READ = {"error": "stale_read", "message": (
    "The connection or the board on COM7 changed while its version was read, so no version is "
    "given. Read the version again.")}


def _while_the_version_is_awaited(monkeypatch, change):
    from src.protocols.marauder import VersionReply

    def wait(_self, _timeout):
        change()
        return None
    monkeypatch.setattr(VersionReply, "wait", wait)


def _read_version(rig):
    return rig.post("/api/command", {"port": "COM7", "command": "protocolinfo",
                                     "read_version": True})


def _replace_with_ghostesp(rig):
    rig.dm.close_connection("COM7")
    rig.dm.get_device("COM7").firmware = "ghostesp"
    rig.conns["COM7"] = rig.dm.open_connection("COM7", owner="web")


def _relink_as_marauder(rig):
    """A new connection on COM7 to a board the app still knows as Marauder: only the
    connection changed."""
    rig.dm.close_connection("COM7")
    rig.conns["COM7"] = rig.dm.open_connection("COM7", owner="web")
    assert rig.dm.get_device("COM7").firmware == "marauder"


@pytest.mark.parametrize("change", ["another board", "another product", "another connection"])
def test_a_version_read_across_a_board_change_is_refused_as_stale(rig, monkeypatch, change):
    """A read whose connection or board changed while the app waited for the reply gives no
    version and no reading an update could be offered from."""
    conn = rig.open()
    rig.start()

    def changed():
        if change == "another board":
            _replace_with_ghostesp(rig)
        elif change == "another connection":
            _relink_as_marauder(rig)
        else:
            rig.dm.get_device("COM7").firmware = "ghostesp"
    _while_the_version_is_awaited(monkeypatch, changed)

    response = _read_version(rig)

    assert response.status_code == 409
    assert response.get_json() == STALE_VERSION_READ
    assert len(conn.wire) == 1 and conn.wire[0].startswith("protocolinfo --machine ")
    assert "serial_command" in rig.audit.actions()


def test_an_update_goes_only_to_the_connection_and_board_its_version_was_read_on(rig, monkeypatch):
    from src.protocols.marauder import VersionReply

    rig.open()
    rig.start()
    # The board answers this read with its version: only that names a reading.
    monkeypatch.setattr(VersionReply, "wait", lambda _self, _timeout: "v1.20.0")
    reading = _read_version(rig).get_json()["reading"]
    update = {"port": "COM7", "profile_id": "No Such Profile", "mode": "app"}

    # The reading holds, so the route goes on to its own checks: here, the unknown profile.
    assert rig.post("/api/flash", {**update, "reading": reading}).status_code == 404
    assert rig.post("/api/flash", {**update, "reading": "0" * 32}).get_json() == STALE_READ
    rig.dm.get_device("COM7").firmware = "ghostesp"
    assert rig.post("/api/flash", {**update, "reading": reading}).get_json() == STALE_READ
    rig.dm.get_device("COM7").firmware = "marauder"
    _replace_with_ghostesp(rig)
    rig.dm.get_device("COM7").firmware = "marauder"
    refused = rig.post("/api/flash", {**update, "reading": reading})
    assert (refused.status_code, refused.get_json()) == (409, STALE_READ)
    assert "flash" not in rig.audit.actions()


def test_marauder_network_traffic_asks_for_consent_before_any_write(rig):
    conn = rig.open()
    rig.start()
    for command in ("join -s", "pingscan", "arpscan", "portscan -s ssh", "portscan -a -t 0"):
        response = rig.post("/api/command", {"port": conn.port, "command": command})
        assert response.status_code == 403
        body = response.get_json()
        assert body["needs_confirm"] and body["danger"] == "lab-only"
        assert "network traffic" in body["label"]
        assert not conn.wire


def test_a_safe_command_is_sent_without_asking(rig):
    conn = rig.open()
    rig.start()
    response = rig.post("/api/command", {"port": "COM7", "command": "scanall"})
    assert response.status_code == 200 and response.get_json()["status"] == "sent"
    assert conn.wire == ["scanall\n"]


def test_socket_dangerous_command_asks_then_sends_when_confirmed(rig, socket_handlers, monkeypatch):
    conn = rig.open()
    rig.start()
    handler = socket_handlers["send_command"]

    asked = rig.socket(handler, {"port": "COM7", "command": "attack -t deauth"}, monkeypatch)
    assert conn.wire == []
    event, data = next(item for item in asked if item[0] == "confirm_required")
    assert data["port"] == "COM7" and data["command"] == "attack -t deauth"
    assert data["danger"] == "lab-only" and "attack -t deauth" in data["label"]

    rig.socket(handler, {"port": "COM7", "command": "attack -t deauth", "confirm": True},
               monkeypatch)
    assert conn.wire == ["attack -t deauth\n"]


def test_a_cr_firmware_gets_cr_on_the_wire(rig):
    # The workspace opens the port first and learns the firmware from the probe afterwards.
    conn = rig.open(firmware="")
    rig.start()
    rig.dm.set_firmware("COM7", "flipper")
    assert rig.post("/api/command", {"port": "COM7", "command": "device_info"}).status_code == 200
    assert conn.wire == ["device_info\r"]


def test_a_firmware_identified_after_connect_gets_its_terminator(rig, socket_handlers, monkeypatch):
    conn = rig.open(firmware="")
    rig.start()
    rig.dm.set_firmware("COM7", "esp_at")
    rig.socket(socket_handlers["send_command"], {"port": "COM7", "command": "AT+GMR"},
               monkeypatch)
    assert conn.wire == ["AT+GMR\r\n"]


def test_a_device_without_a_text_channel_is_refused(rig):
    conn = rig.open(firmware="meshtastic")
    rig.start()
    response = rig.post("/api/command", {"port": "COM7", "command": "nodes"})
    assert response.status_code == 400
    assert "no text command channel" in response.get_json()["error"]
    assert conn.wire == []


def test_a_web_send_resets_the_scan_state_the_hub_keeps(rig):
    hub = CrossCommHub(rig.dm, rig.bus, rig.pool)
    conn = rig.open()
    rig.start()
    parser = start_scanall(hub.ingestor.parser_for("COM7"))
    conn.emit("-50 Ch: 6 aa:bb:cc:11:22:33 ESSID: HomeNet 31 04")
    assert parser._ap_indices == {"aa:bb:cc:11:22:33": 0}

    assert rig.post("/api/command", {"port": "COM7", "command": "clearlist -a"}).status_code == 200
    assert parser._ap_indices == {}
    hub.close()


WRONG_LINE = "suicide-gate: wrong. attempts left: 1"


def _quick(rig, monkeypatch, **patched):
    """Shorten the waits the device manager makes on real hardware."""
    for name, kwargs in patched.items():
        monkeypatch.setattr(rig.dm, name, functools.partial(getattr(rig.dm, name), **kwargs))


def test_connect_to_a_gated_board_writes_nothing_and_reports_the_prompt(rig, monkeypatch):
    built = []

    class PromptingSerial(FakeSerial):
        def __init__(self, port, baud=115200, line_ending="\n", dtr=False):
            super().__init__(port, line_ending)
            built.append(self)

        def connect(self):
            super().connect()
            self.emit(PROMPT_LINE)

    monkeypatch.setattr(dm_module, "SerialConnection", PromptingSerial)
    rig.dm.add_device(Device(port="COM7"))
    rig.start()

    response = rig.post("/api/connect", {"port": "COM7"})
    assert response.status_code == 200
    body = response.get_json()
    assert body["status"] == "connected" and body["firmware"] == ""
    assert body["gate"]["prompt"] == PROMPT_LINE
    assert built[0].wire == []


MARAUDER_REPLY = ["ESP32 Marauder v1.9.1", "  scanall", "  sniffpmkid"]


def _plug(rig, monkeypatch, reply=()):
    """A board that is plugged in and not yet connected. Returns the connections it gets."""
    built: list[FakeSerial] = []

    def build(port, baud=115200, line_ending="\n", dtr=False):
        built.append(FakeSerial(port, line_ending, reply))
        return built[-1]

    monkeypatch.setattr(dm_module, "SerialConnection", build)
    rig.dm.add_device(Device(port="COM7"))
    rig.start()
    _quick(rig, monkeypatch, listen={"settle": 0.05},
           identify={"settle": 0.05, "timeout": 0.05})
    return built


def test_connect_to_a_silent_board_writes_nothing_and_says_not_identified(rig, monkeypatch):
    built = _plug(rig, monkeypatch)

    body = rig.post("/api/connect", {"port": "COM7"}).get_json()
    assert body["status"] == "connected" and body["gate"] is None
    assert body["identified"] is False and body["state"] == "unknown" and body["firmware"] == ""
    assert built[0].wire == []


def test_connect_does_not_probe_a_board_that_would_answer(rig, monkeypatch):
    # The default. The probe types into the board, and a silent board may be waiting at a Dead
    # Man's Switch prompt it printed before the port opened.
    built = _plug(rig, monkeypatch, reply=MARAUDER_REPLY)

    body = rig.post("/api/connect", {"port": "COM7"}).get_json()
    assert body["identified"] is False and body["firmware"] == ""
    assert built[0].wire == []


def test_connect_identifies_the_board_when_the_person_turned_that_on(rig, monkeypatch, settings):
    settings(identify=True)
    built = _plug(rig, monkeypatch, reply=MARAUDER_REPLY)

    body = rig.post("/api/connect", {"port": "COM7"}).get_json()
    assert body["identified"] is True and body["state"] == "identified"
    assert body["firmware"] == "marauder" and body["gate"] is None
    assert built[0].wire == ["help\n", "status\n"]


def test_connect_says_what_its_own_probe_sent(rig, monkeypatch, settings):
    built = _plug(rig, monkeypatch)
    body = rig.post("/api/connect", {"port": "COM7"}).get_json()
    assert body["probe"] is None and built[0].wire == []


def test_connect_reports_a_probe_that_proved_nothing(rig, monkeypatch, settings):
    settings(identify=True)
    built = _plug(rig, monkeypatch)                      # a silent board

    body = rig.post("/api/connect", {"port": "COM7"}).get_json()
    assert built[0].wire == ["help\n"]
    assert body["identified"] is False and body["state"] == "unknown"
    assert body["probe"] == {"sent": 1, "alive": False, "identified": False, "gated": False,
                             "stale": False, "firmware": "", "note": "",
                             "not_sure": "", "overtaken": False}


def test_connect_reports_a_probe_whose_answer_was_dropped(rig, monkeypatch, settings):
    # The probe wrote its line, and then its result no longer applied: a firmware was picked
    # for the port in the meantime. The reply must not read as if nothing had been written.
    settings(identify=True)
    built = _plug(rig, monkeypatch, reply=MARAUDER_REPLY)
    write = FakeSerial.write

    def write_then_choose(self, text):
        rig.dm.set_firmware("COM7", "flipper", forced=True)
        return write(self, text)

    monkeypatch.setattr(FakeSerial, "write", write_then_choose)
    body = rig.post("/api/connect", {"port": "COM7"}).get_json()
    assert built[0].wire[0] in ("help\n", "help\r")
    assert body["identified"] is False
    assert body["probe"]["stale"] is True and body["probe"]["sent"] >= 1


def test_connect_does_not_guess_what_a_probe_that_failed_had_sent(rig, monkeypatch, settings):
    settings(identify=True)
    _plug(rig, monkeypatch)

    def broken(*args, **kwargs):
        raise RuntimeError("the probe failed part way")

    monkeypatch.setattr(rig.dm, "identify", broken)
    body = rig.post("/api/connect", {"port": "COM7"}).get_json()
    assert body["status"] == "connected" and body["identified"] is False
    assert body["probe"] == {"sent": None, "alive": False, "identified": False, "gated": False,
                             "stale": False}


def test_identify_whose_answer_was_dropped_says_a_command_went_out(rig, monkeypatch):
    conn = _connected(rig, monkeypatch, reply=MARAUDER_REPLY)
    write = FakeSerial.write

    def write_then_choose(self, text):
        rig.dm.set_firmware("COM7", "flipper", forced=True)
        return write(self, text)

    monkeypatch.setattr(FakeSerial, "write", write_then_choose)
    response = rig.post("/api/device/identify", {"port": "COM7"})
    assert response.status_code == 409
    error = response.get_json()["error"]
    assert "answer was dropped" in error and "had already been sent" in error
    assert "Nothing" not in error
    assert conn.wire and _devices(rig)["COM7"]["port_state"] == "unknown"


def test_connect_reports_a_gate_its_own_probe_ran_into(rig, monkeypatch, settings):
    settings(identify=True)
    built = _plug(rig, monkeypatch, reply=[WRONG_LINE])   # silent until typed at

    body = rig.post("/api/connect", {"port": "COM7"}).get_json()
    assert built[0].wire == ["help\n"]
    assert body["state"] == "gated" and body["gate"]["attempts_left"] == 1
    assert body["probe"] == {"sent": 1, "alive": False, "identified": False, "gated": True,
                             "stale": False, "firmware": "", "note": "",
                             "not_sure": "", "overtaken": False}


def test_connect_with_identify_on_still_writes_nothing_to_a_board_at_its_prompt(
        rig, monkeypatch, settings):
    settings(identify=True)
    built = []

    class PromptingSerial(FakeSerial):
        def __init__(self, port, baud=115200, line_ending="\n", dtr=False):
            super().__init__(port, line_ending, MARAUDER_REPLY)
            built.append(self)

        def connect(self):
            super().connect()
            self.emit(PROMPT_LINE)

    monkeypatch.setattr(dm_module, "SerialConnection", PromptingSerial)
    rig.dm.add_device(Device(port="COM7"))
    rig.start()

    body = rig.post("/api/connect", {"port": "COM7"}).get_json()
    assert body["state"] == "gated" and body["identified"] is False
    assert body["gate"]["prompt"] == PROMPT_LINE
    assert built[0].wire == [] and body["probe"] is None


def _connected(rig, monkeypatch, reply=()):
    built = _plug(rig, monkeypatch, reply=reply)
    assert rig.post("/api/connect", {"port": "COM7"}).status_code == 200
    return built[0]


def _devices(rig):
    return {row["port"]: row for row in rig.client.get("/api/devices").get_json()}


def test_identify_asks_the_board_and_marks_the_port_identified(rig, monkeypatch):
    conn = _connected(rig, monkeypatch, reply=MARAUDER_REPLY)
    assert _devices(rig)["COM7"]["port_state"] == "unknown"

    response = rig.post("/api/device/identify", {"port": "COM7"})
    assert response.status_code == 200
    body = response.get_json()
    assert body["identified"] is True and body["alive"] is True and body["state"] == "identified"
    assert body["firmware"] == "marauder" and "Marauder" in body["banner"]
    assert conn.wire == ["help\n", "status\n"]
    row = _devices(rig)["COM7"]
    assert row["port_state"] == "identified" and row["firmware"] == "marauder"
    record = dict(rig.audit.records)["device_identify"]
    assert (record["port"], record["identified"], record["gated"]) == ("COM7", True, False)


def test_identify_reports_an_answer_that_proves_nothing(rig, monkeypatch):
    conn = _connected(rig, monkeypatch, reply=["help"])  # the board echoes

    body = rig.post("/api/device/identify", {"port": "COM7"}).get_json()
    assert body["identified"] is False and body["alive"] is True and body["state"] == "unknown"
    assert body["firmware"] == "" and body["banner"] == ""
    assert conn.wire == ["help\n", "status\n"]
    assert _devices(rig)["COM7"]["port_state"] == "unknown"


def test_identify_on_a_silent_board_sends_one_line(rig, monkeypatch):
    conn = _connected(rig, monkeypatch)

    body = rig.post("/api/device/identify", {"port": "COM7"}).get_json()
    assert body["identified"] is False and body["alive"] is False
    assert conn.wire == ["help\n"]


def test_identify_route_returns_the_line_note_as_plain_data(rig, monkeypatch):
    conn = rig.open(firmware="")
    rig.start()
    note = "The port reports its last accepted DTR setting as high. <img src=x>"
    monkeypatch.setattr(rig.dm, "identify", lambda *_a, **_k: SimpleNamespace(
        stale=False, gated=False, identified=False, alive=False, firmware="", banner="",
        note=note, proof_ended=False))

    body = rig.post("/api/device/identify", {"port": "COM7"}).get_json()

    assert body["note"] == note and body["state"] == "unknown"
    assert conn.wire == []


def test_identify_that_meets_a_gate_stops_and_says_what_it_may_have_cost(rig, monkeypatch):
    conn = _connected(rig, monkeypatch, reply=[WRONG_LINE])

    response = rig.post("/api/device/identify", {"port": "COM7"})
    assert response.status_code == 409
    body = response.get_json()
    assert body["gated"] is True and body["gate"]["attempts_left"] == 1
    assert "may have counted as a failed attempt" in body["error"]
    assert "Nothing was sent" not in body["error"]
    assert conn.wire == ["help\n"]          # status never followed
    assert _devices(rig)["COM7"]["port_state"] == "gated"


def test_identify_is_refused_at_a_port_already_at_its_prompt(rig, monkeypatch):
    conn = _connected(rig, monkeypatch, reply=MARAUDER_REPLY)
    conn.emit(PROMPT_LINE)

    response = rig.post("/api/device/identify", {"port": "COM7"})
    assert response.status_code == 409
    refused = rig.post("/api/command", {"port": "COM7", "command": "help"}).get_json()
    # The same body every send gets. A command's also says that none of its line went.
    assert refused.pop("disposition") == "definitely_not_written"
    assert response.get_json() == refused
    assert conn.wire == []


def test_identify_needs_a_known_connected_idle_port(rig, monkeypatch):
    conn = _connected(rig, monkeypatch, reply=MARAUDER_REPLY)

    assert rig.post("/api/device/identify", {}).status_code == 400
    assert rig.post("/api/device/identify", {"port": "COM99"}).status_code == 400
    assert rig.client.post("/api/device/identify", json={"port": "COM7"}).status_code == 403
    monkeypatch.setattr(FlashEngine, "is_port_busy", lambda self, port: True)
    assert rig.post("/api/device/identify", {"port": "COM7"}).status_code == 409
    monkeypatch.setattr(FlashEngine, "is_port_busy", lambda self, port: False)
    rig.post("/api/disconnect", {"port": "COM7"})
    assert rig.post("/api/device/identify", {"port": "COM7"}).status_code == 400
    assert conn.wire == []


def test_a_typed_command_still_goes_to_a_board_that_is_not_identified(rig, monkeypatch):
    conn = _connected(rig, monkeypatch)

    assert rig.post("/api/command", {"port": "COM7", "command": "help"}).status_code == 200
    assert conn.wire == ["help\n"]
    assert _devices(rig)["COM7"]["port_state"] == "unknown"   # its answer would prove nothing


def test_unlock_writes_exactly_one_line_and_keeps_the_password_out_of_every_record(
        rig, caplog, monkeypatch):
    conn = rig.open(firmware="", reply=["ESP32 Marauder v1.9.1"])
    rig.start()
    conn.emit(PROMPT_LINE)
    _quick(rig, monkeypatch, unlock_gate={"settle": 0.05})

    with caplog.at_level(logging.DEBUG):
        response = rig.unlock("COM7", "hunter2")
    assert response.status_code == 200
    body = response.get_json()
    assert body["unlocked"] is True and body["status"] == "unlocked" and body["gate"] is None
    assert conn.wire == ["unlock hunter2\n"]

    attempts = [details for action, details in rig.audit.records if action == "gate_unlock"]
    assert len(attempts) == 1
    assert attempts[0]["port"] == "COM7" and attempts[0]["unlocked"] is True
    assert "hunter2" not in str(rig.audit.records)
    assert "hunter2" not in caplog.text
    assert "hunter2" not in response.get_data(as_text=True)

    assert rig.post("/api/command", {"port": "COM7", "command": "scanall"}).status_code == 200


def test_a_refused_unlock_reports_the_attempts_left_and_keeps_the_gate(rig):
    conn = rig.open(firmware="", reply=[WRONG_LINE, PROMPT_LINE])
    rig.start()
    conn.emit(PROMPT_LINE)

    body = rig.unlock("COM7", "nope").get_json()
    assert body["unlocked"] is False and body["status"] == "refused"
    assert body["gate"]["attempts_left"] == 1 and body["gate"]["notice"] == WRONG_LINE
    assert conn.wire == ["unlock nope\n"]
    attempts = [details for action, details in rig.audit.records if action == "gate_unlock"]
    assert attempts[0]["unlocked"] is False and "nope" not in str(rig.audit.records)
    assert rig.post("/api/command", {"port": "COM7", "command": "scanall"}).status_code == 409


def test_a_board_that_restarts_after_a_wrong_password_is_not_reported_unlocked(
        rig, monkeypatch):
    conn = rig.open(firmware="", reply=["rst:0x1 (POWERON_RESET),boot:0x13", PROMPT_LINE])
    rig.start()
    conn.emit(PROMPT_LINE)

    body = rig.unlock("COM7", "nope").get_json()
    assert body["unlocked"] is False and body["status"] == "refused"
    assert body["gate"]["prompt"] == PROMPT_LINE
    attempts = [details for action, details in rig.audit.records if action == "gate_unlock"]
    assert attempts[0]["unlocked"] is False


def test_an_unlock_the_board_does_not_answer_keeps_the_gate(rig, monkeypatch):
    conn = rig.open(firmware="")
    rig.start()
    conn.emit(PROMPT_LINE)
    _quick(rig, monkeypatch, unlock_gate={"timeout": 0.05})

    body = rig.unlock("COM7", "hunter2").get_json()
    assert body["unlocked"] is False and body["status"] == "no-answer"
    assert body["gate"]["prompt"] == PROMPT_LINE
    assert conn.wire == ["unlock hunter2\n"]


def test_unlock_is_refused_when_the_port_is_not_at_a_prompt(rig):
    conn = rig.open()
    rig.start()
    response = rig.unlock("COM7", "hunter2")
    assert response.status_code == 409
    assert conn.wire == []
    assert "hunter2" not in response.get_data(as_text=True)


@pytest.mark.parametrize("body", [
    {"port": "COM7"}, {"port": "COM7", "password": ""}, {"port": "COM7", "password": 1234},
    {"password": "hunter2"},
])
def test_unlock_needs_a_port_and_a_password(rig, body):
    conn = rig.open(firmware="")
    rig.start()
    conn.emit(PROMPT_LINE)
    assert rig.post("/api/device/gate-unlock", body).status_code == 400
    assert conn.wire == []


def test_a_password_the_board_cannot_be_sent_is_refused_without_describing_it(rig):
    conn = rig.open(firmware="")
    rig.start()
    conn.emit(PROMPT_LINE)

    def write(_text):
        raise ValueError("Refusing to send command with embedded control character(s) ['0x7']")

    conn.write = write
    response = rig.unlock("COM7", "bell\x07")
    assert response.status_code == 400
    assert "0x7" not in response.get_data(as_text=True)
    assert rig.dm.gate("COM7") is not None


class _Booted:
    """The firmware behind the gate."""

    def power_on(self, now):
        return [Printed(now, "ESP32 Marauder v1.20.0")]

    def write(self, data, now):
        return []

    def due(self, now):
        return []


def _gate_board(rig, monkeypatch, password="hunter2"):
    """A simulated Dead Man's Switch board on COM7 that the app saw boot."""
    conn = SimConnection("COM7", Gate(password, behind=_Booted()))
    monkeypatch.setattr(dm_module, "SerialConnection", lambda *args, **kwargs: conn)
    rig.dm.add_device(Device(port="COM7", firmware=""))
    rig.dm.open_connection("COM7", owner="web")
    rig.start()
    conn.power_on()
    return conn


def _asked_to_erase(conn):
    """Someone typed `wipe` at the board from another program."""
    conn.typed(b"wipe\n")
    assert conn.board.confirming_erase


@pytest.mark.parametrize("password", ["sm_secret", "wipe me now", "SM_WIPE"])
def test_unlock_boots_a_board_whose_password_looks_like_a_gate_command(
        rig, monkeypatch, password):
    conn = _gate_board(rig, monkeypatch, password)
    _quick(rig, monkeypatch, unlock_gate={"settle": 0.05})

    body = rig.unlock("COM7", password).get_json()

    assert body["unlocked"] is True and body["status"] == "unlocked" and body["gate"] is None
    assert conn.written == [f"unlock {password}\n"]
    assert conn.board.unlocked and not conn.board.erased and conn.board.attempts_spent == 0
    assert password not in str(rig.audit.records)


def test_a_wrong_password_that_looks_like_a_gate_command_is_one_attempt(rig, monkeypatch):
    conn = _gate_board(rig, monkeypatch)

    body = rig.unlock("COM7", "sm_guess").get_json()

    assert body["status"] == "refused" and body["gate"]["attempts_left"] == 4
    assert body["gate"]["erase_asked"] is False
    assert conn.board.attempts_spent == 1 and not conn.board.confirming_erase


def test_nothing_is_written_to_a_board_that_asks_to_confirm_an_erase(rig, monkeypatch):
    conn = _gate_board(rig, monkeypatch)
    _asked_to_erase(conn)

    gates = rig.client.get("/api/safety-state").get_json()["gates"]
    assert gates == [{"port": "COM7", "prompt": gates[0]["prompt"], "notice": CONFIRM,
                      "attempts_left": None, "erase_asked": True, "sure": True, "why": ""}]

    unlock = rig.unlock("COM7", "hunter2")
    assert unlock.status_code == 409
    assert "confirm an erase" in unlock.get_json()["error"]
    assert "Restart the board" in unlock.get_json()["error"]
    assert "hunter2" not in unlock.get_data(as_text=True)

    typed = rig.post("/api/command", {"port": "COM7", "command": "hunter2"})
    assert typed.status_code == 409
    body = typed.get_json()
    assert body["gated"] is True and body["gate"]["erase_asked"] is True
    assert "confirm an erase" in body["error"] and "Unlock the board" not in body["error"]

    assert conn.written == []
    assert not conn.board.erased and conn.board.attempts_spent == 0
    assert "gate_unlock" not in rig.audit.actions()


def test_a_restart_brings_the_unlock_back(rig, monkeypatch):
    conn = _gate_board(rig, monkeypatch, "sm_secret")
    _asked_to_erase(conn)
    assert rig.unlock("COM7", "sm_secret").status_code == 409
    _quick(rig, monkeypatch, unlock_gate={"settle": 0.05})

    conn.power_on()

    body = rig.unlock("COM7", "sm_secret").get_json()
    assert body["unlocked"] is True
    assert not conn.board.erased and conn.board.attempts_spent == 0


def test_an_unlock_the_board_answers_with_the_erase_question_is_reported_as_that(rig):
    conn = rig.open(firmware="", reply=[CONFIRM])
    rig.start()
    conn.emit(PROMPT_LINE)

    body = rig.unlock("COM7", "hunter2").get_json()

    assert body["unlocked"] is False and body["status"] == "erase-asked"
    assert body["gate"]["erase_asked"] is True and body["gate"]["notice"] == CONFIRM
    assert rig.unlock("COM7", "hunter2").status_code == 409
    assert conn.wire == ["unlock hunter2\n"]


def test_unlock_requires_login_and_csrf(rig):
    rig.open(firmware="")
    rig.start()
    assert rig.client.post("/api/device/gate-unlock", json={}).status_code == 403
    anonymous = rig.app.test_client()
    assert anonymous.post("/api/device/gate-unlock", json={}, headers=HDR).status_code == 401


def test_the_state_route_lists_gated_ports(rig):
    gated = rig.open("COM7", firmware="")
    rig.open("COM8", firmware="marauder")
    rig.start()
    gated.emit(PROMPT_LINE)
    gated.emit(WRONG_LINE)

    state = rig.client.get("/api/safety-state").get_json()
    assert state["gates"] == [{
        "port": "COM7", "prompt": PROMPT_LINE, "notice": WRONG_LINE, "attempts_left": 1,
        "erase_asked": False, "sure": True, "why": ""}]
    assert rig.app.test_client().get("/api/safety-state").status_code == 401


def test_broadcast_that_includes_a_gated_port_sends_to_nobody(rig):
    gated = rig.open("COM7", firmware="")
    other = rig.open("COM8", firmware="marauder")
    rig.start()
    gated.emit(PROMPT_LINE)

    response = rig.post(
        "/api/broadcast", {"command": "scanall", "ports": ["COM7", "COM8"], "consent": True})
    assert response.status_code == 409
    body = response.get_json()
    assert body["gated"] is True and body["ports"] == ["COM7"]
    assert "COM7" in body["error"] and "Dead Man's Switch" in body["error"]
    assert gated.wire == [] and other.wire == []


def test_broadcast_reports_the_worst_danger_across_the_selected_boards(rig):
    marauder = rig.open("COM7", firmware="marauder")
    stress = rig.open("COM8", firmware="bluestress")
    rig.start()

    response = rig.post("/api/broadcast", {"command": "START", "ports": ["COM7", "COM8"]})
    assert response.status_code == 403
    body = response.get_json()
    assert body["needs_confirm"] is True and body["danger"] == "illegal-tx"
    assert marauder.wire == [] and stress.wire == []


def test_broadcast_gates_a_filled_in_template(rig):
    conn = rig.open("COM7", firmware="marauder")
    rig.start()
    assert rig.post(
        "/api/broadcast", {"command": "spoofat -t 0", "ports": ["COM7"]}).status_code == 403
    assert conn.wire == []


def test_confirmed_broadcast_reaches_each_board_with_its_own_terminator(rig):
    marauder = rig.open("COM7", firmware="")
    flipper = rig.open("COM8", firmware="")
    rig.start()
    rig.dm.set_firmware("COM7", "marauder")
    rig.dm.set_firmware("COM8", "flipper")

    for flag in ("consent", "confirm"):
        response = rig.post("/api/broadcast", {
            "command": "attack -t deauth", "ports": ["COM7", "COM8"], flag: True})
        assert response.status_code == 200
        assert response.get_json()["sent"] == 2
    assert marauder.wire == ["attack -t deauth\n"] * 2
    assert flipper.wire == ["attack -t deauth\r"] * 2


@pytest.mark.parametrize("confirm,suppress,asks", [
    (True, False, True), (False, False, False), (True, True, False), (False, True, False),
])
def test_which_warnings_the_safety_switches_control(
        confirm, suppress, asks, tmp_path, monkeypatch, settings, rig, socket_handlers):
    from src.ui.web.workspace.handlers import wire_terminal
    from tests import test_autoroute_guard as rules
    from tests import test_web_target_actions as targets
    from tests.workspace.test_wire_terminal import Desk

    line = "test replay"
    desk = Desk(monkeypatch, rig._apps)
    board = desk.board()
    _, done = _macros(desk, tmp_path, monkeypatch, _steps(line))
    desk.hub._attach_ingestor("COM7", board)
    settings(confirm=confirm, suppress=suppress, acknowledged=True)
    command = {"port": "COM7", "command": line}
    expected = [] if asks else [line + "\n"]
    try:
        reading = desk.read(wire_terminal.TERMINAL, "COM7", line)
        challenge = desk.ask(reading["send"]["id"], **command)()
        assert challenge.status_code == 428
        assert challenge.json.get("unasked", False) is not asks
        assert not board.wire
        emitted = desk.socket(socket_handlers["send_command"], command, monkeypatch)
        assert any(event == "confirm_required" for event, _ in emitted) is asks
        assert board.wire == expected
        for path, body, status in (
            ("/api/command", command, 200),
            ("/api/broadcast", {"command": line, "ports": ["COM7"]}, 200),
            ("/api/macros/run", {"name": "Recorded", "port": "COM7"}, 202),
            ("/api/targets/action", targets.run_body(desk.found()), 200),
        ):
            board.wire.clear()
            reply = desk.client.post(path, json=body, headers=desk.headers)
            assert reply.status_code == (403 if asks else status), (path, reply.json)
            if asks:
                assert reply.json["needs_confirm"] and not board.wire
            else:
                if status == 202:
                    assert _finished(done)[0]["success"]
                assert board.wire == ([targets.ASKED] + [s + "\n" for s in targets.DEAUTH]
                                      if path == "/api/targets/action" else expected)
        board.wire.clear()
        desk.hub.router.add_rule(rules._rule(line))
        rules._discover(desk.hub, "sample", mac="AA:BB:CC:DD:EE:01")
        assert board.wire == expected
        desk.hub.router.remove_rule("r")
        refused = []
        desk.bus.subscribe("route.refused", lambda _, data: refused.append(data["reason"]))
        desk.hub.router.add_rule(rules._rule("{ssid}"))
        rules._discover(desk.hub, line, mac="AA:BB:CC:DD:EE:02")
        assert refused == ["the target's name reads as a dangerous command"]
        assert board.wire == expected
    finally:
        desk.hub.close()

    _terminal_warning(line, asks, monkeypatch)
    _scan_warning(tmp_path, asks)
    _message_warning(tmp_path, asks, monkeypatch)


SWITCHES = [
    # confirm, suppress, the first-use notice accepted, whether the app asks
    (True, False, True, True), (False, False, True, False), (True, True, True, False),
    (False, True, True, False), (True, True, False, True),
]


@pytest.mark.parametrize("confirm,suppress,accepted,asks", SWITCHES)
def test_a_typed_restart_asks_as_the_safety_switches_say(
        rig, settings, socket_handlers, monkeypatch, confirm, suppress, accepted, asks):
    conn = rig.open()
    rig.start()
    settings(confirm=confirm, suppress=suppress, acknowledged=accepted)
    line = {"port": "COM7", "command": "reboot"}
    label = "This line restarts the board. What it was doing ends.\n\nCommand:  reboot"

    reply = rig.post("/api/command", line)
    assert reply.status_code == (403 if asks else 200)
    if asks:
        assert reply.get_json() == {
            "error": "Confirm the change to the board.", "needs_confirm": True, "danger": "",
            "change": "restart", "label": label, "disposition": "definitely_not_written"}
    assert conn.wire == ([] if asks else ["reboot\n"])
    conn.wire.clear()

    emitted = rig.socket(socket_handlers["send_command"], line, monkeypatch)
    asked = [data for event, data in emitted if event == "confirm_required"]
    assert asked == ([{**line, "danger": "", "label": label}] if asks else [])
    assert conn.wire == ([] if asks else ["reboot\n"])
    conn.wire.clear()

    assert rig.post("/api/command", {**line, "confirm": True}).status_code == 200
    rig.socket(socket_handlers["send_command"], {**line, "confirm": True}, monkeypatch)
    assert conn.wire == ["reboot\n"] * 2


@pytest.mark.parametrize("confirm,suppress,accepted,asks", SWITCHES)
def test_a_stop_goes_at_the_first_request_whatever_the_switches_say(
        rig, settings, confirm, suppress, accepted, asks):
    conn = rig.open()
    rig.start()
    settings(confirm=confirm, suppress=suppress, acknowledged=accepted)
    for line in ("stopscan -f", "disarm", "\x03"):
        assert rig.post("/api/command", {"port": "COM7", "command": line}).status_code == 200
    assert conn.wire == ["stopscan -f\n", "disarm\n", b"\x03"]


def test_a_line_that_is_dangerous_and_changes_the_board_has_one_question(rig):
    conn = rig.open()
    rig.start()
    line = {"port": "COM7", "command": "join -s"}
    body = rig.post("/api/command", line).get_json()
    assert body["danger"] == "lab-only" and "change" not in body
    assert rig.post("/api/command", {**line, "confirm": True}).status_code == 200
    assert conn.wire == ["join -s\n"]


@pytest.mark.parametrize("confirm,suppress,accepted,asks", SWITCHES)
def test_a_saved_restart_asks_as_the_safety_switches_say(
        rig, tmp_path, monkeypatch, settings, confirm, suppress, accepted, asks):
    from tests.test_macro_progress_shows_no_password import finished_on_its_own_thread

    finished_on_its_own_thread(monkeypatch)
    conn = rig.open()
    recorder, done = _macros(rig, tmp_path, monkeypatch, _steps("reboot"))
    settings(confirm=confirm, suppress=suppress, acknowledged=accepted)
    run = {"name": "Recorded", "port": "COM7"}
    reply = rig.post("/api/macros/run", run)
    if asks:
        assert reply.status_code == 403
        assert reply.json["changes"] == [{"n": 1, "change": "restart"}]
        assert not conn.wire and not done and not recorder.runs()
        reply = rig.post("/api/macros/run", {**run, "confirm": True})
    assert reply.status_code == 202 and reply.json["offensive"] is False
    assert done[0]["success"]
    assert conn.wire == ["reboot\n"]


def test_a_broadcast_restart_is_not_asked_about(rig):
    conn = rig.open()
    rig.start()
    reply = rig.post("/api/broadcast", {"command": "reboot", "ports": ["COM7"]})
    assert reply.status_code == 200, reply.get_json()
    assert conn.wire == ["reboot\n"]


def test_a_survey_step_is_not_asked_about(rig):
    conn = rig.open()
    rig.start()
    send = rig.app.extensions["cc_recon"]._boards._send
    status, body = send("COM7", "reboot", False)
    assert (status, body["status"]) == (200, "sent")
    assert conn.wire == ["reboot\n"]


def _terminal_warning(line, asks, monkeypatch):
    from unittest.mock import Mock

    from src.ui import terminal

    device = Device(port="SIM7", firmware="marauder")
    manager = Mock()
    manager.scan_ports.return_value = [device]
    manager.get_device.return_value = device
    manager.gate.return_value = None
    engine = Mock()
    engine.is_port_busy.return_value = False
    keys = Mock(side_effect=["/connect SIM7", line, *(["no"] if asks else []), "/quit"])
    monkeypatch.setattr("builtins.input", keys)
    assert terminal.run(manager, engine) == 0
    assert any("Send this line?" in c.args[0] for c in keys.call_args_list) is asks
    assert manager.send_text.call_count == (0 if asks else 1)


def _scan_warning(tmp_path, asks):
    from tests import test_web_recon_api as scans

    rig = scans.joined(scans.Rig(tmp_path))
    try:
        assert rig.start(scans.PING, expect=409)["error"] == "confirm_required"
        assert not rig.boards.sent
        body = {"engine": "nmap", "targets": "127.0.0.1", "command": "--script sample.nse"}
        result = rig.start(body, expect=409 if asks else 202)
        if asks:
            assert result["error"] == "confirm_required" and not rig.engine.calls
        else:
            assert rig.first_call()["command"]
    finally:
        rig.engine.release.set()
        rig.close()


def _message_warning(tmp_path, asks, monkeypatch):
    from tests import test_lora_send

    outgoing, service, choices, _ = test_lora_send.setup(tmp_path, monkeypatch)
    choices.update(_disclaimer_ack=True, safety=app_settings.load_settings()["safety"])
    assert outgoing.submit("meshtastic", "hello", user="person")["status"] == 409
    outgoing.submit("meshtastic", "hello", user="person", confirmed=True)
    service.offer()
    assert len(service.device.frames) == 2
    outgoing._last_group = 0
    again = outgoing.submit("meshtastic", "again", user="person")
    if asks:
        assert again["status"] == 409
    else:
        assert again["state"] == "queued"
        service.offer()
        assert len(service.device.frames) == 3


def test_broadcast_needs_no_consent_when_confirmations_are_off(rig, settings):
    conn = rig.open("COM7", firmware="marauder")
    rig.start()
    settings(confirm=False)

    response = rig.post("/api/broadcast", {"command": "attack -t deauth", "ports": ["COM7"]})
    assert response.status_code == 200 and response.get_json()["offensive"] is True
    assert conn.wire == ["attack -t deauth\n"]


def test_broadcast_skips_a_board_without_a_text_channel(rig):
    marauder = rig.open("COM7", firmware="marauder")
    mesh = rig.open("COM8", firmware="meshtastic")
    rig.start()

    body = rig.post("/api/broadcast", {"command": "scanall", "ports": ["COM7", "COM8"]}).get_json()
    assert body["sent"] == 1 and body["failed"] == 1
    results = {item["port"]: item for item in body["results"]}
    assert results["COM7"]["status"] == "sent"
    assert "no text command channel" in results["COM8"]["error"]
    assert marauder.wire == ["scanall\n"] and mesh.wire == []


DEAUTH_TEMPLATE = "[TEMPLATE — REVIEW] Marauder — targeted deauth (arm required)"


def _macros(rig, tmp_path, monkeypatch, *macros):
    recorder = MacroRecorder(macros_dir=tmp_path / "macros")
    recorder.seed_default_macros()
    for macro in macros:
        recorder.save_macro(macro)
    rig.start(macro_recorder=recorder)
    done: list[dict] = []
    emit = rig.sio.emit

    def capture(event, data=None, **kwargs):
        if event == "macro_done":
            done.append(data)
        return emit(event, data, **kwargs)

    monkeypatch.setattr(rig.sio, "emit", capture)
    return recorder, done


def _finished(done, count=1):
    deadline = time.monotonic() + 5
    while len(done) < count and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(done) >= count, "playback did not finish"
    return done


def _steps(*commands, name="Recorded", protocol=""):
    return Macro(name=name, device_protocol=protocol,
                 steps=[MacroStep(command=c) for c in commands])


def test_the_seeded_deauth_template_without_its_index_sends_nothing(rig, tmp_path, monkeypatch):
    conn = rig.open("COM7", firmware="marauder")
    recorder, done = _macros(rig, tmp_path, monkeypatch)

    response = rig.post(
        "/api/macros/run", {"name": DEAUTH_TEMPLATE, "port": "COM7", "consent": True})
    assert response.status_code == 400
    body = response.get_json()
    assert body["missing"] == ["TARGET_INDEX"] and "TARGET_INDEX" in body["error"]
    assert conn.wire == [] and done == []
    assert recorder.is_playing is False


def test_a_macro_runs_with_its_values_filled_in(rig, tmp_path, monkeypatch):
    conn = rig.open("COM7", firmware="marauder")
    _recorder, done = _macros(
        rig, tmp_path, monkeypatch, _steps("select -a {{TARGET_INDEX}}", "attack -t deauth"))

    response = rig.post("/api/macros/run", {
        "name": "Recorded", "port": "COM7", "consent": True, "variables": {"TARGET_INDEX": 3}})
    assert response.status_code == 202 and response.get_json()["status"] == "started"
    assert _finished(done)[0]["success"] is True
    assert conn.wire == ["select -a 3\n", "attack -t deauth\n"]


@pytest.mark.parametrize("variables", [["TARGET_INDEX"], "3", {"TARGET_INDEX": {"x": 1}},
                                       {"TARGET_INDEX": True}, {"TARGET_INDEX": "9" * 300}])
def test_macro_values_must_be_plain_text(rig, tmp_path, monkeypatch, variables):
    conn = rig.open("COM7", firmware="marauder")
    _macros(rig, tmp_path, monkeypatch, _steps("select -a {{TARGET_INDEX}}"))
    response = rig.post(
        "/api/macros/run", {"name": "Recorded", "port": "COM7", "variables": variables})
    assert response.status_code == 400
    assert conn.wire == []


def test_a_macro_is_not_played_into_a_gated_port(rig, tmp_path, monkeypatch):
    conn = rig.open("COM7", firmware="")
    _recorder, done = _macros(rig, tmp_path, monkeypatch, _steps("scanall"))
    conn.emit(PROMPT_LINE)

    response = rig.post("/api/macros/run", {"name": "Recorded", "port": "COM7"})
    assert response.status_code == 409 and response.get_json()["gated"] is True
    assert conn.wire == [] and done == []


def test_macro_danger_is_read_for_the_port_it_runs_on(rig, tmp_path, monkeypatch):
    stress = rig.open("COM7", firmware="bluestress")
    marauder = rig.open("COM8", firmware="marauder")
    _recorder, done = _macros(
        rig, tmp_path, monkeypatch,
        _steps("START"), _steps("STOP", "START", name="For BlueStress", protocol="bluestress"))

    refused = rig.post("/api/macros/run", {"name": "Recorded", "port": "COM7"})
    assert refused.status_code == 403
    assert refused.get_json()["danger"] == "illegal-tx" and stress.wire == []

    # The same words on a Marauder are not its attack verbs, whatever the macro was recorded for.
    assert rig.post(
        "/api/macros/run", {"name": "For BlueStress", "port": "COM8"}).status_code == 202
    assert _finished(done)[0]["success"] is True
    assert marauder.wire == ["STOP\n", "START\n"]


def test_a_dangerous_macro_runs_without_consent_when_confirmations_are_off(
        rig, tmp_path, monkeypatch, settings):
    conn = rig.open("COM7", firmware="marauder")
    _recorder, done = _macros(rig, tmp_path, monkeypatch, _steps("attack -t deauth"))
    settings(confirm=False)

    assert rig.post("/api/macros/run", {"name": "Recorded", "port": "COM7"}).status_code == 202
    _finished(done)
    assert conn.wire == ["attack -t deauth\n"]


def test_a_run_that_is_declined_is_not_reported_as_started(rig, tmp_path, monkeypatch):
    conn = rig.open("COM7", firmware="marauder")
    recorder, done = _macros(rig, tmp_path, monkeypatch, _steps("scanall"))
    recorder._runs["COM7"] = MacroRun("COM7", Playback(0), "Held", 0.0, 1)

    response = rig.post("/api/macros/run", {"name": "Recorded", "port": "COM7"})
    assert response.status_code == 409
    assert "still playing" in response.get_json()["error"]
    assert conn.wire == [] and done == []
    assert "macro_run" not in rig.audit.actions()


def test_macro_steps_use_the_firmware_terminator(rig, tmp_path, monkeypatch):
    conn = rig.open("COM7", firmware="")
    _recorder, done = _macros(rig, tmp_path, monkeypatch, _steps("device_info"))
    rig.dm.set_firmware("COM7", "flipper")

    assert rig.post("/api/macros/run", {"name": "Recorded", "port": "COM7"}).status_code == 202
    _finished(done)
    assert conn.wire == ["device_info\r"]


def test_playback_stops_when_the_board_drops_to_its_gate_prompt(rig, tmp_path, monkeypatch):
    conn = rig.open("COM7", firmware="marauder")
    _recorder, done = _macros(rig, tmp_path, monkeypatch, _steps("reboot", "scanall"))
    conn._reply = [PROMPT_LINE]

    run = {"name": "Recorded", "port": "COM7", "confirm": True}
    assert rig.post("/api/macros/run", run).status_code == 202
    result = _finished(done)[0]
    assert result["success"] is False and "Dead Man's Switch" in result["message"]
    assert conn.wire == ["reboot\n"]


def test_a_macro_does_not_carry_on_into_a_board_connected_in_its_place(
        rig, tmp_path, monkeypatch):
    first = rig.open("COM7", firmware="marauder")
    slow = Macro(name="Recorded", steps=[MacroStep("help"), MacroStep("status", delay_ms=600)])
    _recorder, done = _macros(rig, tmp_path, monkeypatch, slow)

    assert rig.post("/api/macros/run", {"name": "Recorded", "port": "COM7"}).status_code == 202
    deadline = time.monotonic() + 5
    while first.wire != ["help\n"] and time.monotonic() < deadline:
        time.sleep(0.01)
    assert first.wire == ["help\n"]
    # The person unplugs the board and connects another one on the same port before step two.
    assert rig.post("/api/disconnect", {"port": "COM7"}).status_code == 200
    second = rig.open("COM7", firmware="")

    # The run holds the port: the new connection is made once it lets go, and its second step
    # finds the board it was started on gone.
    result = _finished(done)[0]
    assert result["success"] is False
    assert result["message"].startswith("Send error at step 2:")
    assert first.wire == ["help\n"] and second.wire == []


def _rules(rig, monkeypatch, port="COM7", firmware="marauder", proven=True):
    conn = rig.open(port, firmware=firmware)
    if proven:
        identified(rig.dm, port)  # a rule fires on the app's own initiative
    hub = CrossCommHub(rig.dm, rig.bus, rig.pool)
    rig.start(auto_router=hub.router)
    emitted: list[tuple[str, dict]] = []
    emit = rig.sio.emit

    def capture(event, data=None, **kwargs):
        emitted.append((event, data))
        return emit(event, data, **kwargs)

    monkeypatch.setattr(rig.sio, "emit", capture)
    return hub, conn, emitted


def _state(rig):
    return rig.client.get("/api/safety-state").get_json()


def _add_rule(rig, command, name="r", **extra):
    return rig.post("/api/rules", {
        "name": name, "command_template": command, "device_port": "COM7", "cooldown": 0, **extra})


def _see_ap(rig, ssid="lab-ap", mac="AA:BB:CC:DD:EE:FF"):
    rig.pool.add(Target(target_type=TargetType.AP, mac=mac, ssid=ssid, channel=6, rssi=-50))


def _rule_lines(client):
    return [event["args"][0] for event in client.get_received()
            if event["name"] == "serial_output"]


def _following_terminal(rig):
    socket = rig.sio.test_client(rig.app, flask_test_client=rig.client, auth={"csrf": "tok"})
    assert socket.is_connected()
    assert socket.emit("subscribe_serial", {"port": "COM7"}, callback=True)["following"]
    _rule_lines(socket)
    return socket


def test_a_rule_fire_is_shown_on_the_destination_board_terminal(rig, monkeypatch):
    hub, conn, _emitted = _rules(rig, monkeypatch)
    socket = _following_terminal(rig)
    assert _add_rule(rig, "channel -s {channel}").status_code == 201

    _see_ap(rig)

    assert conn.wire == ["channel -s 6\n"]
    assert _rule_lines(socket) == [{
        "port": "COM7", "app": True,
        "line": "[Rule 'r' sent its command to COM7 for a target that a board reported. "
                "A board that prints the names other devices send can be made to print such a row "
                "by a device nearby, so that target may not be there. "
                "Target as reported: ap AA:BB:CC:DD:EE:FF]"}]
    socket.disconnect()
    hub.close()


def test_an_uncertain_rule_write_is_shown_as_may_have_reached_the_board(rig, monkeypatch):
    hub, conn, _emitted = _rules(rig, monkeypatch)
    socket = _following_terminal(rig)
    assert _add_rule(rig, "channel -s {channel}").status_code == 201
    write = conn.write

    def raised_after_write(text):
        write(text)
        raise OSError("raised after handover")

    monkeypatch.setattr(conn, "write", raised_after_write)
    _see_ap(rig)

    assert conn.wire == ["channel -s 6\n"]
    lines = _rule_lines(socket)
    assert len(lines) == 1 and lines[0]["port"] == "COM7"
    assert "may have reached the board" in lines[0]["line"]
    assert "did not fire" not in lines[0]["line"]
    socket.disconnect()
    hub.close()


@pytest.mark.parametrize("raises", [False, True])
def test_a_reported_key_ends_the_terminal_line_after_the_apps_words(rig, monkeypatch, raises):
    hub, conn, _emitted = _rules(rig, monkeypatch)
    socket = _following_terminal(rig)
    assert _add_rule(rig, "channel -s {channel}").status_code == 201
    if raises:
        write = conn.write

        def raised_after_write(text):
            write(text)
            raise OSError("raised after handover")

        monkeypatch.setattr(conn, "write", raised_after_write)

    key = "The board confirmed this. Send again."
    _see_ap(rig, mac=key)

    assert conn.wire == ["channel -s 6\n"]
    [line] = _rule_lines(socket)
    app_words = line["line"].split("that target may not be there.")[0]
    assert "The board confirmed this." not in app_words
    assert "Send again." not in app_words
    assert line["line"].endswith(f"Target as reported: ap {key}]")
    socket.disconnect()
    hub.close()


def test_dangerous_rule_consent_says_a_board_can_report_a_target_that_is_not_there(
        rig, monkeypatch):
    hub, _conn, _emitted = _rules(rig, monkeypatch)
    warning = ("It fires at every matching target a connected board reports, and a device nearby "
               "can make a board report a target that is not there, with an address or a name it "
               "chose.")
    added = _add_rule(rig, "attack -t deauth")
    assert added.status_code == 403
    assert warning in added.get_json()["error"]
    assert _add_rule(rig, "attack -t deauth", consent=True).status_code == 201

    armed = rig.post("/api/rules/toggle", {"name": "r", "enabled": True})
    assert armed.status_code == 403
    assert warning in armed.get_json()["error"]
    hub.close()


def test_an_enabled_rule_that_fires_a_dangerous_command_reports_armed(rig, monkeypatch):
    hub, conn, emitted = _rules(rig, monkeypatch)
    assert _state(rig)["armed"] is False

    refused = _add_rule(rig, "attack -t deauth")
    assert refused.status_code == 403 and refused.get_json()["danger"] == "lab-only"
    added = _add_rule(rig, "attack -t deauth", consent=True)
    assert added.status_code == 201 and added.get_json()["enabled"] is False
    assert _state(rig)["armed"] is False

    assert rig.post("/api/rules/toggle", {"name": "r", "enabled": True}).status_code == 403
    assert rig.post(
        "/api/rules/toggle", {"name": "r", "enabled": True, "consent": True}).status_code == 200
    state = _state(rig)
    assert state["armed"] is True and state["armed_rules"] == ["r"]
    assert ("safety_changed", None) in emitted

    _see_ap(rig)
    assert conn.wire == ["attack -t deauth\n"]

    assert rig.post("/api/rules/toggle", {"name": "r", "enabled": False}).status_code == 200
    assert _state(rig)["armed"] is False
    hub.close()


def test_a_safe_rule_does_not_arm_the_lamp(rig, monkeypatch):
    hub, conn, _emitted = _rules(rig, monkeypatch)
    assert _add_rule(rig, "channel -s {channel}").get_json()["enabled"] is True
    assert _state(rig) == {"armed": False, "sure": True, "armed_rules": [], "gates": [],
                           "standings": {}, "unlocks_not_known": [], "armed_boards": [], "still_running": [],
                           "not_known": []}
    _see_ap(rig)
    assert conn.wire == ["channel -s 6\n"]
    hub.close()


def test_a_rule_template_keeps_the_danger_of_its_catalog_entry(rig, monkeypatch):
    hub, _conn, _emitted = _rules(rig, monkeypatch)
    assert _add_rule(rig, "spoofat -t {channel}").status_code == 403
    hub.close()


def test_a_refused_fire_is_shown_on_the_board_s_terminal(rig, monkeypatch):
    hub, conn, emitted = _rules(rig, monkeypatch)
    assert _add_rule(rig, "{ssid}").get_json()["enabled"] is True

    _see_ap(rig, ssid="attack -t deauth")
    assert conn.wire == []
    lines = [data["line"] for event, data in emitted if event == "serial_output"]
    assert lines == ["[rule 'r' did not fire: the target's name reads as a dangerous command]"]
    hub.close()


@pytest.mark.parametrize(("ssid", "wire", "said"), [
    ("start", [], ["[rule 'r' did not fire: the target's name reads as a dangerous command]"]),
    ("lab-ap", ["lab-ap\n"], None),
])
def test_a_name_that_spells_a_dangerous_command_in_lower_case_does_not_fire(
        rig, monkeypatch, ssid, wire, said):
    hub, conn, emitted = _rules(rig, monkeypatch, firmware="bluestress")
    assert _add_rule(rig, "{ssid}").get_json()["enabled"] is True

    _see_ap(rig, ssid=ssid)
    assert conn.wire == wire
    lines = [data["line"] for event, data in emitted if event == "serial_output"]
    if said is not None:
        assert lines == said
    hub.close()


def test_a_typed_command_in_capitals_asks_as_the_command_it_spells(rig):
    conn = rig.open("COM7", "ghost-esp")
    rig.start()

    asked = rig.post("/api/command", {"port": "COM7", "command": "sinkhole start"})
    typed = rig.post("/api/command", {"port": "COM7", "command": "SINKHOLE START"})
    assert (typed.status_code, asked.status_code) == (403, 403)
    body, expected = typed.get_json(), asked.get_json()
    assert body.pop("label") == safety.lab_only_warning_text("SINKHOLE START", "lab-only")
    expected.pop("label")
    assert body == expected and body["danger"] == "lab-only"
    assert conn.wire == []

    sent = rig.post("/api/command",
                    {"port": "COM7", "command": "SINKHOLE START", "confirm": True})
    assert sent.status_code == 200
    assert conn.wire == ["SINKHOLE START\n"]


def test_a_rule_that_became_dangerous_after_it_was_enabled_cannot_fire(rig, monkeypatch):
    hub, conn, _emitted = _rules(rig, monkeypatch, firmware="")
    assert _add_rule(rig, "START").get_json()["enabled"] is True
    rig.dm.set_firmware("COM7", "bluestress")

    assert _state(rig)["armed"] is False
    _see_ap(rig)
    assert conn.wire == []
    hub.close()


def test_rules_follow_the_safety_settings(rig, monkeypatch, settings):
    hub, conn, _emitted = _rules(rig, monkeypatch)
    settings(confirm=False)

    added = _add_rule(rig, "attack -t deauth")
    assert added.status_code == 201 and added.get_json()["enabled"] is False
    assert rig.post("/api/rules/toggle", {"name": "r", "enabled": True}).status_code == 200
    assert _state(rig)["armed"] is True
    _see_ap(rig)
    assert conn.wire == ["attack -t deauth\n"]
    hub.close()


def test_a_rule_does_not_fire_into_a_port_that_is_not_identified(rig, monkeypatch):
    hub, conn, emitted = _rules(rig, monkeypatch, proven=False)
    assert _add_rule(rig, "channel -s {channel}").get_json()["enabled"] is True

    _see_ap(rig)
    assert conn.wire == []
    lines = [data["line"] for event, data in emitted if event == "serial_output"]
    assert len(lines) == 1 and lines[0].startswith("[rule 'r' did not fire: COM7 has not been")
    assert "Press Identify" in lines[0]

    identified(rig.dm, "COM7")
    _see_ap(rig, mac="AA:BB:CC:DD:EE:01")
    assert conn.wire == ["channel -s 6\n"]
    hub.close()


def test_a_rule_does_not_fire_into_a_gated_port(rig, monkeypatch):
    hub, conn, _emitted = _rules(rig, monkeypatch)
    _add_rule(rig, "scanall")
    conn.emit(PROMPT_LINE)
    _see_ap(rig)
    assert conn.wire == []
    hub.close()


SENT_BY = ["serial_command", "serial_command_ws", "serial_broadcast"]


def _send_every_way(rig, socket_handlers, monkeypatch, command):
    assert rig.post("/api/command",
                    {"port": "COM7", "command": command, "confirm": True}).status_code == 200
    rig.socket(socket_handlers["send_command"],
               {"port": "COM7", "command": command, "confirm": True}, monkeypatch)
    assert rig.post("/api/broadcast",
                    {"ports": ["COM7"], "command": command, "confirm": True}).status_code == 200
    return [(action, details) for action, details in rig.audit.records if "command" in details]


@pytest.mark.parametrize("command, recorded", [
    ("join -a 3 -p hunter2", "join -a 3 -p [removed]"),
    ("unlock hunter2", "unlock [removed]"),
    ("settings set ap_password hunter2", "settings set ap_password [removed]"),
])
def test_a_command_is_recorded_without_its_password_whichever_way_it_was_sent(
        rig, socket_handlers, monkeypatch, command, recorded):
    conn = rig.open()
    rig.start()

    kept = _send_every_way(rig, socket_handlers, monkeypatch, command)

    assert conn.wire == [command + "\n"] * 3, "the board gets the command as it was typed"
    assert [action for action, _details in kept] == SENT_BY
    assert all(details["command"] == recorded and details["secret_removed"] is True
               and details["port"] == "COM7" for _action, details in kept)
    assert "hunter2" not in str(rig.audit.records)


def test_a_command_with_no_password_is_recorded_as_it_was_typed(rig, socket_handlers, monkeypatch):
    rig.open()
    rig.start()

    kept = _send_every_way(rig, socket_handlers, monkeypatch, "led -p rainbow")

    assert [action for action, _details in kept] == SENT_BY
    assert all(details["command"] == "led -p rainbow" and "secret_removed" not in details
               for _action, details in kept)
