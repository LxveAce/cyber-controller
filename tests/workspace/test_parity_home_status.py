"""Exercise the Inventory dock through the desktop's signed-in command route."""

import json
import sys
from contextlib import ExitStack, contextmanager, redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from src.core import log_files
from src.core.alerts.drive_watch import DriveWatch
from src.core.drive import service
from src.core.drive.board_feed import BoardSource
from src.core.drive.front import Front
from src.core.drive.store import SessionStore
from src.core.sdr.owner import ReceiverOwner
from src.core.uploads.ledger import PENDING, Ledger
from src.core.uploads.queue import UploadQueue
from tests.test_board_road import BoardInput
from tests.workspace.test_dispatch import COMMANDS, HOME, INVOKE, bootstrap, factory, sign_in

COMMAND = "inventory.homeStatus"
DRIVE = "/work/capture/drive"
NOW = 1_800_000_000


def write_log(root, repeats):
    lines = [
        f"2026-01-01 01:00:{n:02},000  ERROR     cyber-controller  "
        "The selected pywebview shell could not start; private-detail\n"
        for n in range(repeats)
    ]
    lines.append("2026-01-01 01:01:00,000  WARNING   cyber-controller  "
                 "Browser did not open (private-location)\n")
    lines.append("2026-01-01 01:02:00,000  ERROR     other  Fatal error in UI\n")
    lines.append("2026-01-01 01:03:00,000  ERROR     cyber-controller  Fatal error in UI")
    (root / log_files.NAME).write_bytes("".join(lines).encode())


@contextmanager
def desktop(root):
    usage = SimpleNamespace(free=128 * 1024**2)
    with (
        patch("socket.socket.connect", side_effect=AssertionError),
        patch("socket.getaddrinfo", side_effect=AssertionError),
        patch("subprocess.Popen", side_effect=AssertionError),
        patch("serial.Serial.open", side_effect=AssertionError),
        patch("serial.tools.list_ports.comports", side_effect=AssertionError),
        patch("src.core.sdr.discovery.list_receivers", side_effect=AssertionError),
        patch.object(log_files, "folder", return_value=str(root)),
        patch("src.ui.web.workspace.handlers.parity_home_status.time", return_value=NOW),
        factory() as app,
        patch.object(service.shutil, "disk_usage", return_value=usage),
    ):
        app.config["WORKSPACE_ENABLED"] = True
        field = app.extensions["cc_field"]
        field.health = lambda: {}
        store = SessionStore(root)
        ledger = Ledger(root / "ledger.json")
        owner = ReceiverOwner()
        drive = service.build(field)
        feed = BoardInput()
        field._services.update(
            drive_store=store, survey=Front(store, None, ""), drive=drive, receiver_owner=owner,
            boards=BoardSource(feed, field.hub, field.device_manager),
            position=SimpleNamespace(status=lambda: dict(usable=False, age_seconds=123)),
            alert_watch=DriveWatch(field.hub, field.load_settings, root, front=Front(store, None, "")),
            uploads=UploadQueue(ledger, {}, field.audit, {}),
        )
        write_log(root, 2)
        client, headers = sign_in(app)
        work = app.extensions["cc_runtime_work"]
        with ExitStack() as cleanup:
            cleanup.callback(work.reserve("private-label", kind="backup", target="private-target"))
            cleanup.callback(drive.cancel_all)
            yield SimpleNamespace(client=client, headers=headers, drive=drive, ledger=ledger,
                                  owner=owner, usage=usage, root=root, field=field,
                                  cleanup=cleanup, work=work)


def change(desk):
    desk.cleanup.callback(desk.work.reserve("private-job", kind="board", must_finish=True))
    desk.usage.free = 64 * 1024**2
    desk.ledger.set("private-file", "wigle", PENDING, "private-note", "")
    desk.owner.claim("rtlsdr:private-serial", "reader")
    desk.owner.claim("rtlsdr:private-serial", "reader", share=True)
    write_log(desk.root, 27)
    return desk.drive.start({"sources": ["boards"], "boards": {"ports": ["USB-A"]}}).id


def event(desk, limit=20):
    _, boot, _ = bootstrap(desk.client)
    registry = desk.client.get(COMMANDS).json
    item, = (row for row in registry["commands"] if row["id"] == COMMAND)
    assert item["dangerClass"] == ["READ"] and item["confirmation"] == "none"
    assert COMMAND not in registry["disabled"] and "fixture" not in boot["capabilities"]
    return dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                registryRevision=registry["revision"], request={"limit": limit})


def read(desk, limit=20):
    response = desk.client.post(INVOKE, headers=desk.headers, json=event(desk, limit))
    assert response.status_code == 200, response.json
    assert b"private-" not in response.data
    return response.json["result"]


