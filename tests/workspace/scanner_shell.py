"""A signed-in workspace with simulated USB boards, served over pipes."""

import os
import socket
import subprocess
from unittest.mock import patch

import serial

from src.core import device_manager
from src.core.qmnode import feed, hub, link, registry, run
from src.models.device import Device
from tests.test_qm_hub import Vault
from tests.test_qm_link import BOARD, CHILD, Board, Clock
from tests.workspace import bench, panel_shell
from tests.workspace import test_wire_broadcast_send as broadcast


def forbidden(*args, **kwargs):
    raise AssertionError("Unexpected hardware, socket or process")


class ScannerBoards(broadcast.Boards):
    def __init__(self, monkeypatch, apps):
        super().__init__(monkeypatch, apps)
        self.settings = {}
        self.nodes = registry.NodeRegistry(lambda: self.settings, self.settings.update)
        self.clock = Clock()
        self.devices = {}
        self.written = []
        monkeypatch.setattr(serial.Serial, "open", forbidden)
        monkeypatch.setattr(socket.socket, "connect", forbidden)
        monkeypatch.setattr(subprocess, "Popen", forbidden)
        monkeypatch.setattr(device_manager, "SerialConnection", self.connection)

    def board(self, port):
        # The shell normally starts with an open board. Here the person opens it.
        return None

    def attach(self, port="COM7", key=BOARD, firmware=""):
        self.devices[port] = Board(key)
        self.dm.add_device(Device(port=port, firmware=firmware, vid="303A", pid="1001"))
        return self.devices[port]

    def connection(self, port, baud=115200, line_ending="\n", dtr=False):
        conn = broadcast.Board(port, line_ending)
        self.conns[port] = conn
        write = conn.write

        def answer(text):
            self.written.append(text)
            write(text)
            for line in self.devices[port].answer(text):
                conn.emit(line)

        conn.write = answer
        return conn

    def start(self):
        rig = self

        class Field(broadcast.OfflineField):
            def __init__(self, **context):
                super().__init__(**context)
                rig.links = link.QmLinks(rig.dm, None, self.hub, self.audit, rig.nodes,
                                         feed.NodeFeed(self.hub, None), tick_s=None,
                                         hello_wait_s=0, clock=rig.clock)
                self._services.update(node_registry=rig.nodes, qm_links=rig.links)
                rig.vault = Vault()
                self.vault = lambda: rig.vault
                self._services.update(qm_hub=hub.build(self),
                                      scanners=run.ScannerRun(rig.links, rig.nodes, self))

        with patch.object(broadcast, "OfflineField", Field):
            super().start()
        self.links._ingestor = self.field.ingestor = self.hub.ingestor


def told(rig, action):
    if action == "attach":
        rig.attach()
    elif action == "duplicate":
        rig.nodes.save(CHILD, name="West", ble=False, led=None)
    elif action == "refuse":
        rig.devices["COM7"].refuses["LED"] = "gpio"
    elif action == "unplug":
        rig.conns["COM7"].disconnect()
        rig.links.pump()
    elif action == "speak":
        rig.conns["COM7"].emit("Started")
    else:
        raise ValueError(action)
    return len(rig.written)


if __name__ == "__main__":
    with (patch.dict(os.environ, CC_WEB_USER="admin", CC_WEB_PASS="test-pass-123"),
          patch.object(panel_shell, "Boards", ScannerBoards)):
        panel_shell.serve(bench.COLLECT, told)
