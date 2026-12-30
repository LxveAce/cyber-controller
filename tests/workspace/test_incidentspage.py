import json
import os
import sys
from contextlib import contextmanager
from hashlib import sha256
from unittest.mock import Mock, patch

import pytest

from src.core.incident_export import export_bytes
from src.core.incident_import import MAX_FILE_BYTES, MAX_LINE_BYTES, import_incidents
from src.models.device import Device
from src.security import win_acl
from src.ui.web import gate_api, incident_workspace_api
from tests.workspace.bench import Bench, signed_in
from tests.workspace.test_dispatch import factory
from tests.workspace.test_filefield import STAGE, headers, upload

PREVIEW = "incidents.preview"
PAIR = "incidents.pair"
EVENT = b'{"ts":0,"epoch":0,"node":"private","src":"private","type":"EVILTWIN","raw":"private"}\n'


@contextmanager
def opened():
    with factory() as app, patch.object(
        win_acl, "secure_dir", return_value=win_acl.Protection("", True, False)
    ):
        app.config["WORKSPACE_ENABLED"] = True
        app.extensions["cc_field"].audit = Mock()
        yield signed_in(app, "incidents")


@pytest.fixture
def desk():
    with opened() as bench:
        yield bench


def test_incidents_opens_in_reports_for_local_operators(desk):
    assert "incidents" not in desk.boot["legacyPages"]
    assert "incidents" not in desk.boot["disconnected"]
    items = [item for item in desk.snapshot()["commands"] if item["page"] == "incidents"]
    assert [item["id"] for item in items] == [PAIR, PREVIEW]
    for item in items:
        assert item["roles"] == ["operator"]
        assert item["dangerClass"] == ["READ"]
        assert item["context"] == ["document"]
        assert item["hosts"] == ["browser", "webview", "qtwebengine"]
        assert {need["capability"] for need in item["prerequisites"]} == {"madeHere", "localOnly"}
    report, case = desk.description()["panels"]
    assert report["views"] == ["incident-report"]
    assert case["views"] == ["case-references"]
    for panel in (report, case):
        command, = panel["commands"]
        field, = command["request"]
        assert command["load"] == "edit"
        assert field["type"] == "file" and field["high"] == MAX_FILE_BYTES


def stage(desk, data, command=PREVIEW):
    reply = upload(desk, data, command=command, name="private.json")
    assert reply.status_code == 200
    return reply.json["key"]


@pytest.mark.parametrize("data", [
    EVENT + b"\n" + EVENT.replace(b"EVILTWIN", b"private") + b"private",
    EVENT * 2,
    b"x" * (MAX_LINE_BYTES + 1) + b"\n" + EVENT,
    EVENT * 10001,
    EVENT + b" " * (MAX_FILE_BYTES - len(EVENT)),
], ids=["mixed", "duplicates", "overlong", "truncated", "two-mib"])
def test_exact_report_from_staging(desk, data):
    key = stage(desk, data)
    reply = desk.send(PREVIEW, file=key)
    assert reply.state == "done", reply.reason
    expected = export_bytes(import_incidents(data))
    body = reply.result["body"]
    assert body["text"].encode() == expected
    assert body["size"] == len(expected)
    assert body["sha256"] == sha256(expected).hexdigest()
    assert b"private" not in expected
    audit = str(desk.client.application.extensions["cc_field"].audit.call_args_list)
    for value in (key, "private", sha256(data).hexdigest(), body["sha256"]):
        assert value not in audit


def test_excessive_json_nesting_only_rejects_its_own_line(desk):
    key = stage(desk, EVENT + b"[" * 3000 + b"\n" + EVENT)
    reply = desk.send(PREVIEW, file=key)
    assert reply.state == "done", reply.reason
    report = json.loads(reply.result["body"]["text"])
    assert report["malformed"] == [{"line": 2, "reason": "invalid-json"}]
    assert report["coverage"]["malformed"] == 1
    assert [row["line"] for row in report["events"]] == [1, 3]


@pytest.mark.parametrize("command", [PREVIEW, PAIR])
def test_staging_access_and_limits(desk, command):
    field = desk.client.application.extensions["cc_field"]
    assert upload(desk, bytes(MAX_FILE_BYTES + 1), command=command).status_code == 413
    assert upload(desk, b"", command=command).status_code in (400, 411)
    values = headers(desk, command)
    del values["X-CSRF-Token"]
    assert desk.client.post(STAGE, data=EVENT, headers=values,
                            content_type="application/octet-stream").status_code == 403
    with patch("src.ui.web.gate_api.state", return_value={"locked": True}):
        assert upload(desk, EVENT, command=command).status_code == 403
        assert not desk.description()["panels"]
    with patch.object(field, "local_only", False):
        assert upload(desk, EVENT, command=command).status_code == 403
    assert not desk.client.application.extensions["cc_staged"].copies