def test_recording_leases_storage_queue_and_jobs(tmp_path):
    with desktop(tmp_path) as desk:
        first = read(desk)
        assert first["drive"] == {"active": False}
        assert first["receivers"] == [] and first["uploads"]["waiting"] == []
        assert first["freeBytes"] == 128 * 1024**2
        assert first["jobs"] == [{"kind": "backup", "label": "Backup", "mustFinish": False}]
        assert not desk.drive.running()
        record = change(desk)
        second = read(desk)
        assert second["jobsComplete"]
        assert {row["kind"] for row in second["jobs"]} == {"backup", "work", "drive", "alert_watch"}
        assert second["drive"]["id"] == record
        assert second["drive"]["state"] == "waiting"
        assert second["drive"]["positionAge"] == 123
        assert second["freeBytes"] == 64 * 1024**2
        receiver, = second["receivers"]
        assert receiver["kind"] == "rtlsdr" and receiver["leases"] == 2
        waiting, = second["uploads"]["waiting"]
        assert waiting["services"] == {"wigle": "pending"} and not waiting["ready"]
        assert desk.drive.running() and not desk.field.service("uploads").running()


def test_launcher_repeats_are_bounded_and_redacted(tmp_path):
    with desktop(tmp_path) as desk:
        result = read(desk)
        assert result["observedAt"] == NOW
        browser, desktop_fault = result["faults"]
        assert browser["stage"] == "browser" and len(browser["times"]) == 1
        assert desktop_fault["stage"] == "desktop" and len(desktop_fault["times"]) == 2
        assert "pywebview" in desktop_fault["error"]
        assert browser["error"] == "Browser did not open"
        with (tmp_path / log_files.NAME).open("ab") as log:
            log.write(b"\n2026-01-01 01:02:01,000  ERROR     cyber-controller  "
                      b"Qt desktop UI startup import failed (private-name)\n")
        groups = [g for g in read(desk)["faults"] if g["stage"] == "desktop"]
        assert [len(g["times"]) for g in groups] == [1, 2]
        assert groups[0]["error"] != groups[1]["error"]
        write_log(tmp_path, 27)
        for limit in (5, 20):
            result = read(desk, limit)
            times = [t for group in result["faults"] for t in group["times"]]
            assert times == [r["at"] for r in log_files.launcher_faults()[:limit]]
            assert len(times) == limit


def test_launcher_never_reads_past_its_window_or_counts_incomplete_lines(tmp_path):
    with desktop(tmp_path) as desk:
        path = tmp_path / log_files.NAME
        with path.open("ab") as log:
            log.write(b"\n" + b"x" * log_files._FAULT_BYTES + b"\n")
        assert read(desk)["faults"] == []
        with patch.object(log_files, "folder", return_value=str(tmp_path / "missing")):
            assert read(desk)["faults"] is None


def test_missing_evidence_is_unknown(tmp_path):
    with desktop(tmp_path) as desk:
        for name in ("drive", "uploads", "receiver_owner"):
            desk.field._services.pop(name)
            desk.field._failed[name] = (float("inf"), "Build failed")
        with patch.object(service.shutil, "disk_usage", side_effect=OSError):
            result = read(desk)
        for key in ("drive", "uploads", "receivers", "freeBytes"):
            assert result[key] is None
        assert result["faults"]


def test_refuse_expired_document_bad_limit_and_foreign_request(tmp_path):
    with desktop(tmp_path) as desk:
        data = event(desk)
        post = desk.client.post
        assert post(INVOKE, json=data).status_code == 403
        forwarded = desk.headers | {"Forwarded": "for=192.0.2.1"}
        assert post(INVOKE, json=data, headers=forwarded).status_code == 403
        for request in ({"limit": 21}, {"limit": True}, {"limit": 5, "path": "other"}):
            assert post(INVOKE, headers=desk.headers,
                        json=data | dict(request=request)).status_code in (400, 409)
        for _ in range(4):
            bootstrap(desk.client)
        assert post(INVOKE, headers=desk.headers, json=data).status_code == 409
        assert not desk.drive.running()


def browser_session(desk):
    record = None
    for line in sys.stdin:
        request = json.loads(line)
        path = request["path"]
        if path == INVOKE:
            body = request["body"]
            command = json.loads(body)["id"]
            assert command in {COMMAND, "drive.monitor", "drive.preflight", "drive.summary",
                               "drive.begin"}
            if request.get("input") == "busy":
                record = change(desk)
            elif request.get("input") == "more":
                desk.usage.free = 96 * 1024**2
                write_log(desk.root, 8)
            elif request.get("input") == "expired":
                for _ in range(4):
                    bootstrap(desk.client)
            headers = request["headers"]
            assert "x-workspace-confirm" not in headers
            response = desk.client.post(path, headers=headers, data=body)
            assert desk.drive.running() == bool(record)
            if command == "drive.begin":
                assert response.status_code == 428
        else:
            assert path in (HOME, DRIVE, COMMANDS, "/api/work/describe?page=inventory") or path.startswith("/work/assets/")
            response = desk.client.get(path, headers=request["headers"])
        with response:
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)


if __name__ == "__main__":
    with redirect_stderr(StringIO()), TemporaryDirectory() as folder, desktop(Path(folder)) as page:
        browser_session(page)
