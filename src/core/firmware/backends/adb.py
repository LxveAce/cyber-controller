"""adb, for devices that run Android."""
from __future__ import annotations

from src.core.firmware.backend import Asked, Backend, Planned
from src.core.firmware.outcome import Refused

OWN_FLOW = "Not flashed from this list. Use the Orbic / rayhunter card on the Dashboard."

BACKEND = Backend("adb", "adb", "Android platform-tools (adb)", port="none")


def plan_flash(asked: Asked) -> Planned | Refused:
    reason = ("RayHunter is installed over the network from the Orbic card on the Dashboard, "
              "not from the firmware list." if asked.job.profile == "rayhunter" else OWN_FLOW)
    return Refused("Nothing was written. " + reason, "own flow", chip=asked.chip)
