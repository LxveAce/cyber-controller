"""Exercise inventory through the desktop session without opening any ports."""

import json
import sys
from contextlib import ExitStack, contextmanager, redirect_stderr
from io import StringIO
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, patch

from src.core.device_manager import DeviceManager
from src.core.drive.board_feed import build
from src.core.observe.bridge import typed
from src.core.observe.feed import Heard, Link
from src.core.port_arbitration import PortArbiter
from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.ui.web.app import create_app
from tests.workspace.test_dispatch import (
    COMMANDS,
    HOME,
    INVOKE,
    OfflineField,
    bootstrap,
    sign_in,
)

QUERY = "/api/work/query"
BOARDS = "/api/work/boards"

OWNERS = "inventory.owners"
CAPTURE = "inventory.passiveSelection"


@contextmanager
def desktop(ports=("USB-1", "USB-2")):
    with ExitStack() as stack:
        blocked = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            "socket.socket.connect", "subprocess.Popen", "serial.Serial.open",
            "src.core.device_manager.DeviceManager.scan_ports",
            "src.core.device_manager.DeviceManager.open_connection",
            "src.core.device_manager.DeviceManager.send_text",
            "src.core.device_manager.DeviceManager.send_bytes",
        )]
        stack.enter_context(patch("src.security.win_acl._run_icacls", return_value=False))
        manager = DeviceManager(arbiter=PortArbiter())
        pool = MagicMock()
        ingestor = TargetIngestor(pool, devices=manager)
        stack.callback(ingestor.close)
        for n, port in enumerate(ports):
            device = Device(port, firmware=f"reader-{n + 1}", serial_number=f"private-{n}")
            link = MagicMock(port=port, is_connected=True, authenticated_at=1.0)
            link.write.side_effect = AssertionError
            blocked.append(link.write)
            manager.attach_connection(device, link, owner="web")
            ingestor.attach(link, SimpleNamespace(protocol_name=device.firmware))
        flash = MagicMock()
        flash.active_ports.return_value = []
        flash.held_ports.return_value = []
        # Keep the isolated factory's one-time login banner out of test logs.
        with redirect_stderr(StringIO()):
            app, _ = create_app(manager, flash, MagicMock(), pool, desktop_token="one-use",
                                host_shell_loopback=True, field=OfflineField,
                                analyzer_ingestor=ingestor)
        stack.callback(app.extensions["cc_finish_close"])
        stack.callback(app.extensions["cc_begin_close"])
        app.config["WORKSPACE_ENABLED"] = True
        field = app.extensions["cc_field"]
        source = build(field)
        field._services["boards"] = source
        starts = stack.enter_context(patch.object(source, "start", wraps=source.start))
        client, headers = sign_in(app)
        yield SimpleNamespace(client=client, headers=headers, field=field, manager=manager,
                              source=source, starts=starts, flash=flash)
    for operation in blocked:
        operation.assert_not_called()


def invalid_reading(desk, port):
    ingestor = desk.field.ingestor
    event = typed("ap_found", dict(bssid="02:00:00:00:00:01", rssi=1))
    heard = Heard(session=ingestor._ble_sessions[port][0], seq=1, port=port,
                  firmware=ingestor.parser_for(port).protocol_name, link=Link.WIRED, at=0, wall=100)
    ingestor.feed.publish(event, heard, "")
    assert ingestor.feed.idle(5)


def event_for(desk, path=HOME):
    _, boot, _ = bootstrap(desk.client, path)
    snapshot = desk.client.get(COMMANDS).json
    assert not boot["capabilities"].get("fixture")
    assert OWNERS not in snapshot["disabled"]
    return dict(documentId=boot["documentId"], revision=boot["revision"],
                registryRevision=snapshot["revision"], id=OWNERS, request={})


def post(desk, event, **changes):
    return desk.client.post(INVOKE, json=event | changes, headers=desk.headers)


def reorder(desk):
    assert desk.manager.add_connection_owner("USB-2", "terminal")
    with desk.manager._lock:
        desk.manager._devices = dict(reversed(desk.manager._devices.items()))


