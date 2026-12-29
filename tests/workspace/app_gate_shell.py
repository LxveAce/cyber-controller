"""Settings, Access over a made-up gate, vault and stick, with an owner at the older page."""

import json
import sys
import tempfile
from pathlib import Path

import pytest

from src.security import access_gate
from src.security import physical_key as pk
from src.ui.web.workspace.handlers import app_gate
from tests.support.gate_home import GateHome
from tests.workspace.bench import workspace_app
from tests.workspace.panel_shell import respond
from tests.workspace.test_app_gate import Desk


def tell(desk, event, changes):
    """What a hand does beside the page. The answer is what the gate holds, with no secret."""
    if "stick" in event:
        drives = [desk.home.stick] if event["stick"] else []
        changes.setattr(pk, "list_removable_drives", lambda: drives)
    if "password" in event:
        desk.route("password", new=event["password"], current=event.get("current", ""))
    if "policy" in event:
        desk.route("policy", policy=event["policy"], current=event["current"])
    if "attempts" in event:
        changes.setattr(pk, "_LOCKOUT_AFTER", event["attempts"])
    if "later" in event:
        now = pk._now() + event["later"]
        changes.setattr(pk, "_now", lambda: now)
    if "review" in event:
        changes.setattr(app_gate, "_after", lambda *_, **__: event["review"])
    if "start" in event:
        desk.start(event["start"])
    if "code" in event:
        desk.password = event["code"]
        desk.make_code()
        return desk.code
    gate = access_gate.gate_state()
    return {name: gate[name] for name in ("state", "policy", "has_password", "has_key", "key_id")}


if __name__ == "__main__":
    with (tempfile.TemporaryDirectory() as root, pytest.MonkeyPatch.context() as changes,
          workspace_app(specimen=False) as app):
        changes.setattr(access_gate, "_CURRENT_VAULT", None)
        changes.setattr(access_gate, "_UNLOCKED_WITH_RECOVERY", False)
        desk = Desk(app, GateHome.make(Path(root), changes), changes)
        for line in sys.stdin:
            request = json.loads(line)
            print(json.dumps(tell(desk, request["tell"], changes) if "tell" in request
                             else respond(desk.client, request)), flush=True)
