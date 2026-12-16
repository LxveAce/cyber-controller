"""Exercise the discovered Remote view against an in-memory device registry."""

import json
import sys
from contextlib import ExitStack, contextmanager, redirect_stderr
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from src.core.device_readiness import DeviceStatusFacts, explain_readiness
from src.models.device import Device
from src.ui.web.workspace.handlers import wire_remote
from src.ui.web.workspace.kit import providers
from tests.workspace.test_dispatch import COMMANDS, HOME, INVOKE, bootstrap, factory, sign_in

REMOTE = "/work/devices/remote"
VIEW = "remote.view"
VIEWER = {"X-Forwarded-For": "192.0.2.1"}


class ScopedDocuments(providers.FieldDocuments):
    """The default provider denies Remote. Give only this test host a device allowlist."""

    def visible(self):
        ports = {"USB-A", "USB-B"} if self.role() == "operator" else {"USB-A"}
        return tuple(row["id"] for row in self._devices() if row["port"] in ports)

    def authorize(self, page, refs):
        if page != "remote":
            return super().authorize(page, refs)
        return not refs or (refs.keys() == {"device"} and refs["device"] in self.visible())

    def document(self, user, page, refs):
        document = super().document(user, page, refs)
        if page != "remote" or document is None:
            return document
        return providers.Document(document.revision, objects=self.visible())


@contextmanager
def desktop(*, scoped=True):
    with ExitStack() as stack:
        blocked = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            "socket.socket.connect", "subprocess.Popen", "serial.Serial.open",
            "src.core.device_manager.DeviceManager.open_connection",
            "src.core.device_manager.DeviceManager.send_text",
            "src.core.device_manager.DeviceManager.send_bytes",
        )]
        if scoped:
            stack.enter_context(patch.object(providers, "FieldDocuments", ScopedDocuments))
        with redirect_stderr(StringIO()):
            app = stack.enter_context(factory())
        app.config["WORKSPACE_ENABLED"] = True
        manager = app.extensions["cc_field"].device_manager
        manager._devices = {
            port: Device(port, firmware=label, connected=connected, health=health,
                         serial_number="private-serial", fw_banner="private-banner")
            for port, label, connected, health in (
                ("USB-A", "Reader A", True, "no-reply"),
                ("USB-B", "Reader B", False, "unknown"),
                ("USB-C", "Excluded reader", True, "alive"),
            )
        }
        client, headers = sign_in(app)
        observed = stack.enter_context(patch.object(wire_remote, "explain_readiness",
                                                   wraps=explain_readiness))
        yield SimpleNamespace(client=client, headers=headers, manager=manager, observed=observed,
                              documents=providers.FieldDocuments(app.extensions["cc_field"]))
    for boundary in blocked:
        boundary.assert_not_called()


def event(desk, path=REMOTE, headers=None):
    _, boot, _ = bootstrap(desk.client, path, headers=headers)
    snapshot = desk.client.get(COMMANDS, headers=headers).json
    assert not boot["capabilities"].get("fixture")
    assert VIEW not in snapshot["disabled"]
    return dict(id=VIEW, request={}, documentId=boot["documentId"], revision=boot["revision"],
                registryRevision=snapshot["revision"])


def expected(desk, role):
    ports = ["USB-A", "USB-B"] if role == "operator" else ["USB-A"]
    devices = []
    for port in ports:
        device = desk.manager.get_device(port)
        report = explain_readiness(DeviceStatusFacts(
            connected=device.connected, health=device.health, firmware=device.firmware,
            driver_type=device.driver_type,
        ))
        devices.append(dict(id=desk.documents.resolve_port(port), firmware=device.firmware,
                            connected=device.connected, port=port if role == "operator" else None,
                            readiness=dict(state=report.state.value, label=report.label,
                                           summary=report.summary)))
    return dict(role=role, readOnly=True, devices=devices,
                withheld=[] if role == "operator" else ["port"])