def test_owner_change_and_reorder_never_switch_the_selected_input():
    with desktop() as desk:
        event = event_for(desk)
        first = post(desk, event).json["result"]["devices"]
        assert [row["port"] for row in first] == ["USB-1", "USB-2"]
        assert "private-" not in json.dumps(first)
        selected = first[1]["id"]
        start = dict(id=CAPTURE, request={"device": selected})
        desk.flash.held_ports.return_value = ["USB-2"]
        assert "release unconfirmed" in post(desk, event, **start).json["error"]
        desk.flash.held_ports.return_value = []
        reorder(desk)
        assert post(desk, event, **start).status_code == 409
        fresh = event_for(desk)
        second = post(desk, fresh).json["result"]["devices"]
        assert second[0]["id"] == selected
        assert second[0]["owners"] == ["Terminal", "Web"]
        denied = post(desk, fresh, **start)
        assert denied.status_code == 409 and "Terminal" in denied.json["error"]
        desk.starts.assert_not_called()


def test_passive_capture_needs_a_selected_board():
    with desktop() as desk:
        missing = post(desk, event_for(desk), id=CAPTURE, request={"device": ""})
        assert missing.status_code == 403
        assert "Select a board in Inventory" in missing.json["error"]
        desk.starts.assert_not_called()


def test_only_current_authorized_input_can_reach_the_observer():
    with desktop() as desk:
        event = event_for(desk)
        device = post(desk, event).json["result"]["devices"][0]["id"]
        start = dict(event, id=CAPTURE, request={"device": device})
        assert desk.client.post(INVOKE, json=start).status_code == 403
        assert post(desk, start, documentId="expired").status_code == 409
        assert post(desk, start, revision=None).status_code == 409
        assert post(desk, start, registryRevision="").status_code == 409
        assert post(desk, start, request={"device": "USB-1"}).status_code == 403
        remote = desk.headers | {"X-Forwarded-For": "192.0.2.1"}
        assert desk.client.post(INVOKE, json=start, headers=remote).status_code != 200
        lease = desk.manager.port_arbiter.reserve("USB-1")
        try:
            assert post(desk, start).status_code == 409
        finally:
            lease.close()
        desk.field._services["boards"] = None
        assert "No registered" in post(desk, start).json["error"]
        desk.field._services["boards"] = desk.source
        desk.starts.assert_not_called()
        result = post(desk, start).json["result"]
        assert result == json.loads(json.dumps(desk.source.status()))
        assert result["ports"] == ["USB-1"] and result["running"]
        assert post(desk, start).status_code == 409
        desk.starts.assert_called_once_with(None, {"ports": ["USB-1"]}, stopped=ANY)
        invalid_reading(desk, "USB-1")
        assert post(desk, event).json["result"]["dropped"] == desk.source.status()["dropped"] == 1


def test_alias_and_lookalike_owner_do_not_grant_access():
    with desktop(("com00751", "USB-2")) as desk:
        event = event_for(desk)
        device = post(desk, event).json["result"]["devices"][0]["id"]
        start = dict(event, id=CAPTURE, request={"device": device})
        desk.flash.active_ports.return_value = ["COM751"]
        assert "Board job" in post(desk, start).json["error"]
        desk.flash.active_ports.return_value = []
        assert desk.manager.add_connection_owner("com00751", "Web")
        desk.manager.close_connection("com00751", owner="web")
        assert post(desk, start).status_code == 409
        desk.starts.assert_not_called()


def test_busy_line_and_stale_parser_never_admit_a_new_observer():
    with desktop() as desk:
        event = event_for(desk)
        device = post(desk, event).json["result"]["devices"][0]["id"]
        start = dict(event, id=CAPTURE, request={"device": device})
        with desk.manager.hold("USB-1", desk.manager.bind("USB-1")):
            assert post(desk, start).status_code == 409
        replace_connection(desk, "USB-1")
        assert post(desk, start).status_code == 403
        fresh = event_for(desk)
        assert event["revision"] != fresh["revision"]
        row = post(desk, fresh).json["result"]["devices"][0]
        assert row["id"] != device and "parser" in row["reason"]
        assert post(desk, fresh, id=CAPTURE, request={"device": row["id"]}).status_code == 409
        desk.starts.assert_not_called()


