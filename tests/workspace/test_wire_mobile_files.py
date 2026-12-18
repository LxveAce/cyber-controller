"""Signed-in, offline checks for saved mobile survey coverage."""

import base64
import csv
import io
import json
import re
import sys
from contextlib import ExitStack, contextmanager, redirect_stderr
from unittest.mock import patch

import pytest

from src.core.toolkit import phone_survey, uno_survey_csv, uno_survey_json
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in


PAGE = "/work/reports/drive-report"
COMMAND = "drive-report.readMobile"
PHONE, CSV, JSON = "MakerPhone 2 CSV", "UNO Q CSV", "UNO Q JSON"
START = "2026-01-02T10:00:00+00:00"
END = "2026-01-02T10:15:00+00:00"
ADDRESS = "02:00:00:00:AB:01"


def phone(uptime):
    return (
        "uptime_ms,radio,address,address_type,channel,rssi_dbm,family,confidence,name,evidence\n"
        f"{uptime},WiFi,{ADDRESS},0,6,-55,example,1,private,detail\n"
        f",BLE,{ADDRESS},1,0,-60,example,0,private,detail\n"
    )


def uno(source, stamp):
    first = dict(time=START, kind="ble", address=ADDRESS, name="private", lat=None, lon=None, rssi=-71)
    rows = [first, dict(first, time=stamp, lat=0, lon=0),
            dict(first, time=START, lat=23.4567, lon=1)]
    if source == JSON:
        return json.dumps(rows)
    fields = (
        "time kind address name channel frequency signal rssi security lat lon action state interface "
        "bssid monitor_frequency received decoded frames beacons deauth_seen stations sent "
        "probe_responses capture_observed injection_observed note error"
    )
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=fields.split())
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def payload(source, text):
    return {"format": source, "content": base64.b64encode(text.encode()).decode()}


@contextmanager
def desktop():
    with ExitStack() as stack:
        blocked = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            "socket.socket.connect", "socket.socket.sendto", "socket.getaddrinfo", "subprocess.Popen",
            "serial.Serial.open", "serial.tools.list_ports.comports",
            "src.core.device_manager.DeviceManager.open_connection",
            "src.core.device_manager.DeviceManager.send_text",
            "src.core.device_manager.DeviceManager.send_bytes",
        )]
        calls = []

        def trace(reader):
            def run(data, **kwargs):
                calls.append((reader.__name__, data))
                return reader(data, **kwargs)
            return run

        for module, name in ((phone_survey, "read_phone_survey"), (uno_survey_csv, "read_uno_survey_csv"),
                             (uno_survey_json, "read_uno_survey_json")):
            stack.enter_context(patch.object(module, name, trace(getattr(module, name))))
        with redirect_stderr(io.StringIO()):
            app = stack.enter_context(factory())
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        html, boot, _ = bootstrap(client, PAGE)
        headers["X-Workspace-Document"] = boot["documentId"]
        yield app, client, headers, html, boot, calls
    for operation in blocked:
        operation.assert_not_called()


@pytest.fixture
def opened():
    with desktop() as (app, client, headers, _, boot, calls):
        snapshot = client.get(COMMANDS, headers=headers).json
        command, = (item for item in snapshot["commands"] if item["id"] == COMMAND)
        assert command["dangerClass"] == ["READ"] and command["confirmation"] == "none"
        assert COMMAND not in snapshot["disabled"] and "fixture" not in boot["capabilities"]
        event = dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                     registryRevision=snapshot["revision"], request=payload(PHONE, phone(10)))
        yield app, client, headers, event, calls


def expected(source, text):
    if source == PHONE:
        parsed = phone_survey.read_phone_survey(text, recording_ref="synthetic")
        return dict(accepted=parsed.rows, wifi=parsed.wifi_rows, ble=parsed.ble_rows,
                    missing_positions=None, clock_basis=parsed.clock_basis,
                    precision_ms=parsed.precision_ms, missing_uptime=parsed.missing_uptime_rows,
                    uptime_decreases=parsed.uptime_decreases, time_uncertainty=list(parsed.time_uncertainty))
    if source == JSON:
        parsed = uno_survey_json.read_uno_survey_json(text)
        times = [row.time for row in parsed.rows]
    else:
        parsed = uno_survey_csv.read_uno_survey_csv(text)
        times = [row.recorded_at for row in parsed.rows]
    result = dict(accepted=len(parsed.rows), wifi=sum(row.kind == "wifi" for row in parsed.rows),
                  ble=sum(row.kind == "ble" for row in parsed.rows),
                  missing_positions=sum(row.position is None for row in parsed.rows),
                  clock_basis=parsed.time_basis,
                  earliest=min(times).isoformat() if times else None,
                  latest=max(times).isoformat() if times else None)
    if source == CSV:
        result["rejected"] = parsed.rejected
    return result


