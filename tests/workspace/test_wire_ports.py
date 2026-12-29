"""Use the production workspace and connection routes with simulated USB devices."""

import json
import sys
from contextlib import ExitStack, contextmanager, redirect_stderr
from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.core.device_manager import DeviceManager, PortState
from src.core.port_arbitration import PortArbiter
from src.models.device import Device
from src.ui.web.app import create_app
from tests.workspace.test_dispatch import HOME, INVOKE, OfflineField, sign_in
from tests.workspace.test_wire_fleet import browser_request, event_for, post

SCAN = "inventory.scanPorts"
CONNECT = "inventory.connectPort"
DISCONNECT = "inventory.disconnectPort"


@contextmanager
def desktop():
    with ExitStack() as stack:
        blocked = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            "socket.socket.connect", "serial.Serial.open", "subprocess.Popen",
            "src.core.device_manager.DeviceManager.send_text",
            "src.core.device_manager.DeviceManager.send_bytes",
        )]
        stack.enter_context(patch("src.security.win_acl._run_icacls", return_value=False))
        usb = [SimpleNamespace(device=name, description="USB S3 " + name, vid=0x303A,
                               pid=0x1001, serial_number="private-id")
               for name in ("COM7", "COM8")]
        scan = stack.enter_context(patch("serial.tools.list_ports.comports", return_value=usb))
        manager = DeviceManager(arbiter=PortArbiter())
        manager.add_device(Device("COM9", name="Saved", firmware="demo"))
        flash, audit = MagicMock(), MagicMock()
        flash.held_ports.return_value = []
        flash.active_ports.return_value = ["COM8"]
        flash.is_port_busy.side_effect = lambda port: port in flash.active_ports()
        flash.busy_words.side_effect = lambda port, reason: reason

        def opening(port, baud, owner):
            link = MagicMock(port=port, is_connected=True, authenticated_at=1.0)
            link.write.side_effect = AssertionError
            blocked.append(link.write)
            return manager.attach_connection(manager.get_device(port), link, owner=owner)

        manager.open_connection = MagicMock(side_effect=opening)
        manager.close_connection = MagicMock(wraps=manager.close_connection)
        manager.identify = MagicMock(side_effect=AssertionError)
        with redirect_stderr(StringIO()):
            app, _ = create_app(manager, flash, MagicMock(), MagicMock(), audit=audit,
                                desktop_token="one-use", host_shell_loopback=True,
                                field=OfflineField)
        stack.callback(app.extensions["cc_finish_close"])
        stack.callback(app.extensions["cc_begin_close"])
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        yield SimpleNamespace(client=client, headers=headers, manager=manager, scan=scan,
                              flash=flash, audit=audit)
    for operation in blocked:
        operation.assert_not_called()


def change(desk, event, **changes):
    challenge = post(desk, event, **changes)
    assert challenge.status_code == 428
    headers = desk.headers | {"X-Workspace-Decision": challenge.json["decision"],
                              "X-Workspace-Confirm": "true"}
    return desk.client.post(INVOKE, json=event | changes, headers=headers)


def test_swapping_a_scanned_device_during_confirmation_never_opens_its_replacement():
    with desktop() as desk:
        event = event_for(desk) | dict(id=CONNECT, request={"port": "COM7"})
        challenge = post(desk, event)
        assert challenge.status_code == 428
        desk.scan.return_value[0].serial_number = "replacement"
        headers = desk.headers | {"X-Workspace-Decision": challenge.json["decision"],
                                  "X-Workspace-Confirm": "true"}
        assert desk.client.post(INVOKE, json=event, headers=headers).status_code == 403
        desk.manager.open_connection.assert_not_called()


def test_scan_merges_live_and_registered_devices_and_marks_busy_ports():
    with desktop() as desk:
        event = event_for(desk)
        reply = post(desk, event, id=SCAN)
        assert reply.status_code == 200
        assert b"private-id" not in reply.data
        assert "serial_number" not in json.dumps(reply.json["result"])
        rows = {row["port"]: row for row in reply.json["result"]["devices"]}
        assert set(rows) == {"COM7", "COM8", "COM9"}
        assert rows["COM9"]["firmware"] == "demo"
        assert rows["COM7"]["name"] == rows["COM7"]["description"] == "USB S3 COM7"
        assert rows["COM7"]["board_type"] == "esp32-s3"
        assert (rows["COM7"]["vid"], rows["COM7"]["pid"]) == ("303A", "1001")
        assert rows["COM8"]["busy"] and not rows["COM7"]["busy"]
        # A registered board's row opens its Firmware jobs; an unregistered port's does not.
        assert rows["COM7"]["device"] is None and len(rows["COM9"]["device"]) == 64
        firmware = desk.client.get("/work/devices/firmware?pane=jobs&device="
                                   + rows["COM9"]["device"])
        assert firmware.status_code == 200
        assert desk.client.get("/work/devices/firmware?pane=jobs&device=" + "0" * 64
                               ).status_code == 404
        desk.scan.assert_called_once()
        assert desk.manager.get_device("COM7") is None
        desk.manager.open_connection.assert_not_called()


