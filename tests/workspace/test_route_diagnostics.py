import json
import re
import sys
from pathlib import Path
from tempfile import mkdtemp
from unittest.mock import patch

import pytest

from src.core.drive.front import Front
from src.core.drive.store import SessionStore
from tests.test_diagnostics_workspace import surveys
from tests.test_drive_report import saved
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_survey_files import PAGE, desktop

COMMAND = "drive-report.diagnose"
LIST = "/api/drive/sessions?view=diagnostics&limit=500&cursor=0"


def install(app, folder):
    store = SessionStore(folder)
    app.extensions["cc_field"]._services.update(drive_store=store, survey=Front(store, None, ""))
    return surveys(store)


@pytest.fixture
def opened(tmp_path):
    with desktop() as (app, client, headers, _, boot, _):
        a, b = install(app, tmp_path)
        snapshot = client.get(COMMANDS, headers=headers).json
        entry, = (item for item in snapshot["commands"] if item["id"] == COMMAND)
        assert entry["dangerClass"] == ["READ"] and COMMAND not in snapshot["disabled"]
        data = dict(a=a.id, b=b.id, samples=128, adapter="missing", driver="missing",
                    routing="other", uart="occupied", power="insufficient")
        event = dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                     registryRevision=snapshot["revision"], request=data)
        yield app, client, headers, event


def test_one_shot_inventory_and_reported_port_requirements(opened):
    app, client, headers, event = opened
    rows = client.get(LIST).json["rows"]
    assert {row["rows"] for row in rows} == {2, 4}
    assert all(set(row) == {"rows", "id"} for row in rows)
    reply = client.post(INVOKE, headers=headers, json=event)
    assert reply.status_code == 200, reply.json
    report = reply.json["result"]
    assert report["app_inventory"]["registered"] == 2
    assert report["app_inventory"]["linked"] == 1
    assert report["prerequisites"]["unmet"] == ["adapter", "driver", "routing", "uart", "power"]
    assert report["saved"]["rows"] == [4, 2]
    board, ble = report["saved"]["sources"]
    assert board["baseline"]["mean_interval_ms"] == 3000
    assert ble["comparison"]["recorded"] is False
    assert report["synthetic"]["samples"] == 128
    for text in ("USB-", "private", "02:00:", event["request"]["a"], event["request"]["b"]):
        assert text not in json.dumps(report)

    manager = app.extensions["cc_field"].device_manager
    with patch.object(manager, "list_devices", return_value=[]):
        _, fresh, _ = bootstrap(client, PAGE)
        headers["X-Workspace-Document"] = fresh["documentId"]
        event.update(documentId=fresh["documentId"], revision=fresh["revision"],
                     registryRevision=client.get(COMMANDS, headers=headers).json["revision"])
        event["request"].update(adapter="available", driver="installed", routing="expansion",
                                uart="free", power="sufficient", samples=1024)
        repeat = client.post(INVOKE, headers=headers, json=event).json["result"]
        assert repeat["saved"] == report["saved"]
        assert repeat["app_inventory"]["registered"] == 0
        assert repeat["app_inventory"]["hardware_probed"] is False
        assert repeat["synthetic"]["samples"] == 1024
        assert repeat["prerequisites"]["unmet"] == []
        assert repeat["prerequisites"]["accessory_presence"] == "unverified"


def test_empty_survey_and_skipped_trial_have_no_performance_claim(opened):
    app, client, headers, event = opened
    store = app.extensions["cc_field"].service("drive_store")
    for change in (dict(a=saved(store)), dict(samples=0), dict(a="", b="")):
        data = event | {"request": event["request"] | change}
        response = client.post(INVOKE, headers=headers, json=data)
        assert response.status_code == 200
        assert response.json["result"]["synthetic"] is None


def test_refuses_stale_unauthorized_or_unlisted_inputs(opened):
    app, client, headers, event = opened
    assert app.test_client().post(INVOKE, json=event).status_code == 401
    assert client.post(INVOKE, json=event).status_code == 403
    assert client.post(INVOKE, headers=headers, json=event,
                       environ_overrides={"REMOTE_ADDR": "192.0.2.1"}).status_code == 403
    for change in (dict(revision=event["revision"] + 1), dict(registryRevision="expired")):
        assert client.post(INVOKE, headers=headers, json=event | change).status_code == 409
    for bad in (dict(samples=-1), dict(samples=999999), dict(b=event["request"]["a"]),
                dict(a=""), dict(a="../private"), dict(uart="unlisted")):
        data = event | {"request": event["request"] | bad}
        reply = client.post(INVOKE, headers=headers, json=data)
        assert reply.status_code in (400, 409) and reply.json["refused"]
        assert "result" not in reply.json and b"private" not in reply.data


def browser_session():
    with desktop() as (app, client, headers, html, boot, _):
        install(app, Path(mkdtemp()))
        assets = {url: client.get(url).get_data(as_text=True)
                  for url in re.findall(r'"(/work/assets/[^"]+)"', html)}
        print(json.dumps(dict(html=html, assets=assets, page=PAGE, list=LIST)), flush=True)
        for line in sys.stdin:
            message = json.loads(line)
            if message["path"] == LIST:
                reply = client.get(LIST)
            else:
                assert message["document"] == boot["documentId"]
                if message["path"] == COMMANDS:
                    reply = client.get(COMMANDS, headers=headers)
                else:
                    assert message["path"] == INVOKE
                    assert message["csrf"] == headers["X-CSRF-Token"]
                    assert message["event"]["id"] == COMMAND
                    reply = client.post(INVOKE, headers=headers, json=message["event"])
            print(json.dumps(dict(status=reply.status_code, json=reply.json)), flush=True)


if __name__ == "__main__":
    browser_session()
