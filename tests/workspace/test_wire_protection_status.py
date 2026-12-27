"""Read identification records through an isolated desktop session."""

import json
import sys
from contextlib import ExitStack, contextmanager, redirect_stderr
from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from src.core.device_manager import DeviceManager
from src.core.port_arbitration import PortArbiter
from src.models.device import Device
from src.security.audit_trail import AuditTrail
from src.ui.web.activity_api import SHOWN
from src.ui.web.app import create_app
from src.ui.web.workspace.kit.providers import _digest
from tests.workspace.test_dispatch import COMMANDS, HOME, INVOKE, OfflineField, bootstrap, sign_in

COMMAND = "inventory.identityHistory"
PANE = HOME + "?pane=identity"


def attach(manager, port, firmware, forced=False):
    device = Device(port, firmware=firmware, firmware_forced=forced, serial_number="private-id")
    link = MagicMock(port=port, is_connected=True, authenticated_at=None,
                     dtr=forced, dtr_taken=None if forced else False)
    link.write.side_effect = AssertionError
    manager.attach_connection(device, link, owner="web")
    return link


@contextmanager
def desktop():
    with ExitStack() as stack:
        blocked = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            "socket.socket.connect", "socket.getaddrinfo", "subprocess.Popen",
            "serial.Serial.open", "serial.tools.list_ports.comports",
            *("src.core.device_manager.DeviceManager." + method for method in (
                "scan_ports", "open_connection", "identify", "unlock_gate", "send_text",
                "send_bytes", "set_firmware", "clear_firmware_choice",
            )),
        )]
        stack.enter_context(patch("src.security.win_acl._run_icacls", return_value=False))
        stack.enter_context(patch("platform.node", return_value="offline"))
        stack.enter_context(patch("socket.gethostname", return_value="offline"))
        manager = DeviceManager(arbiter=PortArbiter())
        blocked.append(attach(manager, "USB-A", "flipper", True).write)
        blocked.append(attach(manager, "USB-B", "bruce").write)
        trail = AuditTrail()
        trail.record("device_identify", dict(port="USB-A", identified=False, gated=False,
                                             banner="private-banner", password="private-text"))
        trail.record("device_firmware_chosen", dict(port="USB-A", from_firmware="bruce",
                                                    to_firmware="flipper"))
        trail.record("device_identify", dict(port="USB-B", identified=True, gated=False))
        trail.record("device_firmware_cleared", dict(port="USB-B", from_firmware="private-name",
                                                     to_firmware="bruce"))
        trail.record("device_identify", dict(port="USB-C", identified=True, gated=True))
        flash = MagicMock()
        flash.active_ports.return_value = flash.held_ports.return_value = []
        with redirect_stderr(StringIO()):
            app, _ = create_app(manager, flash, MagicMock(), MagicMock(), audit=trail,
                                desktop_token="one-use", host_shell_loopback=True,
                                field=OfflineField)
        stack.callback(app.extensions["cc_finish_close"])
        stack.callback(app.extensions["cc_begin_close"])
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        reads = stack.enter_context(patch.object(trail, "tail", wraps=trail.tail))
        yield SimpleNamespace(app=app, client=client, headers=headers, trail=trail,
                              manager=manager, reads=reads)
    for operation in blocked:
        operation.assert_not_called()


def device_id(desk, port):
    return _digest([port, desk.manager.stop_selection(port).generation])


def event(desk, port, path=PANE):
    _, boot, _ = bootstrap(desk.client, path)
    snapshot = desk.client.get(COMMANDS).json
    command, = (c for c in snapshot["commands"] if c["id"] == COMMAND)
    assert command["dangerClass"] == ["READ"] and command["confirmation"] == "none"
    assert "fixture" not in boot["capabilities"] and COMMAND not in snapshot["disabled"]
    return dict(documentId=boot["documentId"], revision=boot["revision"],
                registryRevision=snapshot["revision"], id=COMMAND,
                request={"device": device_id(desk, port)})


