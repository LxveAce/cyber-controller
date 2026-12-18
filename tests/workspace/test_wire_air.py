"""Check the aircraft file reader through the signed-in desktop."""

import json
import re
import sys
from base64 import b64encode
from contextlib import ExitStack, contextmanager, redirect_stderr
from dataclasses import asdict
from io import StringIO
from unittest.mock import patch

import pytest

from src.core.field.aircraft import Aircraft
from src.core.toolkit import air_continuity as air
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/scan/aircraft"
COMMAND = "aircraft.continuity"
START = 1767225600


def records(gap, age):
    for offset, seconds in [(0, 0), (gap, age)]:
        stamp = START + offset
        plane = Aircraft.from_json(dict(
            icao="ABC123", callsign="PRIVATE", category="A1", first_seen=START - 1,
            last_seen=stamp - 1, messages=2, position_valid=True,
            pos_time=stamp - 1 - seconds, lat=42.625, lon=-71.125, source="readsb",
        ))
        yield dict(plane.to_json(), receiver_s=stamp)


def saved(rows):
    return "".join(json.dumps(row) + "\n" for row in rows)


def payload(text):
    return {"content": b64encode(text.encode()).decode()}


@contextmanager
def desktop():
    with ExitStack() as stack:
        blocked = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            "socket.socket.connect", "socket.socket.sendto", "socket.getaddrinfo",
            "subprocess.Popen", "serial.Serial.open", "serial.tools.list_ports.comports",
            "src.core.device_manager.DeviceManager.open_connection",
            "src.core.device_manager.DeviceManager.send_text",
            "src.core.device_manager.DeviceManager.send_bytes",
        )]
        engine = stack.enter_context(patch.object(air, "measure_continuity", wraps=air.measure_continuity))
        with redirect_stderr(StringIO()):
            app = stack.enter_context(factory())
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        html, boot, _ = bootstrap(client, PAGE)
        headers["X-Workspace-Document"] = boot["documentId"]
        assert "fixture" not in boot["capabilities"]
        yield app, client, headers, html, boot, engine
    for operation in blocked:
        operation.assert_not_called()


@pytest.fixture
def opened():
    with desktop() as (app, client, headers, _, boot, engine):
        snapshot = client.get(COMMANDS, headers=headers).json
        command, = (c for c in snapshot["commands"] if c["page"] == "aircraft"
                    and c["id"] == COMMAND)
        assert command["dangerClass"] == ["READ"] and command["confirmation"] == "none"
        assert not any(c["id"] == "aircraft.file" for c in snapshot["commands"])
        assert COMMAND not in snapshot["disabled"]
        event = dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                     registryRevision=snapshot["revision"], request=payload(saved(records(180, 75))))
        yield app, client, headers, event, engine


def test_gap_and_position_age_use_the_saved_clock(opened):
    _, client, headers, event, engine = opened
    for count, (gap, age) in enumerate([(120, 59), (180, 75)], 1):
        event["request"] = payload(saved(records(gap, age)))
        response = client.post(INVOKE, json=event, headers=headers)
        assert response.status_code == 200
        assert engine.call_count == count
        report = response.json["result"]["continuity"]
        assert report["time_basis"] == "receiver_s"
        assert len(report["windows"]) == count
        last = report["windows"][-1]
        assert last["positions_aged"] == 1
        assert last["gap_reason"] == ("silence" if gap > 120 else None)
        assert last["gap_before_s"] == (gap if gap > 120 else 0)
        row = report["records"][1]
        assert row["stale"] is (age + 1 > 60)
        assert row["last_seen"] == START + gap - 1
        assert row["pos_time"] == row["last_seen"] - age
        assert report["lost_before_save"] is None
        assert report["withheld"] == ["identifiers", "coordinates"]
        for private in (b"ABC123", b"PRIVATE", b"42.625", b"-71.125"):
            assert private not in response.data