@pytest.mark.parametrize("source,text", [
    (PHONE, phone("")), (PHONE, phone(0)), (PHONE, phone(55).replace("\n,BLE", "\n5,BLE")),
    (CSV, uno(CSV, END)), (CSV, uno(CSV, "")), (CSV, uno(CSV, "").replace(START, "")),
    (JSON, uno(JSON, END)), (JSON, uno(JSON, START)),
])
def test_coverage_matches_the_reader(opened, source, text):
    _, client, headers, event, calls = opened
    summary = expected(source, text)
    calls.clear()
    reply = client.post(INVOKE, headers=headers, json=event | {"request": payload(source, text)})
    assert reply.status_code == 200
    assert reply.json["result"] == {"format": source, "mobileSurvey": summary}
    assert len(calls) == 1 and calls[0][1] == text.encode()
    assert all(value not in reply.text for value in (ADDRESS, "private", "23.4567", "detail", "recording_ref"))


def test_refusal_never_returns_observations(opened):
    _, client, headers, event, calls = opened
    for data in (payload("other", phone(1)), payload(PHONE, "x" * 48001),
                 dict(format=CSV, content="invalid!")):
        assert client.post(INVOKE, headers=headers, json=event | {"request": data}).status_code == 400
    assert not calls
    for data in (payload(PHONE, phone("bad")), payload(CSV, phone(1)),
                 payload(JSON, uno(JSON, None)), payload(JSON, uno(JSON, END).replace("23.4567", "null"))):
        reply = client.post(INVOKE, headers=headers, json=event | {"request": data})
        assert reply.status_code == 400 and reply.json["refused"] and "result" not in reply.json
        assert ADDRESS not in reply.text and "private" not in reply.text


def test_authorization_and_freshness_precede_parsing(opened):
    app, client, headers, event, calls = opened
    assert app.test_client().post(INVOKE, json=event).status_code == 401
    assert client.post(INVOKE, json=event).status_code == 403
    assert client.post(INVOKE, headers=headers, json=event,
                       environ_overrides={"REMOTE_ADDR": "192.0.2.1"}).status_code == 403
    for changes in (dict(revision=event["revision"] + 1), dict(registryRevision="expired"),
                    dict(documentId="closed"), dict(request={"path": "mobile.csv"})):
        assert client.post(INVOKE, headers=headers, json=event | changes).status_code == 409
    with client.session_transaction() as session:
        session["user"] = "different"
    assert client.post(INVOKE, headers=headers, json=event).status_code == 403
    assert not calls


def browser_session():
    files = {
        "phone": phone(5000), "unknown": phone(""), "csv": uno(CSV, END),
        "missing": uno(CSV, ""), "batch": uno(JSON, START), "later": uno(JSON, END),
        "invalid": uno(JSON, None),
    }
    with desktop() as (app, client, headers, html, boot, calls):
        assets = {url: client.get(url).get_data(as_text=True)
                  for url in re.findall(r'"(/work/assets/[^"]+)"', html)}
        print(json.dumps(dict(page=PAGE, html=html, assets=assets, files=files)), flush=True)
        for line in sys.stdin:
            message = json.loads(line)
            assert message["document"] == boot["documentId"]
            if "event" not in message:
                reply = client.get(COMMANDS, headers=headers)
            else:
                event = message["event"]
                assert event["id"] == COMMAND and message["csrf"] == headers["X-CSRF-Token"]
                source = event["request"]["format"]
                text = files[message["file"]]
                assert event["request"] == payload(source, text)
                if message["stale"]:
                    app.extensions["cc_field"].device_manager.get_device("USB-A").connected = False
                calls.clear()
                reply = client.post(INVOKE, headers=headers, json=event)
                assert len(calls) == (0 if message["stale"] else 1)
                if reply.status_code == 200:
                    assert reply.json["result"] == {"format": source, "mobileSurvey": expected(source, text)}
            print(json.dumps(dict(status=reply.status_code, json=reply.json)), flush=True)


if __name__ == "__main__":
    browser_session()
