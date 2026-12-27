import json
import re
import sys
from contextlib import contextmanager, redirect_stderr
from dataclasses import asdict
from datetime import datetime, timezone
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core import health_monitor
from src.core.toolkit.dragon_clock import SavedDragonReply, review_dragon_clock
from src.core.toolkit.noir_health import review_noir_health
from tests.workspace.test_dispatch import COMMANDS, HOME, INVOKE, bootstrap, factory, sign_in

COMMAND = "inventory.vitals"
NOW = datetime.fromtimestamp(1_700_000_100, timezone.utc)
EMPTY = dict(connection="", clock="", clockTime="", peripheral="", peripheralTime="", firmware="")


@contextmanager
def offline():
    def blocked(*args, **kwargs):
        pytest.fail("Unexpected hardware, network or process access")

    usage = SimpleNamespace(percent=25, used=2**30, total=2**32)
    with (
        patch("socket.socket.connect", blocked),
        patch("socket.getaddrinfo", blocked),
        patch("subprocess.Popen", blocked),
        patch("serial.Serial.open", blocked),
        patch("serial.tools.list_ports.comports", blocked),
        # Patch only what the page reads: a running CPU sampler keeps the real cpu_percent,
        # which blocks; a mocked one returns at once and the sampler spins.
        patch.object(health_monitor.psutil, "virtual_memory", return_value=usage),
        patch.object(health_monitor.psutil, "disk_usage", return_value=usage),
        patch.object(health_monitor.psutil, "sensors_battery", return_value=None),
        patch.object(health_monitor, "_cpu_sample", return_value=(12.5, True)) as samples,
        patch.object(health_monitor, "datetime") as clock,
        factory() as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        clock.now.return_value = NOW
        tracker = app.extensions["cc_field"].gps_tracker
        with patch.object(tracker, "snapshot", return_value={
            "has_fix": False, "stale": True, "age_s": 95, "lat": 1, "lon": 2,
        }):
            client, headers = sign_in(app)
            yield app, client, headers, samples


def event_for(client, boot):
    snapshot = client.get(COMMANDS).get_json()
    command, = (item for item in snapshot["commands"] if item["id"] == COMMAND)
    assert command["dangerClass"] == ["READ"] and command["confirmation"] == "none"
    assert COMMAND not in snapshot["disabled"]
    assert "fixture" not in boot["capabilities"]
    return dict(id=COMMAND, registryRevision=snapshot["revision"],
                documentId=boot["documentId"], revision=boot["revision"], request=EMPTY)


def test_refuse_before_sampling():
    with offline() as (app, client, headers, samples):
        _, boot, _ = bootstrap(client)
        event = event_for(client, boot)
        assert app.test_client().post(INVOKE, json=event).status_code == 401
        assert client.post(INVOKE, json=event).status_code == 403
        for change in (dict(documentId="expired"), dict(revision=True),
                       dict(request=EMPTY | {"path": "other"})):
            assert client.post(INVOKE, headers=headers, json=event | change).status_code == 409
        with client.session_transaction() as session:
            session["user"] = "another"
        assert client.post(INVOKE, json=event, headers=headers).status_code == 403
        samples.assert_not_called()


def test_board_change_keeps_system_read_available():
    with offline() as (app, client, headers, samples):
        _, boot, _ = bootstrap(client)
        event = event_for(client, boot)
        app.extensions["cc_field"].device_manager.get_device("USB-A").connected = False
        assert client.get(COMMANDS).json["revision"] != event["registryRevision"]
        reply = client.post(INVOKE, headers=headers, json=event)
        assert reply.status_code == 200
        assert reply.json["revision"] != event["revision"]
        samples.assert_called_once()


def test_system_only_and_undated_replies():
    with offline() as (_, client, headers, samples):
        _, boot, _ = bootstrap(client, HOME + "?pane=health")
        event = event_for(client, boot)
        result = client.post(INVOKE, headers=headers, json=event).json["result"]
        assert result["system"] == client.get("/api/system-health").json
        assert result["system"]["gps"] == {"has_fix": False, "age_s": 95, "stale": True}
        assert result["clock"] is result["peripheral"] is None

        request = EMPTY | dict(
            connection="a", clock="CLOCK_HARDWARE detected=1 valid=0 epoch=0",
            peripheral='{"exclusiveModes":true,"version":"0.6.0","sd":false}\n',
        )
        response = client.post(INVOKE, headers=headers, json=event | {"request": request})
        result = response.json["result"]
        for name in ("clock", "peripheral"):
            assert result[name]["age_ms"] is None and result[name]["freshness"] == "unknown"
        assert result["clock"]["readings"][0]["matches_host"] is None
        assert samples.call_count == 3


def test_independent_capture_times_and_partial_reports():
    with offline() as (_, client, headers, _samples):
        _, boot, _ = bootstrap(client)
        event = event_for(client, boot)
        request = EMPTY | dict(
            connection="first", clock="CLOCK_STATUS rtc=1 valid=1 epoch=1700000000 offset=0",
            clockTime=datetime.fromtimestamp(1_700_000_000, timezone.utc).isoformat(),
            peripheralTime=NOW.isoformat(),
            peripheral='{"version":"0.6.0","exclusiveModes":true,"sd":true,"extra":"private"}\n',
        )
        reply = client.post(INVOKE, headers=headers, json=event | {"request": request})
        result = reply.json["result"]
        assert result["clock"]["freshness"] == "stale"
        assert result["clock"]["readings"][0]["matches_host"] is True
        assert result["peripheral"]["age_ms"] == 0
        assert result["peripheral"]["freshness"] == "fresh"
        assert result["peripheral"]["unknown_fields"] == [["other", 1]]
        assert b"private" not in reply.data
        request["peripheral"] = request["peripheral"].rstrip()
        partial = client.post(INVOKE, headers=headers, json=event | {"request": request})
        assert partial.json["result"]["clock"] == result["clock"]
        assert partial.json["result"]["peripheral"] is None
        assert "newline" in partial.json["result"]["error"]


@pytest.mark.parametrize("change", [
    {"clockTime": "2001-01-01T00:00:00"},
    {"clockTime": "2099-01-01T00:00:00Z"},
    {"clock": "name CLOCK_STATUS rtc=1 valid=1 epoch=1700000000 offset=0"},
    {"peripheral": '{"version":"0.6.0","exclusiveModes":true,"fix":false}'},
    {"peripheral": '{"supported":true,"exclusiveModes":true,"mode":"field"}\n'},
])
def test_invalid_saved_evidence(change):
    with offline() as (_, client, headers, _samples):
        _, boot, _ = bootstrap(client)
        event = event_for(client, boot)
        request = EMPTY | dict(connection="a", clock="CLOCK_HARDWARE detected=1 valid=0 epoch=0")
        result = client.post(INVOKE, headers=headers,
                             json=event | {"request": request | change}).json["result"]
        assert result["error"]
        assert result["system"]["cpu_stale"] is True
        assert result["peripheral" if "peripheral" in change else "clock"] is None


def check_saved(result, data):
    captured = datetime.fromisoformat(data["clockTime"])
    saved = SavedDragonReply(data["connection"], data["clock"], captured)
    reading, = review_dragon_clock([saved]).readings
    assert result["clock"]["connection_id"] == "[withheld]"
    assert result["clock"]["readings"] == [{
        **asdict(reading), "host_time": captured.isoformat(), "valid": reading.valid,
        "drift_seconds": reading.drift_seconds, "matches_host": reading.matches_host,
        "device_time": reading.device_time.isoformat(),
    }]
    recorded = datetime.fromisoformat(data["peripheralTime"])
    expected = review_noir_health(
        data["peripheral"], recorded_at_ms=int(recorded.timestamp() * 1000),
        now_ms=int(NOW.timestamp() * 1000), max_age_ms=60_000, firmware_version=data["firmware"],
    )
    assert result["peripheral"] == json.loads(json.dumps(asdict(expected)))


def browser_session():
    with redirect_stderr(StringIO()), offline() as (_, client, headers, samples):
        html, boot, _ = bootstrap(client)
        assets = {path: client.get(path).get_data(as_text=True)
                  for path in re.findall(r'"(/work/assets/[^"]+)"', html)}
        description = client.get("/api/work/describe?page=inventory",
                                 headers={"X-Workspace-Document": boot["documentId"]})
        assert description.status_code == 200
        print(json.dumps(dict(html=html, assets=assets, description=description.json)), flush=True)
        for index in range(4):
            message = json.loads(sys.stdin.readline())
            assert message["document"] == boot["documentId"]
            if index == 0:
                assert "event" not in message
                reply = client.get(COMMANDS, headers={"X-Workspace-Document": message["document"]})
            else:
                assert message["csrf"] == headers["X-CSRF-Token"]
                event = message["event"]
                assert event["id"] == COMMAND
                if index == 3:
                    # Opening four more documents expires the original session entry.
                    for _ in range(4):
                        bootstrap(client)
                    with client.session_transaction() as session:
                        assert boot["documentId"] not in session["workspace"]
                reply = client.post(INVOKE, headers=headers, json=event)
                assert samples.call_count == min(index, 2)
                if index < 3:
                    check_saved(reply.json["result"], event["request"])
                else:
                    assert reply.status_code == 409
            print(json.dumps(dict(status=reply.status_code, json=reply.json)), flush=True)
        assert samples.call_count == 2


if __name__ == "__main__":
    browser_session()
