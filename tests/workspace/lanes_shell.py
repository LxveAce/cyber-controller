"""Serve the signed-in Wi-Fi page with a few benign commands of its own, over standard input
and output, for the browser test of how reads, reviews and stops share one page."""

import json
import sys
from collections import Counter
from dataclasses import fields
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from src.ui.web.workspace.kit import bindings
from tests.workspace.test_wire_wifi_survey import desktop

PANELS = "pages/scan/wifi/lanes-panels.js"
PAGE = "pages/scan/wifi/lanes-page.js"
HOSTS = ["browser", "webview", "qtwebengine"]


def command(id, label, menu, classes, *, shortcut=None, roles=("operator", "viewer"),
            schema=None, output="preview"):
    reviewed = classes not in (["READ"], ["STOP"])
    return {
        "id": id, "label": label, "page": "wifi", "menuPath": menu, "shortcut": shortcut,
        "dangerClass": classes, "qualifiers": [], "prerequisites": [], "roles": list(roles),
        "hosts": HOSTS, "context": ["document"], "handler": id, "requestSchema": schema or {},
        "confirmation": "required" if reviewed else "none",
        "outputs": [{"type": output, "redact": []}],
    }


COMMANDS = [
    command("lanes.read", "Read sample", ["Tools", "Lanes", "Read sample"], ["READ"]),
    command("lanes.count", "Count samples", ["Tools", "Lanes", "Count samples"], ["READ"],
            shortcut="Ctrl+G"),
    command("lanes.mark", "Mark sample", ["Run", "Lanes", "Mark sample · WRITES"], ["WRITES"],
            roles=("operator",)),
    command("lanes.halt", "Halt sample", ["Run", "Lanes", "Halt sample"], ["STOP"],
            roles=("operator",)),
    # A read that reaches a board goes as an act with no review.
    command("lanes.probe", "Probe sample", ["Run", "Lanes", "Probe sample"], ["READ"],
            roles=("operator",), schema={"port": "string"}, output="serial-line"),
]
calls = Counter()


def handler(id):
    # Each reply counts the calls the server ran, so the test sees what reached it.
    def run(call):
        calls[id] += 1
        return {"kind": "lanesSample", "id": id, "count": calls[id]}
    return run


class LanesBook(bindings.Catalogue):
    def bind(self, services):
        return {**super().bind(services), **{item["id"]: handler(item["id"]) for item in COMMANDS}}


def bundles(real):
    def module_bundles(root, *args, **kwargs):
        for module, bundle in real(root, *args, **kwargs):
            if module["slug"] == "wifi":
                # The page's own view stays beside the panels only when none is wired.
                module = {**module, "script": PAGE, "extensions": [PANELS],
                          "panels": [{"name": "lanes-a", "title": "Lanes A"},
                                     {"name": "lanes-b", "title": "Lanes B"}]}
                bundle = {**bundle, "commands": [*bundle["commands"], *COMMANDS]}
            yield module, bundle
    return module_bundles


def catalogue(real):
    def build(root, **kwargs):
        book = real(root, **kwargs)
        return LanesBook(**{field.name: getattr(book, field.name) for field in fields(book)})
    return build


def respond(client, request):
    method = client.post if request["method"] == "POST" else client.get
    body = {"data": request["body"]} if request["method"] == "POST" else {}
    with method(request["path"], headers=request["headers"], **body) as response:
        return dict(status=response.status_code, contentType=response.content_type,
                    body=response.get_data(as_text=True))


if __name__ == "__main__":
    with (patch.object(bindings, "module_bundles", bundles(bindings.module_bundles)),
          patch.object(bindings, "catalogue", catalogue(bindings.catalogue)),
          TemporaryDirectory() as folder, desktop(Path(folder)) as page):
        for line in sys.stdin:
            print(json.dumps(respond(page.client, json.loads(line))), flush=True)
