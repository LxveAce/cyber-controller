"""Serve the signed-in Broadcast page, with its described specimen panel, over standard input
and output.

The app is the real one with the simulated serial board of the broadcast tests on COM7: every
line a board is sent lands in its own list, and nothing reaches a port or a radio. The
specimen commands have their fixture gate lifted, as bench.workspace_app does, so the app's
own registry, description and invoke route serve them. With `--second` the page has the
described panel of second_panel.py beside it.
"""

import copy
import dataclasses
import json
import sys
import time
from unittest.mock import patch

import pytest

from src.config import settings as app_settings
from src.ui.web.workspace.kit import bindings, envelope, routes
from tests.workspace import bench, second_panel
from tests.workspace.test_wire_broadcast_send import Boards


def respond(client, request):
    method = client.post if request["method"] == "POST" else client.get
    body = {"data": request["body"]} if request["method"] == "POST" else {}
    with method(request["path"], headers=request["headers"], **body) as response:
        return dict(status=response.status_code, contentType=response.content_type,
                    body=response.get_data(as_text=True))


def with_second(module):
    found = bench._open_specimen(module)
    if module.__name__.endswith(".specimen"):
        found += bench.COLLECT(second_panel)
    return found


def serve(collect, told=None):
    mount = routes.mount
    record = envelope.Outcomes(time.time)

    def mounted(app, *, services, **kwargs):
        mount(app, services=dataclasses.replace(services, outcomes=record), **kwargs)

    settings = copy.deepcopy(app_settings.DEFAULTS)
    settings["safety"] = {**settings["safety"], "confirm_dangerous": True,
                          "suppress_all_warnings": False}
    apps = []
    with (pytest.MonkeyPatch.context() as changes,
          patch.object(routes, "mount", mounted),
          patch.object(bindings.commands, "collect", collect)):
        changes.setattr(app_settings, "load_settings", lambda: copy.deepcopy(settings))
        rig = Boards(changes, apps)
        try:
            rig.board("COM7")
            rig.start()
            for line in sys.stdin:
                request = json.loads(line)
                answer = told(rig, request["tell"]) if "tell" in request else respond(rig.client, request)
                print(json.dumps(answer), flush=True)
        finally:
            if rig.hub is not None:
                rig.hub.close()
            for app in apps:
                app.extensions["cc_begin_close"]()
            for app in apps:
                app.extensions["cc_finish_close"]()


if __name__ == "__main__":
    serve(with_second if "--second" in sys.argv[1:] else bench._open_specimen)
