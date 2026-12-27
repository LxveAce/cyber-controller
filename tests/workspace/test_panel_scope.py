import json
import secrets
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from unittest.mock import patch

import pytest

from src.ui.web.workspace.handlers import specimen
from src.ui.web.workspace.kit import bindings, commands, routes
from tests.workspace.test_dispatch import bootstrap, factory, sign_in


@dataclass(frozen=True)
class Empty:
    pass


@contextmanager
def panels(scope="firmware-files"):
    local = commands.Panel("firmware", "specific", "Pane contents", scope=scope)
    shared = commands.Panel("firmware", "shared", "Page contents")

    def read(call, request: Empty) -> Empty:
        return Empty()

    for panel in (local, shared):
        panel.query(panel.name + ".read", label=panel.title, menu=("Tools",),
                    context=("document",))(read)

    collect = commands.collect

    def found(module):
        if module is specimen:
            return (*local.commands, *shared.commands)
        return collect(module)

    with patch.object(commands, "collect", found):
        yield


@contextmanager
def opened():
    with (patch.dict("os.environ", CC_WEB_USER="test", CC_WEB_PASS=secrets.token_urlsafe()),
          panels(), factory() as app):
        app.config["WORKSPACE_ENABLED"] = True
        yield sign_in(app)[0]


def test_scope_and_default_owner():
    with opened() as client:
        for suffix in ("", "?pane=jobs", "?pane=files"):
            _, boot, _ = bootstrap(client, "/work/devices/firmware" + suffix)
            reply = client.get("/api/work/commands", headers={"X-Workspace-Document": boot["documentId"]})
            disabled = reply.json["disabled"]
            assert ("specific.read" in disabled) == (suffix != "?pane=files")
            assert "shared.read" not in disabled
        modules = client.get("/api/work/routes").json["modules"]
        firmware = next(module for module in modules if module["slug"] == "firmware")
        entries = {entry["name"]: entry for entry in firmware["panels"]}
        assert entries["specific"]["scope"] == "firmware-files"
        assert "scope" not in entries["shared"]


def test_foreign_scope():
    with panels("health"), pytest.raises(ValueError, match="scope"):
        bindings.catalogue(routes.ROOT)


if __name__ == "__main__":
    with opened() as client:
        for line in sys.stdin:
            message = json.loads(line)
            message["data"] = message.pop("body")
            response = client.open(**message)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)
