"""Exercise the Nodes document with in-memory gateway reports and no device I/O."""

import json
import sys
from contextlib import ExitStack, contextmanager, redirect_stderr
from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from src.core.device_manager import DeviceManager
from src.core.node_link import NodeLink
from src.core.node_provision import VaultLockedError
from src.core.nodes_controller import NodesController
from src.models.device import Device
from src.protocols.lxvenode import LxveNodeProtocol
from src.ui.web.app import create_app
from tests.workspace.test_dispatch import COMMANDS, INVOKE, OfflineField, bootstrap, sign_in

PAGE = "/work/devices/nodes"
RELAY = "/api/device/relayed-firmware"
COMMAND = "nodes.gateways"


def record(device, target, dropped, age):
    parser = LxveNodeProtocol()
    info = parser.parse_line(f"LXVENODE/1 node target={target}")
    stats = parser.parse_line(f"LXVENODE/1 stats dropped_evt={dropped} dropped_conout=0")
    device.apply_device_info(info.data)
    device.apply_link_state(stats.data)
    device.link_ts -= age


@contextmanager
def desktop():
    with ExitStack() as stack:
        blocked = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            "socket.socket.connect", "socket.socket.connect_ex", "socket.socket.sendto",
            "socket.getaddrinfo", "subprocess.Popen", "serial.Serial.open",
            "serial.tools.list_ports.comports", "src.core.device_manager.DeviceManager.scan_ports",
            "src.core.device_manager.DeviceManager.open_connection",
            "src.core.device_manager.DeviceManager.send_text",
            "src.core.device_manager.DeviceManager.send_bytes",
            "src.core.nodes_controller.NodesController.request_status",
            "src.core.nodes_controller.NodesController.pair",
        )]
        stack.enter_context(patch("src.security.win_acl._run_icacls", return_value=False))
        manager = DeviceManager()
        device = Device("USB-A", name="North relay", firmware="lxvenode",
                        relayed_firmware="esp_at", connected=True)
        record(device, "generic", 7, 90)
        gateway = SimpleNamespace(port=device.port, is_connected=True, simulated=False)
        manager._devices[device.port] = device
        manager._connections[device.port] = gateway
        records = {str(n): dict(label=label, role="host", key="never-return-this")
                   for n, label in [(4, "Hill"), (7, "Creek"), (8, "Ridge")]}
        vault = {"node_keys": records}
        controller = NodesController(manager, vault_getter=lambda: vault)
        for node_id in (4, 7, 8):
            link = MagicMock(spec=NodeLink, port=f"node:{node_id}", node_id=node_id,
                             gateway_port=device.port, is_connected=node_id != 4, verified=True)
            link.uses_gateway.side_effect = lambda other: other is gateway
            controller._links[node_id] = link
            manager._connections[link.port] = link
            blocked.extend([link.write, link.write_bytes, link.begin_status])
        # A different node took the old port. Its ID must not authenticate the stored row.
        manager._connections["node:7"] = MagicMock(spec=NodeLink, node_id=17)
        reads = stack.enter_context(patch.object(controller, "list_rows", wraps=controller.list_rows))
        with redirect_stderr(StringIO()):
            app, _ = create_app(manager, MagicMock(), MagicMock(), MagicMock(),
                                nodes_controller=controller, desktop_token="one-use",
                                host_shell_loopback=True, field=OfflineField)
        stack.callback(app.extensions["cc_finish_close"])
        stack.callback(app.extensions["cc_begin_close"])
        app.config.update(WORKSPACE_ENABLED=True, cc_hub=SimpleNamespace(dm=manager))
        client, headers = sign_in(app)
        yield SimpleNamespace(app=app, client=client, headers=headers, controller=controller,
                              device=device, gateway=gateway, reads=reads)
    for operation in blocked:
        operation.assert_not_called()


def event_for(desk):
    _, boot, _ = bootstrap(desk.client, PAGE)
    snapshot = desk.client.get(COMMANDS).json
    command, = (item for item in snapshot["commands"] if item["id"] == COMMAND)
    assert command["dangerClass"] == ["READ"] and command["confirmation"] == "none"
    assert COMMAND not in snapshot["disabled"] and "fixture" not in boot["capabilities"]
    assert "nodes.status" in snapshot["disabled"] and "nodes.pair" in snapshot["disabled"]
    return dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                registryRevision=snapshot["revision"], request={})


