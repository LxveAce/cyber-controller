import json
import secrets
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from src.config import settings
from src.core.recon import scan_store
from src.core.recon.model import Host, Scan
from src.core.recon.service import _Unsaved
from src.core.storage import paths
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/settings/preferences"
DESCRIBE = "/api/work/describe"
REVIEW = "preferences.reviewExit"
EXIT = "preferences.saveAndExit"
FIRST = "20261201-101010-a111"
SECOND = "20261201-101010-b222"


@contextmanager
def desktop(root):
    with (
        patch.dict("os.environ", CC_WEB_USER="test", CC_WEB_PASS=secrets.token_urlsafe()),
        patch("socket.socket.connect", side_effect=AssertionError) as network,
        patch("socket.getaddrinfo", side_effect=AssertionError) as dns,
        patch("serial.Serial.open", side_effect=AssertionError) as port,
        patch("subprocess.Popen", side_effect=AssertionError) as process,
        factory() as app,
    ):
        app.config.update(TESTING=True, WORKSPACE_ENABLED=True)
        app.extensions["cc_workspace_host"] = "webview"
        closed = []
        app.extensions["cc_close_hold"].on_safe(lambda: closed.append(True))
        scans = app.extensions["cc_recon"]
        scans.store = scan_store.ScanStore(root / "scans")
        denied = set()
        write = scan_store._atomic_write

        def disk(path, data):
            if path.parent.name in denied:
                raise PermissionError(13, "Access denied", "private-folder")
            write(path, data)

        with patch.object(scan_store, "_atomic_write", disk):
            client, headers = sign_in(app)
            yield client, headers, scans, denied, closed
    for boundary in (network, dns, port, process):
        boundary.assert_not_called()


def hold(scans, key):
    scans.store.create(Scan(id=key))
    scan = Scan(id=key, state="done", saved=False, hosts=[Host(status="up")])
    scans._unsaved[key] = _Unsaved(scan, None)


@pytest.fixture
def workspace(tmp_path):
    with desktop(tmp_path) as (client, headers, scans, denied, closed):
        _, boot, _ = bootstrap(client, PAGE)
        assert boot["host"] == "webview" and "fixture" not in boot["capabilities"]
        registry = client.get(COMMANDS).json["revision"]

        def invoke(proof=None, decision=None, *, screen="denied", **changes):
            data = dict(screen=screen)
            request_headers = headers.copy()
            if proof is not None:
                data["proof"] = proof
            if decision:
                request_headers.update({"X-Workspace-Decision": decision,
                                        "X-Workspace-Confirm": "true"})
            event = dict(id=EXIT if proof is not None else REVIEW, request=data,
                         documentId=boot["documentId"], revision=boot["revision"],
                         registryRevision=registry)
            return client.post(INVOKE, headers=request_headers, json=event | changes)

        yield invoke, client.application.extensions, scans, denied, closed


def test_partial_save_names_failure_and_retries_only_remaining_scan(workspace):
    invoke, runtime, scans, denied, closed = workspace
    hold(scans, FIRST)
    hold(scans, SECOND)
    denied.add(SECOND)
    plan = invoke().json["result"]
    assert plan["unsaved"] == [FIRST, SECOND] and "denied" in plan["sleep"]
    review = invoke(plan["proof"])
    assert review.status_code == 428 and SECOND in review.json["consequences"]
    assert not closed and not scans.get(FIRST)[0].saved
    result = invoke(plan["proof"], review.json["decision"]).json["result"]
    assert result["saved"] == [FIRST] and result["failed"] == [SECOND]
    assert "private-folder" not in json.dumps(result)
    assert scans.store.load(FIRST).hosts == [Host(status="up")]
    assert not scans.get(SECOND)[0].saved and scans.get(SECOND)[0].hosts == [Host(status="up")]
    assert not closed and not runtime["cc_close_hold"].status().requested
    assert invoke(plan["proof"]).status_code == 409
    denied.clear()
    fresh = invoke().json["result"]
    assert fresh["unsaved"] == [SECOND]
    token = invoke(fresh["proof"]).json["decision"]
    assert invoke(fresh["proof"], token).json["result"]["closing"]
    assert closed == [True] and scans.store.load(SECOND).hosts == [Host(status="up")]


def test_runtime_change_after_confirmation_opens_no_fence(workspace):
    invoke, runtime, scans, _, closed = workspace
    hold(scans, FIRST)
    proof = invoke().json["result"]["proof"]
    token = invoke(proof).json["decision"]
    release = runtime["cc_runtime_work"].reserve("Export", must_finish=True, target="Disk A")
    try:
        assert invoke(proof, token).status_code == 409
        busy = invoke().json["result"]
        assert "Disk A" in str(busy["work"]) and busy["blocked"]
        assert invoke(busy["proof"]).status_code == 409
        assert runtime["cc_runtime_work"].snapshot() and not scans.get(FIRST)[0].saved
    finally:
        release()
    assert invoke(proof, token).status_code == 403
    assert not closed


def test_run_only_settings_and_browser_refuse_close(workspace):
    invoke, runtime, _, _, closed = workspace
    with patch.dict(settings._PENDING_EDITS, {paths.file("settings"): settings._Pending()}):
        plan = invoke().json["result"]
        assert "settings" in str(plan["blocked"]).lower()
        assert invoke(plan["proof"]).status_code == 409
    runtime["cc_workspace_host"] = "browser"
    assert invoke().status_code == 403
    assert invoke(plan["proof"]).status_code == 403
    assert not closed


def test_stale_document_and_unrecognised_sleep_evidence_are_refused(workspace):
    invoke, _, _, _, closed = workspace
    assert invoke(revision=-1).status_code == 409
    assert invoke(screen="protected").status_code == 403
    assert invoke("forged").status_code == 403
    assert not closed


def serve(root):
    with desktop(root) as (client, _, scans, denied, closed):
        hold(scans, FIRST)
        denied.add(FIRST)
        runtime = client.application.extensions
        for line in sys.stdin:
            message = json.loads(line)
            if "change" in message:
                if message["change"] == "second":
                    hold(scans, SECOND)
                if message["change"] == "retry":
                    denied.clear()
                if message["change"] == "busy":
                    release = runtime["cc_runtime_work"].reserve("Report export")
                if message["change"] == "finished":
                    release()
                if message["change"] == "revision":
                    runtime["cc_field"].device_manager.get_device("USB-A").connected = False
                reply = dict(closed=len(closed), held=sorted(scans._unsaved))
            else:
                path = message["path"]
                assert path.split("?")[0] in (PAGE, COMMANDS, INVOKE, DESCRIBE) or path.startswith("/work/assets/")
                response = client.open(path, method=message["method"], headers=message["headers"],
                                       data=message.get("data"))
                reply = dict(status=response.status_code, contentType=response.content_type,
                             body=response.get_data(as_text=True))
            print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        serve(Path(directory))
