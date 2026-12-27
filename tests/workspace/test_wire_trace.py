"""Exercise the installed reader through Flask, including the offline browser transport."""

import json
import sys
from contextlib import ExitStack, contextmanager, redirect_stderr
from dataclasses import asdict
from io import StringIO
from unittest.mock import patch

from src.core.redaction import Known
from src.core.toolkit import serial_trace
from src.ui.web.workspace.kit.providers import FieldDocuments
from tests.workspace.test_dispatch import COMMANDS, HOME, INVOKE, bootstrap, factory, sign_in

COMMAND = "inventory.trace"


@contextmanager
def offline():
    with ExitStack() as stack:
        blocked = [stack.enter_context(patch(target, side_effect=AssertionError(target)))
                   for target in ("socket.socket.connect", "socket.socket.sendto", "subprocess.Popen",
                                  "serial.Serial.open", "src.core.device_manager.DeviceManager.send_text",
                                  "src.core.device_manager.DeviceManager.send_bytes",
                                  "src.core.device_manager.DeviceManager.open_connection")]
        with redirect_stderr(StringIO()):
            app = stack.enter_context(factory())
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        yield client, headers, app.extensions["cc_field"].device_manager
        for action in blocked:
            action.assert_not_called()


def command(client, path=HOME):
    _, boot, _ = bootstrap(client, path)
    snapshot = client.get(COMMANDS).json
    item = next(item for item in snapshot["commands"] if item["id"] == COMMAND)
    assert item["dangerClass"] == ["READ"] and item["confirmation"] == "none"
    assert COMMAND not in snapshot["disabled"]
    assert "fixture" not in boot["capabilities"]
    return dict(id=COMMAND, registryRevision=snapshot["revision"], documentId=boot["documentId"],
                revision=boot["revision"], request=dict(capture="[]", term="", receipt="", selection=0))


def records(reported):
    return [
        serial_trace.Block(1, "serial", "in", "a", 0, b"caf\xc3"),
        serial_trace.Block(2, "serial", "in", "a", 1, b"\xa9 tok"),
        serial_trace.Block(3, "serial", "in", "a", 2, b"en=hidden-value\n"),
        serial_trace.Block(4, "serial", "out", "a", 0, b"info\n"),
        serial_trace.Block(5, "serial", "in", "a", 4, b"\xff\n"),
        serial_trace.Receipt(6, "a", "delivery_uncertain", 5, reported),
    ]


def test_decoded_spans_search_and_scoped_status():
    with offline() as (client, headers, _):
        documents = FieldDocuments(client.application.extensions["cc_field"])
        device = documents.resolve_port("USB-A")
        assert device
        event = command(client, f"{HOME}?device={device}&pane=terminal")

        def read(reported, term="", receipt=""):
            source = records(reported)
            capture = json.dumps([asdict(row) for row in source], default=bytes.hex)
            data = dict(capture=capture, term=term, receipt=receipt, selection=1)
            reply = client.post(INVOKE, json=dict(event, request=data), headers=headers)
            assert reply.status_code == 200
            assert b"hidden-value" not in reply.data and capture.encode() not in reply.data
            result = reply.json["result"]
            assert result["connections"] == [{"port": "USB-A", "connected": True}]
            expected = serial_trace.decode(source, known=Known(ports=("USB-A",)))
            assert result["spans"] == [asdict(span) for span in expected]
            return result

        first = read(2, "CAFÉ")
        assert first["matches"] == [0]
        assert first["spans"][0]["hex"] is None
        assert first["spans"][2]["missing_blocks"] == 1
        assert first["spans"][3]["hex"] is None
        assert read(2, "hidden-value")["matches"] == []
        assert read(2, receipt="host_write_complete")["matches"] == []
        second = read(4, "RECEIPT", "delivery_uncertain")
        assert second["matches"] == [4]
        assert first["spans"][-1]["bytes_reported"] == 2
        assert second["spans"][-1]["bytes_reported"] == 4


@contextmanager
def count_decodes():
    calls = []
    previous = sys.getprofile()

    def count(frame, event, arg):
        if event == "call" and frame.f_code is serial_trace.decode.__code__:
            calls.append(True)

    sys.setprofile(count)
    try:
        yield calls
    finally:
        sys.setprofile(previous)


def test_denied_stale_or_unrecognized_requests_never_decode():
    with offline() as (client, headers, devices):
        event = command(client)
        with count_decodes() as calls:
            assert client.post(INVOKE, json=event).status_code == 403
            remote = headers | {"X-Forwarded-For": "192.0.2.1"}
            view = client.get(COMMANDS, headers=remote).json
            assert not any(item["id"] == COMMAND for item in view["commands"])
            denied = dict(event, registryRevision=view["revision"])
            assert client.post(INVOKE, json=denied, headers=remote).status_code == 403
            for change in [dict(revision=True), dict(registryRevision=None),
                           dict(request=event["request"] | {"line": "info"})]:
                assert client.post(INVOKE, json=event | change, headers=headers).status_code == 409
            documents = FieldDocuments(client.application.extensions["cc_field"])
            scoped = command(client, f"{HOME}?device={documents.resolve_port('USB-A')}&pane=terminal")
            devices.get_device("USB-A").connected = False
            devices._firmware_generation["USB-A"] = 2
            assert client.post(INVOKE, json=scoped, headers=headers).status_code == 403
            assert not calls
            reply = client.post(INVOKE, json=event, headers=headers).json
            assert reply["revision"] != event["revision"]
            assert not any(row["connected"] for row in reply["result"]["connections"])
            assert len(calls) == 1
            with client.session_transaction() as session:
                session["user"] = "other"
            assert client.post(INVOKE, json=event, headers=headers).status_code == 403
            assert len(calls) == 1


def test_invalid_trace_filters_and_oversize_capture_refused_before_decode():
    with offline() as (client, headers, _), count_decodes() as calls:
        event = command(client)
        for change in (dict(receipt="send"), dict(term="x" * 257), dict(capture=" " * 49152 + "[]")):
            request = event["request"] | change
            reply = client.post(INVOKE, json=dict(event, request=request), headers=headers)
            assert reply.status_code == 400 and reply.json["refused"]
        assert not calls


def test_file_data_is_bounded_and_cannot_choose_a_device_or_command():
    with offline() as (client, headers, _):
        event = command(client)
        for capture in ['{"path":"example"}', '[{"line":"info"}]', '[{"data":"","data":"01"}]',
                        '[{"data":"' + "0a" * 1025 + '"}]', '[{"disposition":"unknown"}]']:
            data = event["request"] | {"capture": capture}
            reply = client.post(INVOKE, json=dict(event, request=data), headers=headers)
            assert "error" in reply.json["result"]
            assert capture not in reply.get_data(as_text=True)


if __name__ == "__main__":
    # Keep one real session across browser requests without opening a listening socket.
    with offline() as (client, _, devices):
        for line in sys.stdin:
            message = json.loads(line)
            if message.get("disconnect"):
                devices.get_device("USB-A").connected = False
                print(json.dumps({"disconnected": True}))
                continue
            path = message["path"]
            assert path in (HOME, COMMANDS, INVOKE, "/api/work/query", "/api/work/describe?page=inventory") or path.startswith(
                "/work/assets/")
            with count_decodes() as calls:
                response = client.open(path, method=message["method"], headers=message["headers"],
                                       data=message.get("body"))
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True), decodes=len(calls))))
            response.close()
