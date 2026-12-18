"""Synthetic controller logs through the signed-in desktop and memory journal."""

import base64
import json
import sys
from contextlib import ExitStack, contextmanager, redirect_stderr
from dataclasses import asdict
from io import BytesIO, StringIO
from unittest.mock import MagicMock, patch

import pytest

from src.core.ble_fact_projection import project_addressed
from src.core.ble_history_policy import decide_ble_history_policy
from src.core.device_manager import DeviceManager
from src.core.toolkit.bt_sessions import BtObservation, BtSessions, ControllerTrace
from src.core.toolkit.hci_reader import HciReader
from src.ui.web.app import create_app
from src.ui.web.ble_history_runtime import BleHistoryRuntime
from src.ui.web.workspace.kit.dispatch import OPEN
from tests.test_toolkit_hci_reader import ADDRESS_A, HEADER, classic, le, record
from tests.workspace.test_dispatch import COMMANDS, INVOKE, OfflineField, bootstrap, sign_in

PAGE = "/work/scan/ble"
READ = "ble.readControllerLog"
START = 1_735_689_600


def capture(seconds):
    first = START * 1_000_000 + 1
    packet = le(ADDRESS_A, b"private bytes")
    return (HEADER + record(packet, at=first) +
            record(packet, at=first + seconds * 1_000_000) +
            record(classic([ADDRESS_A]), at=first + 4_000_000, drops=2) +
            record(packet, at=first + 10_000_000, drops=2))


def submit(history, seconds, rssi):
    fact = project_addressed(
        {"mac": "02:00:00:00:00:01", "name": "private name", "rssi": rssi, "type": "public"},
        {"port": "private port", "firmware": "reader", "connection_id": "1"})
    with patch.object(history.sink, "_clock", return_value=START + seconds):
        assert history.sink.submit(fact) == "queued"


@contextmanager
def desktop(mode="memory"):
    with ExitStack() as stack:
        blocked = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            "socket.socket.connect", "socket.getaddrinfo", "subprocess.Popen",
            "serial.Serial.open", "serial.tools.list_ports.comports",
            "src.core.device_manager.DeviceManager.scan_ports",
            "src.core.device_manager.DeviceManager.open_connection",
            "src.core.device_manager.DeviceManager.send_text",
            "src.core.device_manager.DeviceManager.send_bytes",
        )]
        stack.enter_context(patch("src.security.win_acl._run_icacls", return_value=False))
        history = BleHistoryRuntime(decide_ble_history_policy({"ble_history": {"mode": mode}}))
        history.start()
        stack.callback(history.close)
        if mode == "memory":
            submit(history, 0.5, None)
            submit(history, 1.5, 0)
            submit(history, 3, -60)
        with redirect_stderr(StringIO()):
            app, _ = create_app(DeviceManager(), MagicMock(), MagicMock(), MagicMock(),
                                desktop_token="one-use", host_shell_loopback=True,
                                field=OfflineField, ble_history=history)
        stack.callback(app.extensions["cc_finish_close"])
        stack.callback(app.extensions["cc_begin_close"])
        app.config["WORKSPACE_ENABLED"] = True
        app.extensions["cc_workspace_host"] = "qtwebengine"
        client, headers = sign_in(app)
        reader = stack.enter_context(patch(
            "src.ui.web.workspace.handlers.wire_bluetooth.HciReader", wraps=HciReader))
        yield client, headers, history, reader
    for operation in blocked:
        operation.assert_not_called()


def command(client):
    _, boot, _ = bootstrap(client, PAGE)
    snapshot = client.get(COMMANDS).json
    item, = (item for item in snapshot["commands"] if item["id"] == READ)
    assert item["dangerClass"] == ["READ"] and item["confirmation"] == "none"
    assert READ not in snapshot["disabled"] and not boot["capabilities"].get("fixture")
    assert boot["host"] == "qtwebengine"
    return dict(id=READ, documentId=boot["documentId"], revision=boot["revision"],
                registryRevision=snapshot["revision"], request=payload(capture(1)))


def payload(data):
    return dict(content=base64.b64encode(data).decode(), selection=1)


