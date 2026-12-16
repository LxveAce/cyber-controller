"""BLE reports through the signed-in shell. No device sends, journal or live scan."""

import json
import sys
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

from src.core.recon.model import Scan
from src.core.recon.radio import MODES
from src.protocols.marauder import MarauderProtocol
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_fleet import desktop

PAGE = "/work/scan/ble"
READ = "ble.liveReports"
STOP = "ble.stopSurvey"
ADDRESS = "02:00:00:00:00:01"
FIRST = "20250101-102030-abcd"
SECOND = "20250101-102030-1234"
WIFI = "20250101-102030-5678"


@contextmanager
def session():
    with desktop() as desk:
        app = desk.client.application
        ingestor = desk.field.ingestor
        app.config["cc_hub"] = SimpleNamespace(ingestor=ingestor)
        feed = ingestor.attach(desk.manager.bind("USB-1").conn, MarauderProtocol())
        feed("-53 Device: " + ADDRESS)
        feed("-65 Device: password=privateword")
        analyzer = app.extensions["cc_analyzers"]
        analyzer.now = lambda: 100
        analyzer.ble.observe(dict(addr=ADDRESS, name="<img src=x>", vendor="Vendor", rssi=-70), 88)
        analyzer.ble.observe(dict(addr=ADDRESS, rssi=0), 98)
        analyzer.ble.observe(dict(addr="02:00:00:00:00:02", name="password=privateword"), 99)
        analyzer.ble.observe(dict(addr="password=privateword"), 99)
        running = [Scan(id=key, engine="radio", command=MODES[mode].command, scanner=board)
                   for key, mode, board in [(FIRST, "bluetooth", "USB-1"),
                                            (SECOND, "bluetooth", "USB-2"),
                                            (WIFI, "wifi", "USB-3")]]
        service = Mock(spec=["list", "exists", "get", "cancel", "boards"])
        service.boards.return_value = []
        service.list.return_value = running
        scans = {scan.id: scan for scan in running}
        service.exists.side_effect = scans.__contains__
        service.get.side_effect = lambda key: (scans[key], None)
        service.cancel.return_value = True
        app.extensions["cc_recon"] = service
        yield desk, service


def test_addresses_samples_and_unverified_labels_remain_separate():
    with session() as (desk, service):
        client = desk.client
        boot = bootstrap(client, PAGE)[1]
        snapshot = client.get(COMMANDS).json
        ble = {c["id"]: c["dangerClass"] for c in snapshot["commands"] if c["page"] == "ble"}
        assert ble == {READ: ["READ"], STOP: ["STOP"], "ble.startSurvey": ["TX", "WRITES"]}
        event = dict(id=READ, documentId=boot["documentId"], revision=boot["revision"],
                     registryRevision=snapshot["revision"], request={})
        assert client.post(INVOKE, json=event).status_code == 403
        reply = client.post(INVOKE, headers=desk.headers, json=event)
        assert reply.status_code == 200 and b"privateword" not in reply.data
        data = reply.json["result"]
        assert data["now"] == 100
        device = next(row for row in data["devices"] if row["addr"] == ADDRESS)
        assert device["samples"] == [[88, -70], [98, 0]]
        assert (device["first_seen"], device["last_seen"], device["vendor"]) == (88, 98, "Vendor")
        assert len(data["devices"]) == len(data["reports"]["observations"]) == 2
        label = data["reports"]["observations"][0]
        assert not label["addressable"] and label["device_source"] == "USB-1"
        assert [run["runId"] for run in data["running"]] == [FIRST, SECOND]
        service.cancel.assert_not_called()


def test_only_running_bluetooth_surveys_can_be_stopped():
    with session() as (desk, service):
        client = desk.client
        boot = bootstrap(client, PAGE)[1]
        event = dict(id=STOP, documentId=boot["documentId"], revision=boot["revision"],
                     registryRevision=client.get(COMMANDS).json["revision"])

        def stop(key, **changes):
            return client.post(INVOKE, headers=desk.headers,
                               json=event | dict(request={"runId": key}) | changes)

        assert stop(FIRST, documentId="expired").status_code == 409
        assert stop(FIRST, revision=None).status_code == 409
        assert stop(WIFI).status_code == 409
        assert stop("../").status_code == 409
        service.cancel.assert_not_called()
        assert stop(SECOND, revision=0).json["result"]["state"] == "stopping"
        service.cancel.assert_called_once_with(SECOND)
        service.cancel.return_value = False
        assert stop(FIRST).status_code == 409


if __name__ == "__main__":
    with session() as (desk, service):
        for message in sys.stdin:
            request = json.loads(message)
            path = request["path"]
            assert path in (PAGE, INVOKE, COMMANDS) or path.startswith("/work/assets/")
            if request.get("sample"):
                analyzer = desk.client.application.extensions["cc_analyzers"]
                analyzer.ble.observe(dict(addr=ADDRESS, rssi=-61, name="Bench"), 100)
            with desk.client.open(path, method=request["method"], headers=request["headers"],
                                  data=request["body"]) as response:
                reply = dict(status=response.status_code, contentType=response.content_type,
                             body=response.get_data(as_text=True))
                print(json.dumps(reply), flush=True)
