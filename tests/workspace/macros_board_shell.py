"""The Macros page with two simulated boards, over standard input and output."""

import copy
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from src.config import settings as app_settings
from tests.workspace.panel_shell import respond
from tests.workspace.test_macros_play import two_boards

START = {
    "survey": dict(name="Survey", commands=("scanap", "settings -r", "attack -t deauth")),
    "quiet": dict(name="Quiet", commands=("scanap",)),
    "join": dict(name="Join lab", commands=("ssid -a -n {{NAME}}", "select -a {{SECRET_1}}")),
    "long": dict(name="Long", commands=("scanap", "info", "stopscan"), delays=(0, 60000, 0)),
}


def tell(rig, event):
    for port, line in event.get("type", []):
        assert rig.bench.send("terminal.line", port=port, command=line).state == "done"
    for stem, fields in event.get("put", {}).items():
        rig.put(*fields.pop("commands"), stem=stem, **fields)
    return {"COM7": rig.com7.wire, "COM8": rig.com8.wire}


if __name__ == "__main__":
    state = copy.deepcopy(app_settings.DEFAULTS)
    state["_disclaimer_ack"] = True
    with TemporaryDirectory() as root, pytest.MonkeyPatch.context() as changes:
        changes.setenv("CC_GATE_CONFIG", root + "/gate.json")
        changes.setenv("CC_WEB_USER", "admin")
        changes.setenv("CC_WEB_PASS", "test-pass-123")
        changes.setattr(app_settings, "load_settings", lambda: copy.deepcopy(state))
        with two_boards(changes, Path(root)) as rig:
            tell(rig, {"put": copy.deepcopy(START)})
            for line in sys.stdin:
                request = json.loads(line)
                if request.get("headers", {}).get("origin") == "https://workspace.invalid":
                    request["headers"]["origin"] = "http://localhost"
                print(json.dumps(tell(rig, request["tell"]) if "tell" in request
                                 else respond(rig.client, request)), flush=True)
