"""Synthetic boards through the scanner parser, link, registry and hub."""

import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core.field.hub import FieldHub
from src.core.qmnode import feed, partners
from src.core.qmnode.hub import Hub
from src.core.qmnode.link import QmLinks
from src.core.qmnode.registry import NodeRegistry
from tests.test_qm_link import BOARD, CHILD, PORT, Bench, marked

SECOND = "0a0b0c0d0e10"
WIFI = "120,02:00:00:00:00:01,-60,6,2437,0,0,0,0000,4142"
BLE = "50,02:00:00:00:00:02,1,-50,00,,4344"


class SimulatedHub:
    def __init__(self):
        self.bench = Bench(**{PORT: ""})
        self.seen = []
        bus = FieldHub()
        bus.subscribe("observation", self.seen.append)
        saved = [{"id": BOARD, "hub": True}, {"id": CHILD, "wireless": True, "name": "Piglet"}]
        self.nodes = NodeRegistry(lambda: {"scanners": {"nodes": saved}}, pytest.fail)
        services = {"node_registry": self.nodes}
        ctx = SimpleNamespace(hub=bus, service=services.get)
        self.links = QmLinks(self.bench, self.bench, bus, None, self.nodes, lambda: feed.build(ctx),
                             tick_s=None)
        self.hub = services["qm_hub"] = Hub(self.links, self.nodes, None, None)
        assert self.links.open_port(PORT, "scanners")["ok"]
        self.initial = self.bench.sent.copy()
        self.say("C,6,0,2,idle,0,0")

    def say(self, body):
        kind, fields = body.split(",", 1)
        self.bench.say(PORT, self.bench.boards[PORT].numbered(kind, fields))

    def relay(self, origin, body):
        self.bench.say(PORT, marked(f"R,{origin},@{body}"))

    def introduce(self, origin, firmware):
        self.say(f"N,{origin},up,100,-60,1,0")
        self.relay(origin, f"H,1,{origin},{firmware},1.0,4,0,c5,wifi24+ble,US,0,idle")

    def mixed(self):
        for origin, firmware in ((CHILD, "jcmk"), (SECOND, "piglet")):
            self.introduce(origin, firmware)
            self.relay(origin, "W,1," + WIFI)
            self.relay(origin, "W,2,broken")
            self.relay(origin, "B,3," + BLE.replace("-50", "127"))
            self.relay(origin, "B,4," + BLE)

    def close(self):
        assert self.bench.sent == self.initial
        assert self.links.listener_errors == 0
        self.hub.close()
        self.links.close()


@pytest.fixture
def rig():
    receiver = SimulatedHub()
    try:
        yield receiver
    finally:
        receiver.close()


def test_modes_label_and_stop(rig):
    hub = rig.hub
    state = hub.partner_status()
    assert state["remembered"] == [{"id": CHILD, "label": "Piglet"}]
    assert not state["active"] and not state["receivers"]
    rig.introduce(CHILD, "biscuit")
    rig.relay(CHILD, "W,1," + WIFI)
    assert not hub.partner_status()["receivers"]
    first = hub.start_partners("Biscuit", "East", hub.partner_subjects())
    assert first["label"] == "East" and first["active"] and not first["receivers"] and hub.running()
    rig.relay(CHILD, "W,2," + WIFI)
    rig.introduce(SECOND, "piglet")
    rig.relay(SECOND, "W,1," + WIFI)
    row, = hub.partner_status()["receivers"]
    assert row["source"] == "Biscuit" and row["accepted"] == 1
    with pytest.raises(ValueError, match="Stop"):
        hub.start_partners("JCMK", "West", hub.partner_subjects())
    assert hub.partner_status()["label"] == "East"
    hub.cancel_all()
    assert not hub.running()
    rig.relay(CHILD, "W,3," + WIFI)
    stopped, = hub.partner_status()["receivers"]
    assert stopped["state"] == "Stopped" and stopped["last_contact"] == row["last_contact"]
    assert not rig.seen
    assert hub.start_partners("JCMK", "West", hub.partner_subjects())["receivers"] == []


def test_mixed_hub_reports_and_contact_loss(rig):
    hub = rig.hub
    hub.start_partners("JCMK", "Desk", hub.partner_subjects())
    rig.mixed()
    rows = hub.partner_status()["receivers"]
    assert [row["source"] for row in rows] == ["Dual Band Wardriver", "Piglet"]
    assert [row["origin"] for row in rows] == [CHILD, SECOND]
    assert all(row["via"] == BOARD and row["mode"] == "JCMK" and row["state"] == "In contact"
               and row["accepted"] == 2 and row["quarantined"] == row["bad_lines"] == 1
               and row["seq"] == 4 for row in rows)
    assert all(node.foreign for node in hub.members())
    assert not rig.seen
    assert [node.id for node in rig.nodes.saved() if node.wireless] == [CHILD]
    rig.relay(CHILD, "W,5," + WIFI.replace("120,", "20000,"))
    rig.say(f"N,{SECOND},lost,,,2,0")
    first, second = hub.partner_status()["receivers"]
    assert first["quarantined"] == 2 and first["last_contact"] == rows[0]["last_contact"]
    assert second["state"] == "Contact lost" and second["last_contact"] == rows[1]["last_contact"]
    with patch.object(partners, "time", SimpleNamespace(time=lambda: time.time() + 31)):
        assert hub.partner_status()["receivers"][0]["state"] == "Contact lost"


def test_only_a_current_hub_and_compatible_identity_count(rig):
    hub = rig.hub
    hub.start_partners("JCMK", "Desk", hub.partner_subjects())
    rig.say(f"J,{CHILD},-60,jcmk,c5")
    rig.say(f"N,{CHILD},up,100,-60,1,0")
    assert hub.partner_status()["receivers"] == []
    rig.introduce(CHILD, "1.3.0")
    rig.relay(CHILD, "W,1," + WIFI)
    assert len(rig.seen) == 1 and not hub.partner_status()["receivers"]
    rig.introduce(SECOND, "jcmk6g")
    rig.relay(SECOND, "W,1," + WIFI)
    row, = hub.partner_status()["receivers"]
    assert row["source"] == "Dual Band Wardriver 6 GHz" and len(rig.seen) == 1
    rig.links.close()
    assert hub.partner_status()["receivers"][0]["state"] == "Contact lost"


def test_changed_source_preserves_the_previous_counts(rig):
    hub = rig.hub
    hub.start_partners("JCMK", "Desk", hub.partner_subjects())
    rig.introduce(CHILD, "jcmk")
    rig.relay(CHILD, "W,1," + WIFI)
    rig.introduce(CHILD, "piglet")
    rig.relay(CHILD, "B,2," + BLE)
    old, new = hub.partner_status()["receivers"]
    assert old["state"] == "Contact lost" and old["accepted"] == 1 and old["kind"] == "Wi-Fi"
    assert new["state"] == "In contact" and new["accepted"] == 1 and new["kind"] == "Bluetooth"
