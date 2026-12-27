"""Inventory with simulated receivers and no discovery."""

import json
import sys

from tests.workspace.panel_shell import respond
from tests.workspace.test_positioning import READ, station


def answer(desk, request):
    if "tell" in request:
        return sum(guard.call_count for guard in desk.guards)
    if request["path"] == "/api/work/invoke":
        event = json.loads(request["body"])
        if event["id"] != READ:
            return dict(status=409, contentType="application/json",
                        body=json.dumps(dict(refused=True, code="unavailable", error="No live data.")))
    return respond(desk.client, request)


if __name__ == "__main__":
    with station() as desk:
        for line in sys.stdin:
            print(json.dumps(answer(desk, json.loads(line))), flush=True)
