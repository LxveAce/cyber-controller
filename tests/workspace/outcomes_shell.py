"""Serve the signed-in shell over stdio. A held act must not block reads of its record."""

import json
import sys
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from werkzeug.exceptions import Conflict

from src.ui.web.workspace.kit import bindings, commands, envelope
from tests.workspace import lanes_shell as lanes
from tests.workspace.bench import workspace_app
from tests.workspace.test_dispatch import sign_in

release = threading.Event()
output = threading.Lock()
bind = bindings.Catalogue.bind


def sample(call):
    match call.command["id"]:
        case "lanes.wait":
            if not release.wait(30):
                raise TimeoutError("Sample was not released.")
        case "lanes.refuse":
            raise Conflict("Sample is busy.")
        case "lanes.error":
            raise RuntimeError("Sample failed.")
    return {"kind": "sample", "id": call.command["id"]}


def recorded(book, services):
    extra = {item["id"]: sample for item in lanes.COMMANDS}
    return {**bind(book, services), **envelope.wrap_all(extra, services.outcomes, commands.lane_of)}


def answer(client, message):
    try:
        if message.get("release"):
            release.set()
            result = {}
        else:
            result = lanes.respond(client, message)
    except Exception:
        traceback.print_exc()
        result = {"error": "Fixture request failed."}
    with output:
        print(json.dumps([message["number"], result]), flush=True)


if __name__ == "__main__":
    for name in ("wait", "refuse", "error"):
        label = "Sample " + name
        lanes.COMMANDS.append(lanes.command("lanes." + name, label, ["Run", "Samples", label],
                                          ["READ"], schema={"port": "string"}, output="serial-line"))
    with (patch.object(bindings, "module_bundles", lanes.bundles(bindings.module_bundles)),
          patch.object(bindings.Catalogue, "bind", recorded),
          workspace_app() as app, ThreadPoolExecutor() as pool):
        client, _ = sign_in(app)
        for line in sys.stdin:
            pool.submit(answer, client, json.loads(line))
        release.set()