def check_result(data, result):
    source = "log-" + str(result["selection"])
    events = list(HciReader(BytesIO(data), source=source).records())
    trace = ControllerTrace("H4", source, tuple(map(BtObservation, events)))
    expected, = BtSessions.summarize((trace,))

    def wire(row):
        return {k: str(v) if k.endswith("_ns") else v for k, v in asdict(row).items()}

    actual = result["capture"]
    assert actual["events"] == list(map(wire, events))
    assert actual["gaps"] == list(map(wire, expected.gaps))
    assert actual["event_counts"] == expected.event_counts
    for row, interval in zip(actual["intervals"], expected.intervals, strict=True):
        assert row == dict(wire(interval), reports=row["reports"])
    assert "packet contents" in result["withheld"]
    assert not any(value in json.dumps(result) for value in ("private", "02:00:00:", "a1b2c3d4"))


def test_time_join_preserves_loss_precision_and_missing_signal():
    with desktop() as (client, headers, history, reader):
        event = command(client)
        for seconds in (1, 2):
            data = capture(seconds)
            response = client.post(INVOKE, headers=headers, json=dict(event, request=payload(data)))
            assert response.status_code == 200, response.json
            result = response.json["result"]
            check_result(data, result)
            assert reader.call_count == seconds
            timeline = result["capture"]
            assert [(g["reason"], g["missing_records"]) for g in timeline["gaps"]] == [
                ("dropped", 2), ("unobserved", 0)]
            assert [row["reports"] for row in timeline["intervals"]] == [seconds, 0, 0]
            assert [row["rssi"] for row in result["history"]["rows"]] == [None, 0, -60]
            assert result["history"]["status"] == history.status()


def test_join_reads_beyond_first_page():
    with desktop() as (client, headers, history, reader):
        for _ in range(255):
            submit(history, 0.5, -65)
        result = client.post(INVOKE, headers=headers, json=command(client)).json["result"]
        assert result["history"]["state"] == "available"
        assert result["capture"]["intervals"][0]["reports"] == 256
        assert reader.call_count == 1


@pytest.mark.parametrize("mode,state", [("disabled", "disabled"), ("invalid", "unavailable")])
def test_no_history_is_unknown(mode, state):
    with desktop(mode) as (client, headers, _, _):
        result = client.post(INVOKE, headers=headers, json=command(client)).json["result"]
        assert result["history"]["state"] == state
        assert result["capture"]["intervals"][0]["reports"] is None


def test_denied_and_stale_requests_do_not_reach_reader():
    with desktop() as (client, headers, _, reader):
        event = command(client)
        assert client.application.test_client().post(INVOKE, json=event).status_code == 401
        assert client.post(INVOKE, json=event).status_code == 403
        for change in (dict(documentId="expired"), dict(revision=None), dict(request={"path": "x"})):
            assert client.post(INVOKE, headers=headers, json=event | change).status_code == 409
        remote = client.post(INVOKE, headers=headers, json=event,
                             environ_overrides={"REMOTE_ADDR": "192.0.2.1"})
        assert remote.status_code == 403
        client.application.extensions["cc_workspace_host"] = "browser"
        assert client.post(INVOKE, headers=headers, json=event).status_code == 403
        reader.assert_not_called()


def test_invalid_input_never_returns_partial_sessions():
    with desktop() as (client, headers, _, _):
        event = command(client)
        for request in (payload(capture(1)[:-1]), payload(b"x" * 48001),
                        payload(b""), dict(content="?", selection=2), payload(capture(6))):
            reply = client.post(INVOKE, headers=headers, json=dict(event, request=request))
            assert reply.status_code == 400 and reply.json["refused"]
            assert "result" not in reply.json


def browser_session():
    with desktop() as (client, headers, _, reader):
        print(json.dumps([payload(capture(n))["content"] for n in (1, 2)]), flush=True)
        for line in sys.stdin:
            request = json.loads(line)
            path = request["path"]
            assert path in (PAGE, COMMANDS, INVOKE) or path.startswith("/work/assets/")
            event = json.loads(request["body"]) if path == INVOKE else None
            if event:
                assert event["id"] in (READ, "ble.liveReports")
                assert request["headers"]["x-csrf-token"] == headers["X-CSRF-Token"]
            if request["expire"]:
                assert event["id"] == READ
                for _ in range(OPEN):
                    bootstrap(client, PAGE)
            before = reader.call_count
            with client.open(path, method=request["method"], headers=request["headers"],
                             data=request["body"]) as reply:
                if event and event["id"] == READ:
                    assert reader.call_count == before + int(not request["expire"])
                    if reply.status_code == 200:
                        check_result(base64.b64decode(event["request"]["content"]), reply.json["result"])
                print(json.dumps(dict(status=reply.status_code, contentType=reply.content_type,
                                      body=reply.get_data(as_text=True))), flush=True)


if __name__ == "__main__":
    browser_session()
