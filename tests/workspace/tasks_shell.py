"""Drive the signed-in Tasks list with faked background work over standard input."""

import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from src.core.recon.radio import MODES
from src.ui.web.server_lifecycle import TrackedWork
from tests.workspace.bench import workspace_app
from tests.workspace.panel_shell import respond
from tests.workspace.test_dispatch import sign_in


def serve(app):
    client, _ = sign_in(app)
    field = app.extensions["cc_field"]
    sources = app.extensions["cc_workspace_status"]
    recon = app.extensions["cc_recon"]
    state = dict(rows=[], surveys=[], stoppable={}, age=0, partner=False, log="")
    cancelled = []
    sources.work = lambda: [TrackedWork(*row) for row in state["rows"]]
    sources.stoppable = lambda: state["stoppable"]
    sources.log = lambda: (state["log"],)
    field._services["qm_hub"] = SimpleNamespace(
        running=lambda: state["partner"], partner_status=dict, stop=lambda: None,
        stop_partners=lambda: cancelled.append("partner") or {})
    surveys = sources.surveys = Mock(side_effect=lambda: dict(state["surveys"]))
    recon.get = lambda run: (SimpleNamespace(
        id=run, engine="radio", command=MODES[dict(state["surveys"])[run]].command), None)
    recon.cancel = lambda run: cancelled.append(run) or True

    def tell(data):
        state.update(data)
        if "role" in data:
            field.local_only = data["role"] == "operator"
        if "fail" in data:
            surveys.side_effect = (OSError("private") if data["fail"]
                                   else lambda: dict(state["surveys"]))
        return dict(cancelled=cancelled)

    for line in sys.stdin:
        message = json.loads(line)
        if "tell" in message:
            result = tell(message["tell"])
        else:
            result = respond(client, message)
            if message["path"] == "/api/work/status" and state["age"]:
                payload = json.loads(result["body"])
                payload["jobs"]["at"] -= state["age"]
                result["body"] = json.dumps(payload)
        print(json.dumps(result), flush=True)


if __name__ == "__main__":
    with workspace_app(specimen=False, outcomes=False) as application:
        serve(application)
