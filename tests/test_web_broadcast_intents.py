"""One intent to every capable board, shown and sent from the workspace.

The routes go through the real app, a real hub with its real broadcast engine and the stand-in
serial ports of the send gate's tests. Each board is sent its own firmware's lines, only on the
connection its plan was made on, and only once the person has seen what would go.
"""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core import device_manager as dm_module
from src.core.broadcast import BroadcastVerb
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
