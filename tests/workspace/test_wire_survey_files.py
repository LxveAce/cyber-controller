"""Exercise saved reports through the signed-in desktop and its installed parsers."""

import base64
import json
import re
import sys
from contextlib import ExitStack, contextmanager, redirect_stderr
from dataclasses import asdict
from io import StringIO
from unittest.mock import patch

import pytest

from src.core.toolkit import kalcard_log, noir_survey, stackchan_log
from src.core.wardrive import WIGLE_HEADER
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/reports/drive-report"
COMMAND = "drive-report.importSurvey"
STACK = "StackChan"
NOIR = "Flock Noir"


def survey(source, latitude="12.25", version="1.4"):
    metadata = "model=Claimed,board=Example,release=Test"
    if source == NOIR:
        metadata = (
            "appRelease=Test,model=XIAO ESP32S3 Sense,release=Test,device=FlockNoir,"
            "display=,board=ESP32S3,brand=Seeed,accuracy=HDOPx5mEstimate"
        )
    columns = WIGLE_HEADER.split(",")
    if version == "1.4":
        columns = [c for c in columns if c not in {"Frequency", "RCOIs", "MfgrId"}]
    lines = [f"WigleWifi-{version},{metadata}", ",".join(columns)]
    for radio, channel, lat in [("WIFI", 6, latitude), ("BLE", 0, "1")]:
        freq = "0," if version == "1.6" else ""
        extra = ",0," if version == "1.6" else ""
        lines.append(
            '02:00:00:00:00:12,"private, row",,2025-01-01 01:01:01,'
            f"{channel},{freq}-60,{lat},0,4,2,{extra}{radio}"
        )
    return ("\n".join(lines) + "\n").encode()


def payload(source, data):
    return {"format": source, "content": base64.b64encode(data).decode()}


@contextmanager
def desktop():
    with ExitStack() as stack:
        blocked = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            "socket.socket.connect", "socket.getaddrinfo", "subprocess.Popen",
            "serial.Serial.open", "serial.tools.list_ports.comports",
            "src.core.device_manager.DeviceManager.open_connection",
            "src.core.device_manager.DeviceManager.send_text",
            "src.core.device_manager.DeviceManager.send_bytes",
        )]
        parsers = [
            stack.enter_context(patch.object(module, name, wraps=getattr(module, name)))
            for module, name in (
                (stackchan_log, "preview_stackchan_log"), (noir_survey, "preview_noir_survey"),
            )
        ]
        with redirect_stderr(StringIO()):
            app = stack.enter_context(factory())
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        html, boot, _ = bootstrap(client, PAGE)
        headers["X-Workspace-Document"] = boot["documentId"]
        yield app, client, headers, html, boot, parsers
    for operation in blocked:
        operation.assert_not_called()


@pytest.fixture
def opened():
    with desktop() as (app, client, headers, _, boot, parsers):
        snapshot = client.get(COMMANDS, headers=headers).json
        entry, = (c for c in snapshot["commands"] if c["id"] == COMMAND)
        assert entry["dangerClass"] == ["READ"] and entry["confirmation"] == "none"
        assert COMMAND not in snapshot["disabled"] and "fixture" not in boot["capabilities"]
        event = dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                     registryRevision=snapshot["revision"], request=payload(STACK, survey(STACK)))
        yield app, client, headers, event, parsers


@pytest.mark.parametrize("source,version", [(STACK, "1.4"), (STACK, "1.6"), (NOIR, "1.4")])
def test_only_saved_counts_and_header_claims(opened, source, version):
    _, client, headers, event, _ = opened
    for latitude, missing in [("12.25", 0), ("0", 1)]:
        data = survey(source, latitude, version)
        event["request"] = payload(source, data)
        reply = client.post(INVOKE, headers=headers, json=event)
        assert reply.status_code == 200
        result = reply.json["result"]
        assert result["format"] == source
        preview = result["survey"]
        assert preview["missing_fixes"] == missing
        assert preview["wifi_rows"] == preview["ble_rows"] == 1
        assert preview["version"] == version
        if source == STACK:
            assert preview["source_label"] == STACK and preview["file_model"] == "Claimed"
        for value in (b"private", b"02:00:", b"12.25", b"2025-01-01"):
            assert value not in reply.data

    event["request"] = payload(source, data[:-4])
    reply = client.post(INVOKE, headers=headers, json=event)
    assert reply.status_code == 400 and reply.json["refused"]
    assert "Unfinished" in reply.json["error"] and "result" not in reply.json


