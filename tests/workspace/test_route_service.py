"""Exercise local helper selection through the authenticated Receivers document."""

import json
import re
import sys
from contextlib import contextmanager, redirect_stderr
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from src.core.hostradio import service
from tests.test_service_workspace import READY, helper
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

HOME = "/work/devices/receivers"
READ = "receivers.service.status"
CHANGE = "receivers.service.session"


def blocked(*args, **kwargs):
    raise AssertionError("Unexpected external operation")


@contextmanager
def desktop():
    with (
        patch("socket.socket.connect", blocked),
        patch("socket.getaddrinfo", blocked),
        patch("subprocess.Popen", blocked),
        patch("serial.Serial.open", blocked),
        patch("serial.tools.list_ports.comports", blocked),
        patch.object(service.wifi_inventory, "wifi_adapters", return_value=[{"interface": "wifi0"}]) as adapters,
        patch.object(service.wifi_sweep.Scanner, "sweep", return_value=[]) as direct,
        redirect_stderr(StringIO()),
        factory() as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        field = app.extensions["cc_field"]
        host = field._services["hostradio"] = service.build(field)
        field.hostradio_helper = helper(READY)
        client, headers = sign_in(app)
        html, boot, _ = bootstrap(client, HOME)
        assert boot["role"] == "operator" and "fixture" not in boot["capabilities"]
        snapshot = client.get(COMMANDS).json

        def event(connect=None):
            return dict(id=READ if connect is None else CHANGE,
                        request={} if connect is None else {"connected": connect},
                        documentId=boot["documentId"], revision=boot["revision"],
                        registryRevision=snapshot["revision"])

        def submit(connect=None, token=None, **changes):
            extra = {"X-Workspace-Decision": token, "X-Workspace-Confirm": "true"} if token else {}
            return client.post(INVOKE, json=event(connect) | changes, headers=headers | extra)

        yield SimpleNamespace(app=app, field=field, client=client, boot=boot, html=html,
                              headers=headers, submit=submit, event=event, direct=direct,
                              peer=field.hostradio_helper, adapters=adapters, host=host)


def test_confirmed_source_controls_the_next_sweep():
    with desktop() as desk:
        assert not desk.submit().json["result"]["radioService"]["connected"]
        for connect in (True, False):
            review = desk.submit(connect)
            assert review.status_code == 428
            assert "future Wi-Fi sweeps" in review.json["consequences"]
            assert (desk.host._backend.helper is desk.peer) != connect
            reply = desk.submit(connect, review.json["decision"])
            assert reply.status_code == 200
            report = reply.json["result"]["radioService"]
            assert report["connected"] is connect
            assert report["version"] == READY["version"] and report["owner"] == "user"
            assert report["operations"] == ["sweep"] and report["missing_permissions"] == []
            assert desk.adapters.call_count == int(not connect)
            result = desk.client.post("/api/hostradio/sweep", headers=desk.headers,
                                      json={"adapter": "wifi0"})
            assert result.status_code == 200 and result.json["ok"]
            assert (result.json["method"] == "local service") is connect
            assert desk.submit(connect, review.json["decision"]).status_code in (403, 409)
        desk.peer.sweep.assert_called_once()
        desk.direct.assert_called_once()


def test_absence_version_operation_permission_and_installation_are_distinct():
    with desktop() as desk:
        for info, state in (
            (None, "absent"),
            (dict(READY, installed=False), "missing"),
            (dict(READY, version="3.1"), "incompatible"),
            (dict(READY, operations=[]), "unsupported"),
            (dict(READY, missing_permissions=["CAP_NET_RAW"]), "denied"),
            (PermissionError("private-path"), "denied"),
        ):
            desk.field.hostradio_helper = helper(info) if info else None
            reply = desk.submit()
            report = reply.json["result"]["radioService"]
            assert "private" not in str(report) and report["state"] == state
            assert not report["connected"] and report["desktop"] == ["adapters", "sweep"]
            assert desk.submit(True).status_code == 409
            assert desk.client.get("/api/hostradio/state?brief=1").json["wifi"]["service"]["mode"] == "direct"
        desk.adapters.assert_not_called()


def test_sign_in_csrf_local_role_schema_and_revision_guard_the_session():
    with desktop() as desk:
        event = desk.event(True)
        assert desk.app.test_client().post(INVOKE, json=event).status_code == 401
        assert desk.client.post(INVOKE, json=event).status_code == 403
        for change in (dict(request={"connected": 1}), dict(request={"connected": True, "owner": "root"}),
                       dict(revision=-1), dict(registryRevision="expired")):
            assert desk.submit(True, **change).status_code == 409
        with patch("src.ui.web.gate_api.state", return_value={"locked": True}):
            assert CHANGE not in {item["id"] for item in desk.client.get(COMMANDS).json["commands"]}
            assert desk.submit(True).status_code == 403
        for command in (desk.event(), event):
            reply = desk.client.post(INVOKE, json=command,
                                     headers=desk.headers | {"X-Forwarded-For": "192.0.2.1"})
            assert reply.status_code == 403
        desk.peer.describe.assert_not_called()
        desk.adapters.assert_not_called()


def test_changed_description_replacement_or_busy_radio_invalidates_review():
    with desktop() as desk:
        token = desk.submit(True).json["decision"]
        desk.peer.describe.return_value = dict(READY, version="1.5")
        assert desk.submit(True, token).status_code == 403
        token = desk.submit(True).json["decision"]
        desk.field.hostradio_helper = helper(desk.peer.describe.return_value)
        assert desk.submit(True, token).status_code == 403
        token = desk.submit(True).json["decision"]
        with patch.object(desk.host, "running", return_value=True):
            assert desk.submit(True, token).status_code == 409
        assert desk.host._backend.helper is None
        desk.adapters.assert_not_called()


def browser_session():
    with desktop() as desk:
        assets = {path: desk.client.get(path).get_data(as_text=True)
                  for path in re.findall(r'"(/work/assets/[^"]+)"', desk.html)}
        print(json.dumps(dict(html=desk.html, assets=assets)), flush=True)
        for line in sys.stdin:
            message = json.loads(line)
            headers = message["headers"]
            assert headers["x-workspace-document"] == desk.boot["documentId"]
            if "event" in message:
                event = message["event"]
                assert headers["x-csrf-token"] == desk.headers["X-CSRF-Token"]
                assert event == desk.event(event["request"].get("connected"))
                if event["id"] == READ and message["refuse"]:
                    headers["X-Forwarded-For"] = "192.0.2.1"
                elif event["id"] == READ:
                    info = message["description"]
                    desk.field.hostradio_helper = helper(info) if info else None
                elif message["refuse"]:
                    desk.field.hostradio_helper.describe.side_effect = PermissionError()
                reply = desk.client.post(INVOKE, json=event, headers=headers)
                if reply.status_code == 200:
                    active = desk.host._backend.helper is not None
                    assert reply.json["result"]["radioService"]["connected"] is active
                desk.adapters.assert_not_called()
            else:
                reply = desk.client.get(COMMANDS, headers=headers)
            print(json.dumps(dict(status=reply.status_code, json=reply.json)), flush=True)


if __name__ == "__main__":
    browser_session()