def expected(desk, port):
    choice = desk.manager.stop_selection(port)
    records = []
    for entry in reversed(desk.trail.entries):
        if entry.details.get("port") != port:
            continue
        details = entry.details
        if entry.action == "device_identify":
            values = dict(identified=details["identified"], gated=details["gated"])
        else:
            before = details["from_firmware"]
            values = dict(from_firmware=None if before == "private-name" else before,
                          to_firmware=details["to_firmware"])
        records.append(dict(at=entry.timestamp, action=entry.action, **values,
                            withheld=any(str(v).startswith("private-") for v in details.values())))
    return dict(identity=dict(device=device_id(desk, port), port=port,
                              firmware=choice.firmware, forced=choice.forced,
                              state=desk.manager.port_state(port).value,
                              line_request="high" if choice.forced else "low",
                              line_driver="unreadable", line_board="unverified"),
                history=records, activity=dict(kept=True, storage="memory", shown=SHOWN,
                                               full=False, unread=0, not_written=None))


def test_two_port_histories_stay_separate_from_current_proof():
    with desktop() as desk:
        for port, path in (("USB-A", HOME), ("USB-B", PANE)):
            response = desk.client.post(INVOKE, json=event(desk, port, path), headers=desk.headers)
            assert response.status_code == 200
            assert b"private-" not in response.data
            assert response.json["result"] == expected(desk, port)
        assert desk.reads.call_count == 2


def test_log_loss_is_reported_without_attributing_it_to_a_port():
    with desktop() as desk:
        call = event(desk, "USB-A")
        with patch("src.security.audit_trail._MEMORY_ENTRIES", desk.trail.length):
            desk.trail.record("device_identify", {"port": "USB-B", "identified": True})
            result = desk.client.post(INVOKE, json=call, headers=desk.headers).json["result"]
            loss = desk.trail.not_written()
            assert loss["records"] == 1
            assert result["activity"]["full"]
            assert result["activity"]["not_written"] == {
                key: loss[key] for key in ("records", "from", "to")
            }
            assert result["history"] == expected(desk, "USB-A")["history"]


def test_history_needs_a_selected_board():
    with desktop() as desk:
        call = event(desk, "USB-A") | dict(request={"device": ""})
        missing = desk.client.post(INVOKE, json=call, headers=desk.headers)
        assert missing.status_code == 403
        assert "Select a board in Inventory" in missing.json["error"]
        desk.reads.assert_not_called()


def test_refused_before_history_read():
    with desktop() as desk:
        call = event(desk, "USB-A")
        assert desk.app.test_client().post(INVOKE, json=call).status_code == 401
        assert desk.client.post(INVOKE, json=call).status_code == 403
        remote = desk.headers | {"X-Forwarded-For": "192.0.2.1"}
        assert desk.client.post(INVOKE, json=call, headers=remote).status_code == 403
        for changes, status in (
            (dict(revision=call["revision"] + 1), 409),
            (dict(request={"device": "USB-A"}), 403),
            (dict(request={"device": call["request"]["device"], "op": "identify"}), 409),
        ):
            refused = desk.client.post(INVOKE, json=call | changes, headers=desk.headers)
            assert refused.status_code == status
        limited = event(desk, "USB-B", PANE + "&device=" + device_id(desk, "USB-A"))
        assert desk.client.post(INVOKE, json=limited, headers=desk.headers).status_code == 403
        attach(desk.manager, "USB-A", "flipper", True)
        assert desk.client.post(INVOKE, json=call, headers=desk.headers).status_code == 409
        desk.reads.assert_not_called()


def test_change_during_read_discards_the_result():
    with desktop() as desk:
        call = event(desk, "USB-A")
        read = desk.trail.tail

        def change(count):
            records = read(count)
            attach(desk.manager, "USB-A", "bruce")
            return records

        with patch.object(desk.trail, "tail", side_effect=change):
            response = desk.client.post(INVOKE, json=call, headers=desk.headers)
        assert response.status_code == 409 and "result" not in response.json


def browser_request(desk, data):
    if "expected" in data:
        return expected(desk, data["expected"])
    if "replace" in data:
        attach(desk.manager, "USB-A", "bruce")
    if "reads" in data:
        return desk.reads.call_count
    path = data["path"]
    assert path in (HOME, PANE, COMMANDS, INVOKE, "/api/work/query", "/api/work/describe?page=inventory") or path.startswith(
        ("/work/assets/", PANE + "&device="))
    with desk.client.open(path, method=data["method"], headers=data["headers"],
                          data=data["body"]) as response:
        return dict(status=response.status_code, contentType=response.content_type,
                    body=response.get_data(as_text=True))


if __name__ == "__main__":
    with desktop() as desk:
        for line in sys.stdin:
            print(json.dumps(browser_request(desk, json.loads(line))), flush=True)