def test_compare_controller_rows_and_generated_relay_reports():
    with desktop() as desk:
        event = event_for(desk)
        for target, dropped, age in [("generic", 7, 90), ("esp_at", 12, 1)]:
            record(desk.device, target, dropped, age)
            before = desk.reads.call_count
            response = desk.client.post(INVOKE, headers=desk.headers, json=event)
            assert response.status_code == 200 and desk.reads.call_count == before + 1
            assert b"never-return-this" not in response.data
            result = response.json["result"]
            assert result["nodes"] == desk.client.get("/api/nodes-status").json
            stale, replaced, live = result["nodes"]["rows"]
            assert stale["attached"] and not stale["connected"] and not stale["verified"]
            assert not replaced["verified"] and live["verified"]
            assert result["attachments"]["node:7"] == {"node_id": 17}
            assert result["attachments"]["node:8"]["gateway_port"] == "USB-A"
            relay, = result["relays"]
            last = relay.pop("last_link")
            assert [relay] == desk.client.get(RELAY).json["relays"]
            assert relay["reported"] == target and relay["relayed_firmware"] == "esp_at"
            assert last["stale"] == (age == 90)
            assert last["dropped_evt"] == dropped and last["dropped_conout"] == 0


def test_locked_unavailable_and_simulated_evidence():
    with desktop() as desk:
        event = event_for(desk)

        def read():
            return desk.client.post(INVOKE, headers=desk.headers, json=event).json["result"]

        with patch.object(desk.controller, "_vault_getter", side_effect=VaultLockedError()):
            result = read()
            assert not result["nodes"]["unlocked"] and not result["nodes"]["rows"]
            assert not result["attachments"] and result["relays"] is None
            desk.reads.assert_not_called()
        desk.gateway.simulated = True
        simulated = read()
        assert simulated["relays"][0]["relayed_firmware"] == ""
        assert simulated["attachments"]["node:8"]["simulated"]
        assert not simulated["attachments"]["node:8"]["verified"]
        desk.app.config["cc_hub"] = None
        partial = read()
        assert partial["nodes"]["rows"] and partial["relays"] is None


def test_same_port_does_not_prove_a_replacement_gateway():
    with desktop() as desk:
        event = event_for(desk)
        manager = desk.app.extensions["cc_field"].device_manager
        manager._connections["USB-A"] = SimpleNamespace(port="USB-A", is_connected=True)
        result = desk.client.post(INVOKE, headers=desk.headers, json=event).json["result"]
        assert result["nodes"]["gateways"] and result["relays"][0]["connected"]
        assert result["attachments"]["node:8"] == {"node_id": 8}
        assert not result["nodes"]["rows"][-1]["verified"]


def test_denied_and_expired_documents_do_not_read_nodes():
    with desktop() as desk:
        event = event_for(desk)
        client = desk.client
        assert desk.app.test_client().post(INVOKE, json=event).status_code == 401
        assert client.post(INVOKE, json=event).status_code == 403
        for change in [dict(revision=True), dict(request={"node_id": 8}), dict(documentId="expired")]:
            assert client.post(INVOKE, headers=desk.headers, json=event | change).status_code == 409
        with client.session_transaction() as session:
            session["user"] = "another"
        assert client.post(INVOKE, headers=desk.headers, json=event).status_code == 403
        desk.reads.assert_not_called()


def browser_request(desk, message):
    if "target" in message:
        record(desk.device, message["target"], message["dropped"], 1)
        desk.gateway.simulated = True
        return {}
    if message.get("expire"):
        for _ in range(4):
            bootstrap(desk.client, PAGE)
        return {}
    path = message["path"]
    assert path in (PAGE, COMMANDS, INVOKE, RELAY) or path.startswith("/work/assets/")
    headers = message["headers"]
    if path == INVOKE:
        event = json.loads(message["body"])
        assert event["id"] in (COMMAND, "nodes.refresh")
        assert headers["x-csrf-token"] == desk.headers["X-CSRF-Token"]
        assert headers["x-workspace-document"] == event["documentId"]
        before = desk.reads.call_count
        response = desk.client.post(INVOKE, headers=headers, data=message["body"])
        assert desk.reads.call_count - before == int(response.status_code == 200)
    else:
        response = desk.client.get(path, headers=headers)
    with response:
        return dict(status=response.status_code, contentType=response.content_type,
                    body=response.get_data(as_text=True))


if __name__ == "__main__":
    with desktop() as session:
        for line in sys.stdin:
            print(json.dumps(browser_request(session, json.loads(line))), flush=True)
