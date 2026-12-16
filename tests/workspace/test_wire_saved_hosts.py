import json
import secrets
import sys
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import MagicMock, patch

import pytest

from src.core.recon.model import Address, Host, Hostname, Port, Scan, Service
from src.core.recon.service import ReconService
from src.core.redaction import Known, redact
from src.ui.web.app import create_app
from tests.workspace.test_dispatch import COMMANDS, INVOKE, OfflineField, bootstrap, sign_in

PAGE = "/work/scan/hosts"
COMMAND = "hosts.saved"
FIRST, SECOND, PARTIAL = (f"2025010{n}-120000-000{n}" for n in range(1, 4))


def history(service):
    def record(day, key, names, state="done"):
        start = f"2025-01-0{day}T12:00:"
        ports = [Port("tcp", number, "open", service=Service(name))
                 for number, name in zip((443, 8080), names)]
        host = Host("up", addresses=[Address("192.0.2.7", "ipv4")], ports=ports)
        return Scan(id=key, engine="builtin", targets=[host.key], state=state,
                    started_at=start + "00+00:00", hosts=[host],
                    finished_at=None if state == "interrupted" else start + "04+00:00")

    return {
        FIRST: (record(1, FIRST, ["https"]), "First record\n"),
        SECOND: (record(2, SECOND, [service, "http"]), f"Résumé <{service}>\r\nSecond line\n"),
        PARTIAL: (record(3, PARTIAL, [], "interrupted"), "Partial\npassword=example-only\n"),
    }


class MemoryStore:
    def __init__(self, records):
        self.records = records
        self.root = MagicMock()
        self.reads = []
        self.unreadable = set()

    def list(self):
        self.reads.append("list")
        return [replace(scan, hosts=[]) for scan, _ in self.records.values()]

    def load(self, key):
        self.reads.append(key)
        if key in self.unreadable:
            raise ValueError("Unreadable host record")
        return self.records[key][0]

    def load_sightings(self, key):
        return [], 2 if key == PARTIAL else 0

    def read_output(self, key, offset):
        self.reads.append(("output", key, offset))
        data = self.records[key][1].encode()
        return data[offset:].decode(), len(data)


def forbidden(*args, **kwargs):
    raise AssertionError("Unexpected live operation")


@contextmanager
def workspace(records):
    store = MemoryStore(records)
    service = ReconService(store, find_nmap=forbidden, start_thread=forbidden)
    devices = MagicMock()
    devices.scan_ports.side_effect = forbidden
    with (
        patch.dict("os.environ", CC_WEB_USER="test", CC_WEB_PASS=secrets.token_urlsafe()),
        patch("src.security.win_acl._run_icacls", return_value=False),
        patch("socket.socket.connect", forbidden),
        patch("socket.getaddrinfo", forbidden),
        patch("subprocess.Popen", forbidden),
        patch("serial.Serial.open", forbidden),
        patch.object(service, "_begin", forbidden),
    ):
        app, _ = create_app(devices, *(MagicMock() for _ in range(3)), desktop_token="one-use",
                            host_shell_loopback=True, field=OfflineField, recon=lambda _: service)
        app.config.update(WORKSPACE_ENABLED=True, TESTING=True)
        try:
            client, headers = sign_in(app)
            yield client, headers, store
        finally:
            app.extensions["cc_begin_close"]()
            app.extensions["cc_finish_close"]()
            devices.scan_ports.assert_not_called()


def command(client, key=""):
    _, boot, _ = bootstrap(client, PAGE)
    snapshot = client.get(COMMANDS).json
    hosts = [item for item in snapshot["commands"] if item["page"] == "hosts"]
    ids = {item["id"] for item in hosts}
    assert COMMAND in ids and not {"hosts.scan", "hosts.stop", "hosts.open"} & ids
    assert next(item for item in hosts if item["id"] == COMMAND)["dangerClass"] == ["READ"]
    assert "fixture" not in boot["capabilities"]
    return dict(id=COMMAND, registryRevision=snapshot["revision"], documentId=boot["documentId"],
                revision=boot["revision"], request={"runId": key})


@pytest.mark.parametrize(("name", "status"), [("https", "compliant"), ("http", "changed")])
def test_saved_service_history(name, status):
    with workspace(history(name)) as (client, headers, store):
        event = command(client, SECOND)
        result = client.post(INVOKE, json=event, headers=headers).json["result"]
        assert store.reads.count(("output", SECOND, 0)) == 1
        original = client.get(f"/api/recon/scans/{SECOND}/output").json
        assert result["raw"] == dict(original, withheld={})
        assert result["run"]["id"] == SECOND and result["serviceCount"] == 2
        assert result["baseline"] == FIRST and result["findings"][0]["status"] == status
        assert result["findings"][0]["source"] == SECOND
        assert result["report"]["services"][0]["recorded_service"] == name
        assert result["timeline"]["elapsed"] == 4
        assert result["inventory"][0]["scans"] == [PARTIAL, SECOND, FIRST]

        event["request"]["runId"] = FIRST
        first = client.post(INVOKE, json=event, headers=headers).json["result"]
        assert first["serviceCount"] == 1 and first["baseline"] is None
        assert first["raw"]["text"] == store.records[FIRST][1]


