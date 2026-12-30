"""The rules page with its engine and one simulated Marauder on COM7, served over pipes."""

import os
from unittest.mock import patch

from src.core.cross_comm_hub import CrossCommHub
from src.models.target import Target, TargetType
from src.ui.web import app as webapp
from tests.ports import identified
from tests.workspace import bench, panel_shell
from tests.workspace.test_dispatch import OfflineField, sign_in
from tests.workspace.test_wire_broadcast_send import Boards


class RuleBoards(Boards):
    """The boards of the broadcast tests, with the hub's rule engine handed to the app as the
    runtime hands it over."""

    engine_present = True

    def start(self):
        self.hub = CrossCommHub(self.dm, self.bus, self.pool, busy=self.engine.is_port_busy)
        with patch("src.security.win_acl._run_icacls", return_value=False):
            self.app, self.sio = webapp.create_app(
                self.dm, self.engine, self.bus, self.pool, audit=self.audit,
                auto_router=self.hub.router if self.engine_present else None,
                desktop_token="one-use", host_shell_loopback=True, field=OfflineField)
        self._apps.append(self.app)
        self.app.config["WORKSPACE_ENABLED"] = True
        self.app.config["cc_hub"] = self.hub
        self.client, self.headers = sign_in(self.app)
        self.field = self.app.extensions["cc_field"]
        for port in self.conns:
            identified(self.dm, port)

    def older(self, path, **body):
        """A change through the route the older page uses."""
        return self.client.post("/api/rules" + path, json=body, headers=self.headers)

    def see(self, ssid="lab-ap", mac="AA:BB:CC:DD:EE:FF"):
        self.pool.add(Target(target_type=TargetType.AP, mac=mac, ssid=ssid, channel=6, rssi=-50))


def told(rig, action):
    if action == "see":
        rig.see()
    elif action == "viewer":
        rig.client.environ_base["HTTP_X_FORWARDED_FOR"] = "192.0.2.1"
    elif action != "lines":
        raise ValueError(action)
    return [line.strip() for line in rig.conns["COM7"].wire]


if __name__ == "__main__":
    with (patch.dict(os.environ, CC_WEB_USER="admin", CC_WEB_PASS="test-pass-123"),
          patch.object(panel_shell, "Boards", RuleBoards)):
        panel_shell.serve(bench.COLLECT, told)
