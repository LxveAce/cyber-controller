"""Exercise the assembled workspace over stdio, with no listening server."""

import base64
import json
import sys
from contextlib import redirect_stderr
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core.broadcast import BroadcastEngine
from src.core.cross_comm import EventBus, TargetPool
from src.models.target import Target, TargetType
from src.ui.web.workspace.kit.dispatch import Document
from src.ui.web.workspace.kit.providers import FieldDocuments
from tests.workspace.test_dispatch import COMMANDS, HOME, INVOKE, bootstrap
from tests.workspace.test_wire_frames import PAGE, classic, offline


def test_detach_is_local_even_when_the_browser_can_open_a_window():
    with offline() as (client, headers):
        _, boot, _ = bootstrap(client)
        registry = client.get(COMMANDS).json
        assert "detach" not in registry["disabled"]
        event = dict(id="detach", registryRevision=registry["revision"], request={},
                     documentId=boot["documentId"], revision=boot["revision"])
        assert client.post(INVOKE, json=event, headers=headers).status_code == 403


def test_explicit_window_restriction_is_preserved():
    restricted = Document(capabilities={"detach": False})
    # The app binds its document provider when the routes are installed.
    with patch.object(FieldDocuments, "document", return_value=restricted), offline() as (client, _):
        bootstrap(client)
        assert "detach" in client.get(COMMANDS).json["disabled"]


@pytest.mark.parametrize("host", ["webview", "qtwebengine"])
def test_desktop_shells_cannot_host_a_detached_document(host):
    with offline() as (client, _):
        client.application.extensions["cc_workspace_host"] = host
        _, boot, _ = bootstrap(client)
        assert boot["host"] == host
        assert boot["capabilities"].get("detach") is False
        refresh = client.get(COMMANDS, headers={"X-Workspace-Refresh": "1"}).json
        assert refresh["document"]["capabilities"]["detach"] is False
        assert refresh["registry"]["disabled"]["detach"] == "Detach requires a second window."


def respond(client, field, pool, data):
    if data.get("addTarget"):
        pool.add(Target(mac=f"02:00:00:00:00:{pool.count:02x}", target_type=TargetType.AP))
        return {}
    if data.get("viewer"):
        field.local_only = False
        return {}
    if data.get("renew"):
        with client.session_transaction() as session:
            session["csrf"] = "another-test-session"
        return {}
    path = data["path"]
    assert (path == "/api/work/describe?page=inventory" or path.startswith("/work/assets/")
            or path.split("?")[0] in (HOME, PAGE, COMMANDS, INVOKE, "/api/work/query",
                                      "/api/broadcast/intent", "/api/targets/state"))
    with client.open(path, method=data["method"], headers=data["headers"],
                     data=data["body"]) as response:
        return dict(status=response.status_code, contentType=response.content_type,
                    body=response.get_data(as_text=True))


if __name__ == "__main__":
    pool = TargetPool()
    with redirect_stderr(StringIO()), offline(target_pool=pool) as (client, _):
        field = client.application.extensions["cc_field"]
        manager = field.device_manager
        manager.get_device("USB-A").connected = False
        bus = EventBus()
        engine = BroadcastEngine(manager, bus)
        client.application.config["cc_hub"] = SimpleNamespace(dm=manager, bus=bus, broadcast=engine)
        print(json.dumps(base64.b64encode(classic(170)).decode()))
        with patch.object(engine, "dispatch", side_effect=AssertionError) as dispatch:
            for line in sys.stdin:
                print(json.dumps(respond(client, field, pool, json.loads(line))))
            dispatch.assert_not_called()