def test_factory_keeps_restricted_routes_separate():
    with desktop(scoped=False) as desk:
        assert desk.client.get(REMOTE).status_code == 200
        assert desk.client.application.test_client().get(REMOTE).status_code == 401
        assert desk.client.application.test_client().get("/remote").status_code == 401
        assert desk.client.get("/remote").status_code == 200
        _, boot, _ = bootstrap(desk.client, HOME)
        snapshot = desk.client.get(COMMANDS).json
        assert VIEW in snapshot["disabled"]
        response = desk.client.post(INVOKE, headers=desk.headers, json=dict(
            id=VIEW, request={}, documentId=boot["documentId"], revision=boot["revision"],
            registryRevision=snapshot["revision"]))
        assert response.status_code == 403
        desk.observed.assert_not_called()


def test_read_only_role_and_authorized_objects_follow_the_current_session():
    with desktop() as desk:
        read = event(desk)
        snapshot = desk.client.get(COMMANDS).json
        for item in snapshot["commands"]:
            if item["handler"] == "remote.send":
                assert item["id"] in snapshot["disabled"]
        operator = desk.client.post(INVOKE, headers=desk.headers, json=read)
        assert operator.json["result"] == expected(desk, "operator")
        assert b"private-" not in operator.data and b"Excluded" not in operator.data
        assert desk.observed.call_count == 2
        viewer = desk.client.post(INVOKE, headers=desk.headers | VIEWER, json=read)
        assert viewer.json["result"] == expected(desk, "viewer")
        assert b"USB-" not in viewer.data and b"Reader B" not in viewer.data
        assert desk.observed.call_count == 3
        commands = desk.client.get(COMMANDS, headers=VIEWER).json["commands"]
        assert [item["id"] for item in commands if item["page"] == "remote"] == [VIEW]


def test_selected_device_cannot_expand_or_survive_a_role_change():
    with desktop() as desk:
        path = REMOTE + "?device=" + desk.documents.resolve_port("USB-B")
        read = event(desk, path)
        result = desk.client.post(INVOKE, headers=desk.headers, json=read).json["result"]
        assert [row["port"] for row in result["devices"]] == ["USB-B"]
        assert desk.observed.call_count == 1
        assert desk.client.get(path, headers=VIEWER).status_code == 404
        denied = desk.client.post(INVOKE, headers=desk.headers | VIEWER, json=read)
        assert denied.status_code == 403
        assert desk.client.get(REMOTE + "?device=" + desk.documents.resolve_port("USB-C")).status_code == 404
        assert desk.observed.call_count == 1


def test_forgery_stale_selection_and_missing_csrf_never_compute_status():
    with desktop() as desk:
        read = event(desk, headers=VIEWER)
        assert desk.client.post(INVOKE, json=read, headers=VIEWER).status_code == 403
        for changes, status in [
            (dict(role="operator"), 409), (dict(request={"role": "operator"}), 409),
            (dict(request={"device": desk.documents.resolve_port("USB-C")}), 409),
            (dict(id="remote.open"), 403),
            (dict(id="remote.read", request={"port": "USB-A", "command": "sample"}), 403),
            (dict(documentId="expired"), 409), (dict(revision=read["revision"] + 1), 409),
        ]:
            reply = desk.client.post(INVOKE, json=read | changes, headers=desk.headers | VIEWER)
            assert reply.status_code == status
        desk.manager._firmware_generation["USB-A"] = 1
        assert desk.client.post(INVOKE, json=read, headers=desk.headers | VIEWER).status_code == 409
        desk.observed.assert_not_called()


def browser(desk, message):
    if message.get("replace"):
        desk.manager._firmware_generation["USB-A"] = 1
        return {}
    if "health" in message:
        desk.manager.get_device("USB-A").health = message["health"]
        return {}
    if "expected" in message:
        return dict(result=expected(desk, message["expected"]), calls=desk.observed.call_count)
    path = message["path"]
    assert path in (REMOTE, COMMANDS, INVOKE) or path.startswith("/work/assets/")
    headers = message["headers"]
    if path == INVOKE:
        response = desk.client.post(path, data=message["body"], headers=headers)
    else:
        response = desk.client.get(path, headers=headers)
    with response:
        return dict(status=response.status_code, contentType=response.content_type,
                    body=response.get_data(as_text=True))


if __name__ == "__main__":
    with desktop() as desk:
        for line in sys.stdin:
            print(json.dumps(browser(desk, json.loads(line))), flush=True)