def test_interrupted_history_keeps_loss_and_redaction_separate():
    with workspace(history("http")) as (client, headers, store):
        reply = client.post(INVOKE, json=command(client), headers=headers)
        assert b"example-only" not in reply.data
        result = reply.json["result"]
        original = store.records[PARTIAL][1]
        masked = redact(original, Known())
        assert result["raw"] == dict(text=masked.text, withheld=masked.removed,
                                     next=len(original.encode()), done=True)
        assert result["run"]["state"] == "interrupted" and result["sightingsLost"] == 2
        assert result["timeline"]["elapsed"] is None
        assert result["findings"][0]["status"] == "unknown"
        assert result["serviceCount"] == 0


def test_refuse_before_reading():
    with workspace(history("https")) as (client, headers, store):
        event = command(client)
        assert client.post(INVOKE, json=event).status_code == 403
        for change in (dict(revision=True), dict(registryRevision=None),
                       dict(request={"target": "example.invalid"})):
            assert client.post(INVOKE, json=event | change, headers=headers).status_code == 409
        for key in ("../file", SECOND + "\n", "start"):
            invalid = event | {"request": {"runId": key}}
            assert client.post(INVOKE, json=invalid, headers=headers).status_code == 403
        with client.session_transaction() as session:
            session["user"] = "other"
        assert client.post(INVOKE, json=event, headers=headers).status_code == 403
        assert not store.reads


def test_expired_document_cannot_read_saved_history():
    with workspace(history("https")) as (client, headers, store):
        expired = command(client, SECOND)
        for _ in range(4):
            bootstrap(client, PAGE)
        assert client.post(INVOKE, json=expired, headers=headers).status_code == 409
        assert not store.reads


def test_no_fallback_for_an_unknown_selection_or_live_run():
    records = history("https")
    records[PARTIAL][0].state = "running"
    records[SECOND][0].saved = False
    with workspace(records) as (client, headers, store):
        event = command(client)
        for key in ("20250104-120000-0004", PARTIAL, SECOND):
            event["request"]["runId"] = key
            assert client.post(INVOKE, json=event, headers=headers).status_code == 404
        assert not any(isinstance(read, tuple) for read in store.reads)


def test_empty_history():
    with workspace({}) as (client, headers, _):
        result = client.post(INVOKE, json=command(client), headers=headers).json["result"]
        assert result["runs"] == [] and result["run"] is None and result["raw"] is None


def test_unreadable_hosts_still_allow_access_to_output_and_other_runs():
    with workspace(history("http")) as (client, headers, store):
        store.unreadable.add(PARTIAL)
        event = command(client)
        result = client.post(INVOKE, json=event, headers=headers).json["result"]
        assert result["unreadable"] == [PARTIAL]
        assert result["raw"]["text"].startswith("Partial\n")
        assert "hosts" not in result and SECOND in [run["id"] for run in result["runs"]]
        event["request"]["runId"] = SECOND
        assert client.post(INVOKE, json=event, headers=headers).json["result"]["serviceCount"] == 2


def test_redact_nested_details_and_do_not_reinterpret_a_missing_stream():
    records = history("https")
    scan = records[SECOND][0]
    scan.warnings.append("password=example-only")
    scan.hosts[0].ports[0].service.version = "password=example-only"
    records[SECOND] = scan, ""
    with workspace(records) as (client, headers, store):
        event = command(client, SECOND)
        assert client.post(INVOKE + "?offset=2", json=event, headers=headers).status_code == 400
        assert not store.reads
        response = client.post(INVOKE, json=event, headers=headers)
        assert b"example-only" not in response.data
        assert response.json["result"]["raw"] == dict(text="", done=True, next=0, withheld={})


def test_private_metadata_stays_out_of_the_whole_document():
    records = history("http")
    scan = records[SECOND][0]
    scan.started_at = "password=example-start"
    scan.finished_at = "password=example-end"
    scan.hosts.append(Host(hostnames=[Hostname("password=example-name")]))
    scan.hosts.append(Host(addresses=[Address("192.0.2.9", "ipv4")]))
    scan.hosts.append(Host(hostnames=[Hostname("Host 1 (withheld)")]))
    records[PARTIAL][0].engine = "password=example-engine"
    records[SECOND] = scan, "192.0.2.7\npassword=example-output\n"
    with workspace(records) as (client, headers, _):
        response = client.post(INVOKE, json=command(client, SECOND), headers=headers)
        assert response.status_code == 200
        assert b"example-" not in response.data
        assert b"192.0.2." not in response.data
        result = response.json["result"]
        labels = [host["key"] for host in result["hosts"]]
        assert len(set(labels)) == 4
        assert {host["key"] for host in result["inventory"]} == set(labels)
        assert result["findings"][0]["host"] == labels[0]
        assert result["findings"][0]["status"] == "changed"
        masked = redact(records[SECOND][1], Known())
        assert result["raw"]["text"] == masked.text
        assert result["raw"]["withheld"] == masked.removed


if __name__ == "__main__":
    # Chromium requests travel over stdio to one signed-in Flask test client.
    records = history("http")
    prior = "20241231-120000-0000"
    records[prior] = (replace(records[FIRST][0], id=prior, started_at="2024-12-31T12:00:00Z",
                              finished_at="2024-12-31T12:00:04Z"), "Earlier record\n")
    with workspace(records) as (client, _, store):
        for line in sys.stdin:
            message = json.loads(line)
            path = message["path"]
            if message["method"] == "POST" and path == INVOKE:
                assert json.loads(message["data"])["id"] == COMMAND
                response = client.post(path, headers=message["headers"], data=message["data"])
            else:
                assert message["method"] == "GET"
                assert path in (PAGE, COMMANDS) or path.startswith("/work/assets/")
                response = client.get(path, headers=message["headers"])
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True),
                                  reads=store.reads)), flush=True)