def test_live_connect_and_disconnect_preserve_settings_activity_and_shared_owners():
    with desktop() as desk:
        event = event_for(desk)
        target = dict(port="COM7")
        with patch("src.ui.web.app.app_settings.load_settings",
                   return_value={"serial": {"default_baud": 57600}}):
            reply = change(desk, event, id=CONNECT, request=target)
        assert reply.status_code == 200
        assert reply.json["result"]["connected"] and reply.json["result"]["probe"] is None
        desk.manager.open_connection.assert_called_once_with("COM7", baud=57600, owner="web")
        desk.manager.identify.assert_not_called()
        # READ uses the current fleet even after registration changed the document revision.
        assert event_for(desk)["revision"] != event["revision"]
        rows = post(desk, event).json["result"]["devices"]
        assert any(row["port"] == "COM7" and row["connected"] for row in rows)
        assert desk.manager.add_connection_owner("COM7", "terminal")
        assert post(desk, event, id=DISCONNECT, request=target).status_code == 409
        result = change(desk, event_for(desk), id=DISCONNECT, request=target).json["result"]
        assert result["status"] == "connected" and result["connected"]
        assert result["ownership"] == "released" and not result["web_owned"]
        desk.manager.close_connection.assert_called_once_with("COM7", owner="web", clear_gate=True)
        actions = [(name, data["port"]) for name, data in
                   (item.args for item in desk.audit.record.call_args_list)
                   if name in ("device_connect", "device_disconnect")]
        assert actions == [("device_connect", "COM7"), ("device_disconnect", "COM7")]


def test_busy_unknown_expired_and_unauthorized_requests_never_open_a_port():
    with desktop() as desk:
        request = {"port": "COM7"}
        event = event_for(desk) | dict(id=CONNECT, request=request)
        assert desk.client.post(INVOKE, json=event).status_code == 403
        assert post(desk, event, documentId="expired").status_code == 409
        assert post(desk, event, revision=None).status_code == 409
        assert post(desk, event, request=dict(request, baud=9600)).status_code == 409
        remote = desk.headers | {"X-Forwarded-For": "192.0.2.1"}
        assert desk.client.post(INVOKE, json=event, headers=remote).status_code == 403
        busy = change(desk, event, request={"port": "COM8"})
        assert busy.status_code == 409 and "busy" in busy.json["error"]
        assert post(desk, event, request={"port": "missing"}).status_code == 400
        assert post(desk, event, id=DISCONNECT, request={"port": "missing"}).status_code == 400
        desk.manager.open_connection.assert_not_called()
        desk.manager.close_connection.assert_not_called()


def test_pane_commands_respect_device_scope_and_use_the_existing_probe_policy():
    with desktop() as desk:
        device = post(desk, event_for(desk)).json["result"]["devices"][0]
        event = event_for(desk, HOME + "?pane=terminal&device=" + device["id"])
        rows = post(desk, event, id="inventory.scan").json["result"]["devices"]
        assert [row["port"] for row in rows] == ["COM9"]
        for action in ("inventory.connect", "inventory.disconnect"):
            assert post(desk, event, id=action, request={"port": "COM7"}).status_code == 403
        desk.manager.listen = MagicMock(return_value=PortState.UNKNOWN)
        desk.manager.identify.side_effect = None
        desk.manager.identify.return_value = None
        target = dict(port="COM9")
        opened = change(desk, event, id="inventory.connect", request=target)
        assert opened.status_code == 200
        assert opened.json["result"]["firmware"] == "demo"
        desk.manager.listen.assert_called_once_with("COM9")
        desk.manager.identify.assert_called_once()
        assert desk.manager.identify.call_args.kwargs["origin"].name == "IDENTIFY_ON_CONNECT"
        desk.manager.open_connection.assert_called_once_with("COM9", baud=115200, owner="web")
        fresh = event_for(desk, HOME + "?pane=terminal")
        closed = change(desk, fresh, id="inventory.disconnect", request=target)
        assert closed.status_code == 200 and not closed.json["result"]["connected"]


def test_lost_connection_still_returns_the_probe_receipt():
    with desktop() as desk:
        desk.manager.listen = MagicMock(return_value=PortState.UNKNOWN)

        def probe(port, **kwargs):
            desk.manager.close_connection(port)
            return SimpleNamespace(sent=1, stale=True, alive=False, identified=False, gated=False,
                                   firmware="", note="", not_sure=False)

        desk.manager.identify.side_effect = probe
        result = change(desk, event_for(desk), id=CONNECT, request={"port": "COM9"}).json["result"]
        assert result["ownership"] == "lost" and not result["connected"]
        assert result["probe"]["sent"] == 1 and result["probe"]["stale"]


if __name__ == "__main__":
    with desktop() as desk, ExitStack() as stack:
        if "owners" in sys.argv:
            desk.manager.add_device(Device("COM10"))
            stack.callback(desk.manager.port_arbiter.reserve("COM10").close)
            desk.manager.open_connection("COM9", 115200, "terminal")
            desk.manager.add_device(Device("COM11"))
            desk.manager.open_connection("COM11", 115200, "web")
            assert desk.manager.add_connection_owner("COM11", "terminal")
        for message in sys.stdin:
            print(json.dumps(browser_request(desk, json.loads(message))), flush=True)


@pytest.mark.parametrize("command", [CONNECT, DISCONNECT])
def test_connecting_and_disconnecting_ask_with_the_safety_warnings_off(command):
    off = {"_disclaimer_ack": True, "safety": {"suppress_all_warnings": True}}
    with desktop() as desk, patch("src.ui.web.app.app_settings.load_settings", return_value=off):
        target = dict(port="COM7")
        if command == DISCONNECT:
            assert change(desk, event_for(desk), id=CONNECT, request=target).status_code == 200
        desk.manager.open_connection.reset_mock()
        challenge = post(desk, event_for(desk), id=command, request=target)
        assert challenge.status_code == 428 and "unasked" not in challenge.json
        desk.manager.open_connection.assert_not_called()
        desk.manager.close_connection.assert_not_called()