def test_drive_snapshot_has_no_receiver_time_and_sources_stay_separate(opened):
    _, client, headers, event, _ = opened
    rows = list(records(180, 75))
    for row in rows:
        del row["receiver_s"]
    rows.append(dict(rows[0], source="import", position_valid=False, pos_time=None, lat=None, lon=None))
    event["request"] = payload(saved(rows))
    reply = client.post(INVOKE, json=event, headers=headers)
    report = reply.json["result"]["continuity"]
    assert report["time_basis"] == "last_seen"
    assert all(row["receiver_s"] is None for row in report["records"])
    assert report["records"][-1]["stale"] is None
    assert [(span["source"], span["gap_before_s"]) for span in report["windows"]] == [
        ("import", 0), ("readsb", 0), ("readsb", 180)]
    assert report["windows"][1]["start_s"] == START - 1


def test_invalid_files_do_not_measure_a_partial_session(opened):
    _, client, headers, event, engine = opened
    first, second = records(180, 75)
    del second["receiver_s"]
    for text in ("", "\ufeff", "x" * 48001, saved([first, second]), saved([first, None]),
                 saved([first, dict(first, receiver_s=False)]), saved([dict(first, lat=100)]),
                 saved([first]) + '{"receiver_s":10,"receiver_s":30}'):
        reply = client.post(INVOKE, json=event | {"request": payload(text)}, headers=headers)
        assert reply.status_code == 400 and reply.json["refused"]
        assert "result" not in reply.json
    engine.assert_not_called()


def test_denied_and_expired_requests_never_measure(opened):
    app, client, headers, event, engine = opened
    assert app.test_client().post(INVOKE, json=event).status_code == 401
    assert client.post(INVOKE, json=event).status_code == 403
    for change in (dict(documentId="closed"), dict(revision=event["revision"] + 1),
                   dict(registryRevision="old"), dict(request={"path": "file.jsonl"})):
        assert client.post(INVOKE, json=event | change, headers=headers).status_code == 409
    assert client.post(INVOKE, json=event, headers=headers,
                       environ_overrides={"REMOTE_ADDR": "192.0.2.1"}).status_code == 403
    with client.session_transaction() as session:
        session["user"] = "different"
    assert client.post(INVOKE, json=event, headers=headers).status_code == 403
    engine.assert_not_called()


def browser_session():
    measure = air.measure_continuity
    files = {"short": saved(records(30, 0)), "gap": saved(records(180, 75)),
             "bad": saved([next(records(30, 0)), {"icao": "bad"}])}
    with desktop() as (app, client, headers, html, boot, engine):
        assets = {url: client.get(url).get_data(as_text=True)
                  for url in re.findall(r'"(/work/assets/[^"]+)"', html)}
        print(json.dumps(dict(page=PAGE, html=html, assets=assets, files=files)), flush=True)
        for line in sys.stdin:
            message = json.loads(line)
            assert message["document"] == boot["documentId"]
            if "event" in message:
                event = message["event"]
                assert event["id"] == COMMAND and message["csrf"] == headers["X-CSRF-Token"]
                assert event["revision"] == boot["revision"]
                if message["stale"]:
                    app.extensions["cc_field"].device_manager.get_device("USB-A").connected = False
                before = engine.call_count
                reply = client.post(INVOKE, headers=headers, json=event)
                assert engine.call_count == before + int(reply.status_code == 200)
                if reply.status_code == 200:
                    rows = map(json.loads, files[message["file"]].splitlines())
                    expected = measure([
                        air.from_aircraft(Aircraft.from_json(row), source=row["source"],
                                          session="file", receiver_s=row["receiver_s"])
                        for row in rows
                    ], max_gap_s=120, max_report_lag_s=60)
                    assert reply.json["result"]["continuity"]["windows"] == [asdict(w) for w in expected]
            else:
                reply = client.get(COMMANDS, headers=headers)
            print(json.dumps(dict(status=reply.status_code, json=reply.json)), flush=True)


if __name__ == "__main__":
    browser_session()
