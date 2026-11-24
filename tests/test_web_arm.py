"""The arm gate of an LxveOS board, asked about and stepped through from the workspace.

The routes go through the real app and a real hub, over a stand-in LxveOS board that answers
each line with the firmware's own line, as ``lxveos_cli.c`` prints it with the bridge off.
"""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core import device_manager as dm_module
from src.core.cross_comm_hub import CrossCommHub
from src.models.device import Device
from tests.ports import identified
from tests.test_web_send_gate import FakeSerial
from tests.test_web_target_actions import (  # noqa: F401
    Workspace,
    _creds,
    safety_settings,
)

CODE = "4242"
REQUESTED = f"arm requested. Confirm within 30s:  arm {CODE}"
ARMED = "ARMED — offensive-TX ops permitted until 'disarm' or inactivity timeout."
FAILED = "arm confirm failed (ESP_ERR_INVALID_ARG) — state now safe. Re-run 'arm' to start over."
DISARMED = "disarmed — state SAFE. Offensive TX not permitted."
NOT_PERMITTED = "offensive TX not permitted — run 'arm' first (this is an offensive-TX op)."


class LxveOS(FakeSerial):
    """An LxveOS board with its terms accepted and the bridge off. It keeps its gate as
    ``lxveos_arm.c`` does, without the clock, and prints what ``lxveos_cli.c`` prints. A silent
    board prints nothing."""

    def __init__(self, port, line_ending="\n", silent=False):
        super().__init__(port, line_ending)
        self.state = "safe"
        self.silent = silent

    def answer(self, text):
        words = text.split()
        if words == ["arm"]:
            self.state = "pending"
            return [REQUESTED]
        if words == ["arm", "status"]:
            return [f"arm state: {self.state}"]
        if words[:1] == ["arm"]:
            if self.state == "pending" and words[1] == CODE:
                self.state = "armed"
                return [ARMED]
            self.state = "safe" if self.state == "pending" else self.state
            return [FAILED.replace("state now safe", f"state now {self.state}")]
        if words == ["disarm"]:
            self.state = "safe"
            return [DISARMED]
        if words == ["evilportal", "stop"]:
            return ["evil-portal stopped (0 credential(s) captured)"]
        if words[:1] == ["evilportal"]:
            if self.state != "armed":
                return [NOT_PERMITTED]
            return [f'evil-portal up: OPEN AP "{words[1]}" — captive login at '
                    'http://192.168.4.1/  (armed)']
        return []

    def write(self, text):
        self.wire.append(text + self.line_ending)
        for line in [] if self.silent else self.answer(text):
            self.emit(line)


class Arming(Workspace):
    """The app over stand-in boards, with the hub the web runtime builds. The hub reads the
    lines of a connection opened after it, so it is built first."""

    def __init__(self, monkeypatch, apps):
        super().__init__(monkeypatch, apps)
        self.hub = CrossCommHub(self.dm, self.bus, self.pool, busy=self.engine.is_port_busy)

    def start(self, **kwargs):
        client = super().start(hub=False, **kwargs)
        self.app.config["cc_hub"] = self.hub
        return client

    def lxveos(self, port="COM7", silent=False, firmware="lxveos"):
        """An LxveOS board on *port*, connected and identified. Gives its stand-in."""
        self._monkeypatch.setattr(
            dm_module, "SerialConnection",
            lambda port_, baud=115200, line_ending="\n", dtr=False:
            LxveOS(port_, line_ending, silent))
        self.dm.add_device(Device(port=port, firmware=firmware))
        conn = self.dm.open_connection(port, owner="web")
        identified(self.dm, port)
        return conn


@pytest.fixture
def ws(monkeypatch, safety_settings):  # noqa: F811
    apps: list = []
    workspace = Arming(monkeypatch, apps)
    yield workspace
    if workspace.hub is not None:
        workspace.hub.close()
    for app in apps:
        app.extensions["cc_begin_close"]()
    for app in apps:
        app.extensions["cc_finish_close"]()


def arm_state(ws, port="COM7"):
    return ws.client.get("/api/arm", query_string={"port": port})


# -- what the board last said ------------------------------------------------------------------

def test_the_arm_state_is_what_the_board_last_said_in_words(ws):
    board = ws.lxveos()
    ws.start()
    board.emit("arm state: safe")

    answer = arm_state(ws)

    assert answer.status_code == 200
    view = answer.get_json()
    assert (view["supports_arm"], view["state"]) == (True, "safe")
    assert view["words"].startswith("SAFE. The board refuses a new attack until it is armed.")
    assert 0 <= view["age_s"] < 60


def test_a_board_that_said_nothing_of_its_gate_is_said_not_to_have(ws):
    ws.lxveos()
    ws.start()

    view = arm_state(ws).get_json()

    assert (view["state"], view["age_s"]) == ("", None)
    assert view["words"] == "The board has not said whether it is armed. Ask it."


def test_a_port_the_app_does_not_know_is_refused(ws):
    ws.start()

    answer = arm_state(ws, "COM99")

    assert (answer.status_code, answer.get_json()) == (
        400, {"error": "Unknown/unregistered port: COM99"})


def test_no_port_is_refused(ws):
    ws.start()

    answer = ws.client.get("/api/arm")

    assert (answer.status_code, answer.get_json()) == (
        400, {"error": "Unknown/unregistered port: "})


def test_a_port_with_no_board_registered_on_it_is_said_to_have_none(ws, monkeypatch):
    ws.start()
    monkeypatch.setattr(ws.dm, "scan_ports", lambda: [Device(port="COM9")])

    answer = arm_state(ws, "COM9")

    assert (answer.status_code, answer.get_json()) == (404, {"error": "No board on that port."})


def test_the_arm_state_is_given_only_to_a_session_that_signed_in(ws):
    ws.lxveos()
    ws.start()
    with ws.client.session_transaction() as sess:
        sess.clear()

    assert arm_state(ws).status_code == 401
