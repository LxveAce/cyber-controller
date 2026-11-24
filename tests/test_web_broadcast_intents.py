"""One intent to every capable board, shown and sent from the workspace.

The routes go through the real app, a real hub with its real broadcast engine and the stand-in
serial ports of the send gate's tests. Each board is sent its own firmware's lines, only on the
connection its plan was made on, and only once the person has seen what would go.
"""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core import device_manager as dm_module
from src.core import safety
from src.core.broadcast import BROADCAST_ACTIONS, BroadcastVerb
from src.core.cross_comm import EventBus, TargetPool
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.models.device import Device
from src.ui.web import app as webapp
from tests.ports import identified
from tests.test_web_send_gate import FakeSerial
from tests.test_web_target_actions import Workspace, _creds, clock, safety_settings  # noqa: F401


class Intents(Workspace):
    """The app over stand-in ports, with the hub the web runtime builds: one that asks the
    flash engine whether a flash holds a port."""

    def start(self, hub=True, **kwargs):
        client = super().start(hub=False, **kwargs)
        if hub:
            self.hub = CrossCommHub(self.dm, self.bus, self.pool, busy=self.engine.is_port_busy)
            self.app.config["cc_hub"] = self.hub
        return client


@pytest.fixture
def ws(monkeypatch, safety_settings):  # noqa: F811
    apps: list = []
    workspace = Intents(monkeypatch, apps)
    yield workspace
    if workspace.hub is not None:
        workspace.hub.close()
    for app in apps:
        app.extensions["cc_begin_close"]()
    for app in apps:
        app.extensions["cc_finish_close"]()


# -- the hub knows a flash ----------------------------------------------------------------------

def a_board_on(monkeypatch, dm, port="COM7", firmware="marauder"):
    """A board on *port* of *dm*, connected and identified."""
    monkeypatch.setattr(dm_module, "SerialConnection",
                        lambda port_, baud=115200, line_ending="\n": FakeSerial(port_, line_ending))
    dm.add_device(Device(port=port, firmware=firmware))
    dm.open_connection(port, owner="web")
    identified(dm, port)


def test_the_web_runtime_leaves_a_board_that_is_flashing_out_of_an_intent(monkeypatch):
    dm, engine = DeviceManager(), FlashEngine()
    a_board_on(monkeypatch, dm)
    app, _socketio, begin_close, finish_close = webapp._build_web_runtime(
        dm, engine, EventBus(), TargetPool(), host="127.0.0.1", port=5000, audit=None,
        desktop_token=None)
    try:
        with engine._port_guard("COM7"):
            plan = app.config["cc_hub"].broadcast.plan(BroadcastVerb.FIND_APS)
    finally:
        begin_close()
        finish_close()

    assert plan.concrete == []
    assert plan.skipped == [("COM7", "marauder", "busy with a flash")]


def test_a_hub_built_without_a_flash_engine_leaves_no_board_out_for_one(monkeypatch):
    dm, engine = DeviceManager(), FlashEngine()
    a_board_on(monkeypatch, dm)
    hub = CrossCommHub(dm, EventBus())
    try:
        with engine._port_guard("COM7"):
            plan = hub.broadcast.plan(BroadcastVerb.FIND_APS)
    finally:
        hub.close()

    assert [(c.port, c.lines) for c in plan.concrete] == [("COM7", ("scanall",))]


# -- the intents and what each board would be sent ---------------------------------------------

SELECT_ALL_SWITCHES = (
    "Marauder's select -a all switches the mark of every network. Networks marked before are "
    "unmarked, and the attack goes to the others.")


def marauder_and_flipper(ws):
    """A Marauder on COM7 and a Flipper on COM8, connected and identified. Gives the two."""
    boards = ws.board("COM7", "marauder"), ws.board("COM8", "flipper")
    ws.start()
    return boards


def intents(ws, **query):
    answer = ws.client.get("/api/broadcast/intents", query_string=query)
    assert answer.status_code == 200, answer.get_json()
    return {intent["verb"]: intent for intent in answer.get_json()}


