"""Serve the signed-in Evidence page with the real Finder and a simulated Bluetooth radio."""

import time
from unittest.mock import patch

from tests.workspace import bench, finder_rig, panel_shell
from tests.workspace import test_wire_broadcast_send as broadcast


class FinderBoards(broadcast.Boards):
    def start(self):
        super().start()
        finder_rig.seat(self.field)
        finder_rig.begin_scan(self.field)


def told(rig, said):
    if "advertise" in said:
        for heard in said["advertise"]:
            finder_rig.advertise(**heard)
    if "wifi" in said:
        rig.field.hub.publish("observation", finder_rig.access_point(time.time(), **said["wifi"]))
    if said.get("scan") == "stop":
        rig.field._services["host_ble"].stop()
    if said.get("scan") == "start":
        finder_rig.begin_scan(rig.field)
    engine = rig.field._services["finder"]
    return dict(running=engine.running(), errors=rig.field.hub.callback_errors)


if __name__ == "__main__":
    # The page's shell opens its simulated board, so only what lies below a board is shut here.
    with (finder_rig.simulated_radio(), finder_rig.nothing_opens(finder_rig.SHUT),
          patch.object(panel_shell, "Boards", FinderBoards)):
        panel_shell.serve(bench.COLLECT, told)
