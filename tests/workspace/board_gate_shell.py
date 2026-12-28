"""Inventory with simulated boards behind a password prompt, and no discovery."""

import json
import sys

from tests.support.sim_gate import Silent
from tests.test_gate_unlock_form import Booted
from tests.workspace.panel_shell import respond
from tests.workspace.test_board_gate import Echo, station


def tell(desk, event):
    """Do what a hand does at a board, and say what every board was sent."""
    conn = desk.ports["COM7"]
    if event.get("reset"):
        conn.power_on()
    if event.get("unplug"):
        desk.manager.close_connection("COM7")
    return {port: found.written for port, found in desk.ports.items()}


def answer(desk, request):
    if request["path"] == "/api/work/invoke" and not json.loads(
            request["body"])["id"].startswith("boardGate."):
        return dict(status=409, contentType="application/json",
                    body=json.dumps(dict(refused=True, code="unavailable", error="No live data.")))
    return respond(desk.client, request)


if __name__ == "__main__":
    with station() as desk:
        desk.plug("COM7", board=Echo("right one", max_attempts=3, behind=Booted()))
        desk.plug("COM8", board=Silent())
        desk.page()
        for line in sys.stdin:
            request = json.loads(line)
            print(json.dumps(tell(desk, request["tell"]) if "tell" in request
                             else answer(desk, request)), flush=True)