def test_every_intent_is_listed_in_order_with_what_each_board_would_be_sent(ws):
    marauder_and_flipper(ws)

    answer = ws.client.get("/api/broadcast/intents")

    assert answer.status_code == 200
    listed = answer.get_json()
    assert [intent["verb"] for intent in listed] == [verb.value for verb in BROADCAST_ACTIONS]
    for intent in listed:
        plan = ws.hub.broadcast.plan(BroadcastVerb(intent["verb"]))
        action = BROADCAST_ACTIONS[BroadcastVerb(intent["verb"])]
        assert intent == {
            "verb": action.verb.value, "label": action.label, "category": action.category.value,
            "description": action.description, "ready": len(plan.concrete),
            "plan": plan.to_dict(), "signature": plan.signature}


def test_each_intent_says_how_many_boards_are_ready_and_why_the_others_are_not(ws):
    marauder_and_flipper(ws)

    listed = intents(ws)

    find = listed["find_aps"]
    assert find["ready"] == 1
    assert find["plan"]["boards"] == [
        {"port": "COM7", "firmware": "marauder", "lines": ["scanall"], "danger": ""}]
    assert find["plan"]["skipped"] == [
        {"port": "COM8", "firmware": "flipper", "reason": "unsupported by this firmware"}]
    assert (listed["subghz_scan"]["ready"], listed["subghz_scan"]["plan"]["boards"][0]["port"]) == (
        1, "COM8")
    deauth = listed["deauth_all"]["plan"]
    assert deauth["danger"] == "lab-only"
    assert deauth["words"] == safety.lab_only_warning_text(
        "Deauth All\nCOM7 (marauder): select -a all ; attack -t deauth\n\n" + SELECT_ALL_SWITCHES,
        "lab-only")
    stop = listed["stop_all"]
    assert (stop["ready"], stop["plan"]["danger"], stop["plan"]["words"]) == (1, "", "")
    assert stop["plan"]["boards"][0]["lines"] == ["stopscan"]


def test_ports_names_the_boards_an_intent_is_shown_for(ws):
    marauder_and_flipper(ws)

    listed = intents(ws, ports="COM8")

    assert listed["find_aps"]["plan"]["skipped"] == [
        {"port": "COM8", "firmware": "flipper", "reason": "unsupported by this firmware"}]
    assert listed["find_aps"]["ready"] == 0
    assert listed["subghz_scan"]["ready"] == 1
    both = intents(ws, ports="COM7,COM8")
    assert both["find_aps"]["signature"] == intents(ws)["find_aps"]["signature"]


@pytest.mark.parametrize("ports, said", [
    ("COM7,COM99", "ports names a port the app does not know: COM99"),
    ("", "ports must be a list of port names"),
    ("COM7,,COM8", "ports must be a list of port names"),
    (",".join(["COM7"] * 65), "ports names more than 64 boards"),
], ids=["an unknown port", "nothing", "an empty name", "one too many"])
def test_a_list_for_ports_the_app_cannot_take_is_refused(ws, ports, said):
    marauder_and_flipper(ws)

    answer = ws.client.get("/api/broadcast/intents", query_string={"ports": ports})

    assert (answer.status_code, answer.get_json()) == (400, {"error": said})


def test_ports_up_to_the_most_taken_are_shown(ws):
    marauder_and_flipper(ws)

    assert intents(ws, ports=",".join(["COM7"] * 64))["find_aps"]["ready"] == 1


def test_the_intents_are_given_only_to_a_session_that_signed_in(ws):
    marauder_and_flipper(ws)

    assert ws.app.test_client().get("/api/broadcast/intents").status_code == 401


def test_a_window_with_no_device_layer_says_so_for_the_intents(ws):
    ws.board()
    ws.start(hub=False)

    answer = ws.client.get("/api/broadcast/intents")

    assert (answer.status_code, answer.get_json()) == (
        503, {"error": "The device layer is not running in this window."})
