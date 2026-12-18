"""Saved channel statistics through the authenticated Wi-Fi document."""

import json
import sys
from contextlib import ExitStack, contextmanager, redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from src.core import channel_survey
from src.core.recon.model import Scan
from src.core.recon.radio import MODES
from src.core.recon.radio_model import SurveyLog
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in
from tests.workspace.wifi_shell import respond

PAGE = "/work/scan/wifi"
SUMMARY = "wifi.channelSummary"
NEW = "20260202-120000-0002"
OLD = "20260201-120000-0001"


def save(store, run_id, channels, *, dropped=0, state="done"):
    day = "2026-02-" + run_id[6:8]
    stamp = day + "T12:00:00Z"
    scan = Scan(id=run_id, engine="radio", command=MODES["wifi"].command, state=state,
                started_at=stamp, finished_at=day + "T12:01:00Z" if state == "done" else None)
    log = SurveyLog(limit=len(channels) + 1)
    for i, channel in enumerate([1] * dropped + channels):
        entry = dict(bssid=f"02:00:00:00:00:{i:02x}", ssid=f"Sample {i}", channel=channel)
        log.take("ap_found", entry, stamp)
        log.take("ap_found", entry, stamp)
    log.take("client_found", {"client_mac": "02:00:00:11:22:33"}, stamp)
    store.create(scan)
    store.save_sightings(run_id, log.sightings, log.dropped)


@contextmanager
def desktop(folder):
    with ExitStack() as stack:
        blocked = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            "socket.socket.connect", "socket.socket.sendto", "socket.getaddrinfo",
            "subprocess.Popen", "serial.Serial.open", "serial.tools.list_ports.comports",
            "src.core.device_manager.DeviceManager.open_connection",
            "src.core.recon.service.ReconService.start_radio_survey",
            "src.ui.web.recon_boards.AppBoards.send", "src.ui.web.recon_boards.AppBoards.watch",
        )]
        stack.enter_context(patch("src.core.install.recon_dir", return_value=folder))
        engine = stack.enter_context(patch.object(channel_survey, "survey_channels",
                                                 wraps=channel_survey.survey_channels))
        with redirect_stderr(StringIO()):
            app = stack.enter_context(factory())
        app.config["WORKSPACE_ENABLED"] = True
        store = app.extensions["cc_recon"].store
        save(store, NEW, [6, 6, None], dropped=2)
        save(store, OLD, [1, 11, 11, 36, None], state="interrupted")
        client, headers = sign_in(app)
        yield client, headers, store, engine
    for operation in blocked:
        operation.assert_not_called()


@pytest.fixture
def opened(tmp_path):
    with desktop(tmp_path) as (client, headers, store, engine):
        _, boot, _ = bootstrap(client, PAGE)
        headers["X-Workspace-Document"] = boot["documentId"]
        snapshot = client.get(COMMANDS, headers=headers).json
        command, = [item for item in snapshot["commands"] if item["id"] == SUMMARY]
        assert command["dangerClass"] == ["READ"] and command["confirmation"] == "none"
        assert SUMMARY not in snapshot["disabled"] and "fixture" not in boot["capabilities"]
        event = dict(id=SUMMARY, documentId=boot["documentId"], revision=boot["revision"],
                     registryRevision=snapshot["revision"], request={"runId": NEW})
        yield client, headers, event, store, engine


def test_saved_histogram_and_loss(opened):
    client, headers, event, store, engine = opened
    for index, (run, expected) in enumerate([(NEW, {"6": 2}), (OLD, {"1": 1, "11": 2, "36": 1})]):
        rows, dropped = store.load_sightings(run)
        reply = client.post(INVOKE, headers=headers, json=event | {"request": {"runId": run}})
        assert reply.status_code == 200, reply.json
        report = reply.json["result"]
        assert report["channels"] == expected
        assert report["known"] == sum(expected.values()) and report["unknown"] == 1
        assert report["accessPoints"] == len(rows) - 1 and report["stations"] == 1
        assert report["dropped"] == dropped == (2 if run == NEW else 0)
        assert report["withheld"] == ["network names", "hardware addresses"]
        assert report["runId"] == run and report["startedAt"] == store.load(run).started_at
        assert report["state"] == store.load(run).state
        assert "Sample" not in str(report) and "02:00:" not in str(report)
        assert engine.call_count == index + 1


def test_unknown_channels_are_never_zero_or_inferred(opened):
    client, headers, event, store, _ = opened
    rows, _ = store.load_sightings(NEW)
    for saved, unknown in [([row for row in rows if row.channel is None], 1), ([], 0)]:
        store.save_sightings(NEW, saved)
        report = client.post(INVOKE, headers=headers, json=event).json["result"]
        assert report["known"] == 0 and report["channels"] == {}
        assert report["accessPoints"] == report["unknown"] == unknown


def test_stale_and_unauthorized_commands_cannot_read(opened):
    client, headers, event, store, engine = opened
    with patch.object(store, "load", wraps=store.load) as load:
        assert client.application.test_client().post(INVOKE, json=event).status_code == 401
        assert client.post(INVOKE, json=event).status_code == 403
        for change in [dict(revision=event["revision"] + 1), dict(registryRevision="expired"),
                       dict(documentId="closed"), dict(request={"path": "sample"})]:
            assert client.post(INVOKE, headers=headers, json=event | change).status_code == 409
        load.assert_not_called()
    engine.assert_not_called()


def test_only_readable_saved_wifi_surveys_reach_the_engine(opened):
    client, headers, event, store, engine = opened
    for run_id in ["../", "20260201-130000-0003"]:
        reply = client.post(INVOKE, headers=headers, json=event | {"request": {"runId": run_id}})
        assert reply.status_code == 404
    with patch.object(store, "load_sightings", side_effect=ValueError):
        assert client.post(INVOKE, headers=headers, json=event).status_code == 503
    scan = store.load(NEW)
    scan.saved = False
    store.save(scan)
    assert client.post(INVOKE, headers=headers, json=event).status_code == 409
    scan.saved = True
    scan.state = "running"
    store.mark_live([NEW])
    store.save(scan)
    assert client.post(INVOKE, headers=headers, json=event).status_code == 409
    scan.command = "other"
    store.save(scan)
    assert client.post(INVOKE, headers=headers, json=event).status_code == 404
    engine.assert_not_called()


if __name__ == "__main__":
    with TemporaryDirectory() as folder, desktop(Path(folder)) as (client, headers, store, engine):
        for line in sys.stdin:
            message = json.loads(line)
            event = json.loads(message["body"]) if message["path"] == INVOKE else {}
            if event:
                assert event["id"] in (SUMMARY, "wifi.refresh")
                assert message["headers"]["x-csrf-token"] == headers["X-CSRF-Token"]
                assert event["documentId"] == message["headers"]["x-workspace-document"]
            if message.get("stale"):
                client.application.extensions["cc_field"].device_manager.get_device("USB-A").connected = False
            before = engine.call_count
            response = respond(client, message)
            measured = event.get("id") == SUMMARY and response["status"] == 200
            assert engine.call_count == before + int(measured)
            print(json.dumps(response), flush=True)
