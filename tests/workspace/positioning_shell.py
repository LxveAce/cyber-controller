"""Inventory with simulated receivers and no discovery."""

import json
import sys
import time

from tests.workspace.panel_shell import respond
from tests.workspace.test_positioning import CHANGE, READ, attach, station


def answer(desk, request):
    if "tell" in request:
        event = request["tell"]
        if event.get("viewer"):
            desk.field.local_only = False
        if event.get("reserve"):
            desk.lease = desk.manager.port_arbiter.reserve("USB-C")
        if event.get("release"):
            desk.lease.close()
        if event.get("lost"):
            desk.now += 8
        if event.get("recover"):
            for port in ("USB-C", "USB-D"):
                desk.manager.get_connection(port).say(desk.line)
        if event.get("lose_reply"):
            desk.lose_reply = True
        if event.get("rate"):
            desk.rate = True
        return sum(guard.call_count for guard in desk.guards)
    if request["path"] == "/api/work/invoke":
        event = json.loads(request["body"])
        if event["id"] == READ and desk.rate:
            desk.rate = False
            return dict(status=429, contentType="application/json",
                        body=json.dumps(dict(refused=True, error="Read again shortly.")))
        if event["id"] == CHANGE and desk.lose_reply:
            reply = respond(desk.client, request)
            if reply["status"] == 200:
                desk.lose_reply = False
                return dict(status=502, contentType="text/plain", body="")
            return reply
        if event["id"] not in (READ, CHANGE):
            return dict(status=409, contentType="application/json",
                        body=json.dumps(dict(refused=True, code="unavailable", error="No live data.")))
    return respond(desk.client, request)


if __name__ == "__main__":
    with station() as desk:
        from tests.test_position import GGA, sentence

        desk.rate = False
        desk.lose_reply = False
        desk.line = sentence(GGA)
        desk.now = time.monotonic()
        desk.tracker._clock = lambda: desk.now
        attach(desk, "USB-C", "GNSS", "private-dedicated", "lxveos")
        attach(desk, "USB-D", "CP210x")
        for line in sys.stdin:
            print(json.dumps(answer(desk, json.loads(line))), flush=True)