def test_other_session_loss_is_withheld_and_its_observer_stays_active():
    with desktop() as desk:
        event = event_for(desk)
        device = post(desk, event).json["result"]["devices"][0]["id"]
        read_status = desk.source.status

        def race_after_status():
            observed = read_status()
            if not observed["running"]:
                desk.source.start("other-session", {"ports": ["USB-2"]})
            return observed

        with patch.object(desk.source, "status", side_effect=race_after_status):
            denied = post(desk, event, id=CAPTURE, request={"device": device})
        assert denied.status_code == 409 and b"other-session" not in denied.data
        invalid_reading(desk, "USB-2")
        before = desk.source.status()
        assert before["dropped"] == 1
        report = post(desk, event).json["result"]
        assert report["dropped"] is None and "other-session" not in json.dumps(report)
        assert post(desk, event, id=CAPTURE, request={"device": device}).status_code == 409
        assert desk.source.status() == before
        desk.starts.assert_called_once()


def test_owner_change_during_registration_retracts_only_the_new_observer():
    with desktop() as desk:
        event = event_for(desk)
        device = post(desk, event).json["result"]["devices"][0]["id"]
        ingestor = desk.field.ingestor
        register = ingestor.feed.on
        before = ingestor.feed.handlers()

        def share_line(*args, **kwargs):
            listening = register(*args, **kwargs)
            assert desk.manager.add_connection_owner("USB-1", "terminal")
            return listening

        with patch.object(ingestor.feed, "on", side_effect=share_line):
            denied = post(desk, event, id=CAPTURE, request={"device": device})
        assert denied.status_code == 409
        assert not desk.source.status()["running"]
        assert ingestor.feed.handlers() == before
        assert post(desk, event).json["result"]["devices"][0]["owners"] == ["Terminal", "Web"]


def test_document_command_cannot_select_another_device_or_change_mode():
    with desktop() as desk:
        device = post(desk, event_for(desk)).json["result"]["devices"][1]["id"]
        event = event_for(desk, HOME + "?pane=terminal&device=" + device)
        assert [r["id"] for r in post(desk, event).json["result"]["devices"]] == [device]
        event["id"] = "inventory.passive"
        assert post(desk, event, request=dict(port="USB-2", mode="other")).status_code == 400
        assert post(desk, event, request=dict(port="USB-1", mode="passive")).status_code == 403
        desk.starts.assert_not_called()
        result = post(desk, event, request=dict(port="USB-2", mode="passive")).json["result"]
        assert result["ports"] == ["USB-2"]
        desk.starts.assert_called_once()


def replace_connection(desk, port):
    replacement = MagicMock(port=port, is_connected=True, authenticated_at=2.0)
    replacement.write.side_effect = AssertionError
    desk.manager.attach_connection(Device(port, firmware="replacement"), replacement, owner="web")


def test_replaced_device_invalidates_the_open_terminal_even_with_a_new_parser():
    with desktop() as desk:
        device = post(desk, event_for(desk)).json["result"]["devices"][1]["id"]
        event = event_for(desk, HOME + "?pane=terminal&device=" + device)
        replace_connection(desk, "USB-2")
        link = desk.manager.bind("USB-2").conn
        desk.field.ingestor.attach(link, SimpleNamespace(protocol_name="replacement"))
        assert "USB-2" in desk.source.connected()
        request = dict(port="USB-2", mode="passive")
        refused = post(desk, event, id="inventory.passive", request=request)
        assert refused.status_code == 403
        desk.starts.assert_not_called()


def browser_request(desk, data):
    if data.get("replace"):
        replace_connection(desk, "USB-2")
        return {}
    if data.get("reorder"):
        reorder(desk)
        return {}
    if data.get("status"):
        return dict(starts=desk.starts.call_count, output=desk.source.status())
    if data.get("loss"):
        invalid_reading(desk, "USB-1")
        return desk.source.status()
    path = data["path"]
    assert path in (HOME, COMMANDS, INVOKE, QUERY, BOARDS, "/api/work/describe?page=inventory") or path.startswith("/work/assets/")
    if path in (INVOKE, QUERY):
        response = desk.client.post(path, headers=data["headers"], data=data["body"])
    else:
        response = desk.client.get(path, headers=data["headers"])
    with response:
        return dict(status=response.status_code, contentType=response.content_type,
                    body=response.get_data(as_text=True))


if __name__ == "__main__":
    # Keep the signed-in client in process. Browser requests arrive only over stdio.
    with desktop() as desk:
        for message in sys.stdin:
            print(json.dumps(browser_request(desk, json.loads(message))), flush=True)
