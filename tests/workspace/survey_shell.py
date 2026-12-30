"""The scanner boards of scanner_shell.py, ready for the Survey page and served over pipes."""

import os
from unittest.mock import patch

from tests.test_qm_link import BOARD
from tests.workspace import bench, panel_shell
from tests.workspace.scanner_shell import ScannerBoards
from tests.workspace.test_surveyplan import silent_to, west


def told(rig, action):
    if action == "ready":
        rig.attach()
        with rig.app.test_request_context():
            assert rig.links.open_port("COM7", "scanners")["ok"]
        rig.nodes.save(BOARD, name="North", ble=True, led=None)
    elif action == "hub":
        west(rig)
    elif action == "silent":
        silent_to(rig.devices["COM7"], "STOP")
    elif action == "owned":
        with rig.app.test_request_context():
            rig.field.service("scanners").start("drive", {"country": "US", "bands": ["2.4"]})
    elif action == "viewer":
        rig.client.environ_base["HTTP_X_FORWARDED_FOR"] = "192.0.2.1"
    elif action != "lines":
        raise ValueError(action)
    return [line for line in rig.written if line.startswith(("#PLAN", "#START", "#STOP"))]


if __name__ == "__main__":
    with (patch.dict(os.environ, CC_WEB_USER="admin", CC_WEB_PASS="test-pass-123"),
          patch.object(panel_shell, "Boards", ScannerBoards)):
        panel_shell.serve(bench.COLLECT, told)