def test_key_belongs_to_one_command_document_and_selection(desk):
    store = desk.client.application.extensions["cc_staged"]
    store.clock = lambda: 0
    key = stage(desk, EVENT)
    assert desk.send(PAIR, file=key).code == "missing"
    other = Bench(desk.client, "incidents")
    assert other.send(PREVIEW, file=key).code == "missing"
    store.clock = lambda: 600
    assert "expired" in desk.send(PREVIEW, file=key).reason


@pytest.mark.parametrize("change", [b"x", b"longer"])
def test_staged_copy_must_still_match(desk, change):
    key = stage(desk, b"a")
    item = desk.client.application.extensions["cc_staged"].copies[key]
    item.handle.seek(0)
    item.handle.write(change)
    assert desk.send(PREVIEW, file=key).code == "conflict"


def test_import_refusal_shows_only_the_fixed_reason(desk):
    key = stage(desk, EVENT)
    bad = (400, b'{"error":"incomplete-body","extra":"private"}', {})
    with patch.object(incident_workspace_api, "import_response", return_value=bad):
        reply = desk.send(PREVIEW, file=key)
    assert reply.state == "refused"
    assert "ended early" in reply.reason and "private" not in reply.reason


def references():
    sources = [dict(citation=str(i) * 64, kind="map", sha256="a" * 64, status=status)
               for i, status in enumerate(("verified", "changed", "missing"), 1)]
    findings = [dict(record=str(i) * 64, source=s["citation"], kind="observation", severity="low")
                for i, s in enumerate(sources, 4)]
    return dict(format="cc-case-export/1", sources=sources, findings=findings)


def test_only_case_references_and_recorded_status_survive(desk):
    report = references()
    report.update(attachments=["private"], synthetic=True)
    report["sources"][0].update(path="private", parser_version="private")
    report["findings"][0].update(description="private")
    data = json.dumps(report).encode()
    key = stage(desk, data, PAIR)
    reply = desk.send(PAIR, file=key)
    clean = references()
    assert reply.result == {"case": dict(sha256=sha256(data).hexdigest(),
                                         sources=clean["sources"], findings=clean["findings"])}
    audit = str(desk.client.application.extensions["cc_field"].audit.call_args_list)
    assert all(value not in audit for value in (key, "private", sha256(data).hexdigest()))


@pytest.mark.parametrize(("group", "field", "value"), [
    ("sources", "citation", "2" * 64), ("sources", "citation", "A" * 64),
    ("sources", "sha256", "a" * 63), ("sources", "status", "unknown"),
    ("sources", "kind", "private"), ("findings", "source", "f" * 64),
    ("findings", "record", "5" * 64), ("findings", "record", "z" * 64),
    ("findings", "kind", []), ("findings", "severity", "private"),
])
def test_invalid_case_is_refused_whole(desk, group, field, value):
    report = references()
    report[group][0][field] = value
    key = stage(desk, json.dumps(report).encode(), PAIR)
    reply = desk.send(PAIR, file=key)
    assert reply.state == "refused"
    assert reply.reason == "Choose a valid cc-case-export/1 file."


if __name__ == "__main__":
    with (patch.dict(os.environ, CC_WEB_PASS="offline-test-only"), opened() as bench,
          patch.object(gate_api, "state", wraps=gate_api.state) as gate):
        client = bench.client
        for line in sys.stdin:
            request = json.loads(line)
            if request.get("tell") == "viewer":
                gate.return_value = {"locked": True}
                answer = {}
            elif request.get("tell") == "join":
                devices = client.application.extensions["cc_field"].device_manager
                devices._devices["USB-C"] = Device("USB-C", firmware="demo", connected=True)
                answer = bench.get("/api/work/boards").json
            else:
                request["data"] = request.pop("body")
                if request["headers"].get("origin") == "https://workspace.invalid":
                    request["headers"]["origin"] = "http://localhost"
                response = client.open(**request)
                answer = dict(status=response.status_code, contentType=response.content_type,
                              body=response.get_data(as_text=True))
            print(json.dumps(answer), flush=True)