def test_unsupported_or_invalid_file_has_no_partial_preview(opened):
    _, client, headers, event, _ = opened
    for data, reason in [
        (payload("KALCARD", survey(STACK)), kalcard_log.check_kalcard_log(b"").reason),
        (payload("other", survey(NOIR)), "Unsupported"),
        (payload(NOIR, survey(STACK)), "metadata"),
        (payload(NOIR, b"iso_utc,uptime_ms,source\n"), "preamble"),
        (payload(STACK, b"\xff"), "UTF-8"),
        (payload(STACK, b"x" * 48001), "48,000"),
        (dict(format=STACK, content="?"), "encoding"),
    ]:
        reply = client.post(INVOKE, headers=headers, json=event | {"request": data})
        assert reply.status_code == 400 and reply.json["refused"]
        assert reason in reply.json["error"] and "result" not in reply.json


def test_denied_and_stale_reads_never_parse(opened):
    app, client, headers, event, parsers = opened
    assert app.test_client().post(INVOKE, json=event).status_code == 401
    assert client.post(INVOKE, json=event).status_code == 403
    for change in (dict(documentId="closed"), dict(revision=event["revision"] + 1),
                   dict(registryRevision="obsolete"), dict(request={"path": "other.csv"})):
        assert client.post(INVOKE, headers=headers, json=event | change).status_code == 409
    remote = client.post(INVOKE, headers=headers, json=event,
                         environ_overrides={"REMOTE_ADDR": "192.0.2.1"})
    assert remote.status_code == 403
    with client.session_transaction() as session:
        session["user"] = "other"
    assert client.post(INVOKE, headers=headers, json=event).status_code == 403
    for parser in parsers:
        parser.assert_not_called()


def browser_session():
    files = {
        "export": survey(STACK, version="1.6"),
        "stack": survey(STACK), "changed": survey(STACK, "0"),
        "noir": survey(NOIR), "missing": survey(NOIR, "0"),
        "partial": survey(NOIR)[:-3],
    }
    expected = {
        name: asdict(noir_survey.preview_noir_survey(data) if name in {"noir", "missing"}
                     else stackchan_log.preview_stackchan_log(data, source_label=STACK))
        for name, data in files.items() if name != "partial"
    }
    with desktop() as (app, client, headers, html, boot, parsers):
        assets = {url: client.get(url).get_data(as_text=True)
                  for url in re.findall(r'"(/work/assets/[^"]+)"', html)}
        print(json.dumps(dict(html=html, assets=assets, page=PAGE,
                              files={k: v.decode() for k, v in files.items()})), flush=True)
        for line in sys.stdin:
            message = json.loads(line)
            assert message["document"] == boot["documentId"]
            if "event" not in message:
                reply = client.get(COMMANDS, headers=headers)
            else:
                event = message["event"]
                assert event["id"] == COMMAND and message["csrf"] == headers["X-CSRF-Token"]
                name = message["file"]
                if message["stale"]:
                    app.extensions["cc_field"].device_manager.get_device("USB-A").connected = False
                before = sum(p.call_count for p in parsers)
                reply = client.post(INVOKE, headers=headers, json=event)
                assert sum(p.call_count for p in parsers) == before + int(not message["stale"])
                if reply.status_code == 200:
                    assert reply.json["result"]["survey"] == expected[name]
            print(json.dumps(dict(status=reply.status_code, json=reply.json)), flush=True)


if __name__ == "__main__":
    browser_session()
