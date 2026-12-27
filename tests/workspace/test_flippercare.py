import json
import secrets
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from src.core import flash_core, qflipper_tool, tool_process
from src.core.storage import paths
from src.security import win_acl
from tests.workspace.bench import Bench
from tests.workspace.test_dispatch import factory, sign_in

PREFIX = "accessories.flipper."
OPS = ("install", "backup", "restore", "update", "erase", "wipe")
UNKNOWN = "Device state unknown. Reconnect and check before retrying."


@contextmanager
def opened(root):
    cli = root / "private-cli"
    cli.write_bytes(b"fake")
    state = SimpleNamespace(root=root / "flipper-backups", cli=cli, starts=[], holds=[],
                            code=0, gone=True, save=True, lines=[])
    kept = paths.kept

    def run(command, capture, *, result):
        assert result
        state.starts.append(list(command))
        state.holds.append(app.extensions["cc_runtime_work"].snapshot())
        capture(tool_process.CommandEcho("private command"))
        for line in state.lines:
            capture(line)
        if "backup" in list(command) and state.save:
            (Path(list(command)[-1]) / "private-data").write_bytes(b"saved")
        return flash_core.StreamResult(state.code, state.gone)

    with (
        patch.dict("os.environ", CC_WEB_USER="test", CC_WEB_PASS=secrets.token_urlsafe()),
        patch("socket.socket.connect", side_effect=AssertionError),
        patch("serial.Serial.open", side_effect=AssertionError),
        patch("subprocess.Popen", side_effect=AssertionError),
        patch.object(paths, "kept", lambda name: state.root if name == "flipper-backups" else kept(name)),
        patch.object(qflipper_tool, "find_qflipper",
                     return_value=qflipper_tool.QFlipperTools(str(cli), None, "PATH")) as state.find,
        patch.object(qflipper_tool, "can_provision", return_value=True) as state.can,
        patch.object(qflipper_tool, "provision_qflipper", return_value=str(cli)) as state.install,
        patch.object(flash_core, "_run_stream", run),
        factory() as app,
        patch.object(win_acl, "secure_dir", return_value=win_acl.Protection("", True, False)) as state.acl,
    ):
        app.config.update(WORKSPACE_ENABLED=True, TESTING=True)
        app.extensions["cc_field"].audit = Mock()
        state.client, state.headers = sign_in(app)
        state.bench = Bench(state.client, "accessories")
        yield state


@pytest.fixture
def desk(tmp_path):
    with opened(tmp_path) as state:
        yield state


@pytest.mark.parametrize("op", OPS)
def test_review_before_start(desk, op):
    if op == "install":
        desk.find.return_value = qflipper_tool.QFlipperTools(None, None, "")
    if op == "restore":
        assert desk.bench.send(PREFIX + "backup").state == "done"
        desk.starts.clear()
        target = rows(desk)[0]["restore"]
    else:
        target = PREFIX + op
    review = desk.bench.send(target, confirm=False)
    assert review.status == 428, review
    assert not desk.starts and not desk.install.called
    assert "private-" not in review.review
    if op == "install":
        assert "65 MB" in review.review
    else:
        assert "Disconnect other Flippers. Check the one attached before confirming." in review.review
    done = desk.bench.send(target)
    assert done.state == "done", done
    assert "private" not in str(done.result)
    if op == "install":
        desk.install.assert_called_once()
    else:
        assert done.result["outcome"] == "Tool finished."
        assert len(desk.starts) == 1 and all(desk.holds)
        assert not desk.client.application.extensions["cc_runtime_work"].snapshot()
        assert ("release" if op == "update" else op) in desk.starts[0]


def rows(desk):
    result = desk.bench.send(PREFIX + "backups")
    assert result.state == "done", result
    return result.result["rows"]["rows"]


def test_catalogue_and_local_access(desk):
    snapshot = desk.bench.snapshot()["commands"]
    for op in (*OPS, "backups"):
        item = next(c for c in snapshot if c["id"] == PREFIX + op)
        assert item["roles"] == ["operator"]
        assert item["hosts"] == ["browser", "webview", "qtwebengine"]
        assert item["prerequisites"][0]["capability"] == "local"
        danger = "ERASES" if op in ("erase", "wipe") else "WRITES"
        assert item["dangerClass"] == (["READ"] if op == "backups" else [danger])
        assert item["menuPath"] == ["Tools", "Devices", "Accessories", "Flipper Zero", item["label"]]
        assert not {"path", "op", "channel"} & item["requestSchema"].keys()
    with patch("src.ui.web.gate_api.state", return_value={"locked": True}):
        for op in (*OPS, "backups"):
            assert desk.bench.send(PREFIX + op).state == "refused"
    for op in OPS:
        assert desk.bench.send(PREFIX + op, path="other", channel="dev", op="wipe").state == "refused"
    assert not desk.starts and not desk.install.called


@pytest.mark.parametrize("reason", ["No network", "SHA-256 mismatch", "CLI did not start"])
def test_check_install_and_retry_are_separate(desk, reason):
    assert desk.bench.send(PREFIX + "install").state == "refused"
    desk.find.return_value = qflipper_tool.QFlipperTools(None, "private-gui", "PATH")
    desk.can.return_value = False
    assert "manually" in desk.bench.send(PREFIX + "install").reason
    assert "unavailable" in desk.bench.send(PREFIX + "update").reason
    desk.can.return_value = True
    desk.install.side_effect = OSError(rf"{reason} in C:\private-folder\test.zip")
    failed = desk.bench.send(PREFIX + "install")
    assert "Nothing was installed." in failed.result["outcome"]
    assert reason in failed.result["outcome"]
    assert UNKNOWN not in str(failed.result)
    assert "private" not in str(failed.result)
    desk.install.assert_called_once()
    assert desk.bench.send(PREFIX + "status").result["cli"] is False
    assert not desk.starts


@pytest.mark.parametrize("code,gone", [(0, False), (2, True), (tool_process.TIMED_OUT, True),
                                       (tool_process.CANCELLED, True), (127, True)])
def test_no_second_try_on_an_uncertain_write(desk, code, gone):
    desk.code, desk.gone = code, gone
    reply = desk.bench.send(PREFIX + "wipe")
    assert reply.result["outcome"] == UNKNOWN
    assert reply.result["wrote"] is None
    assert reply.result["exit"] == (None if isinstance(code, tool_process.Cut) else code)
    assert len(desk.starts) == 1
    assert "including firmware and internal storage" in reply.review
    assert "microSD card stays" in reply.review and "No finished backup" in reply.review


def test_not_started_and_busy(desk):
    with qflipper_tool.the_flipper("other"):
        assert "busy" in desk.bench.send(PREFIX + "backup").reason
    assert not desk.root.exists() and not desk.starts
    desk.code = tool_process.NOT_STARTED
    answer = desk.bench.send(PREFIX + "erase")
    assert answer.result["wrote"] is False and answer.result["exit"] is None
    assert answer.result["outcome"] == "Tool did not start."
    assert "Firmware stays" in answer.review and "No finished backup" in answer.review


def test_interrupted_and_empty_copies_are_distinct_and_not_restorable(desk):
    desk.code = tool_process.TIMED_OUT
    failed = desk.bench.send(PREFIX + "backup")
    assert "Not finished" in failed.result["outcome"] and failed.result["wrote"] is False
    assert "USB" in failed.result["nextCheck"] and UNKNOWN not in str(failed.result)
    desk.code, desk.save = 0, False
    assert "No data" in str(desk.bench.send(PREFIX + "backup").result)
    empty, partial = rows(desk)
    assert partial["size"] == 5 and empty["size"] == 0
    assert empty["id"] != partial["id"]
    for row in (empty, partial):
        assert row["restore"] is None and row["status"] == "Not finished"
        assert desk.bench.send(PREFIX + "restore", key=row["id"]).state == "refused"
    assert len(desk.starts) == 2 and len(list(desk.root.iterdir())) == 2


def test_only_an_unchanged_finished_copy_of_this_document_can_be_restored(desk):
    desk.bench.send(PREFIX + "backup")
    saved, = rows(desk)
    assert saved["status"] == "Finished" and saved["size"] == 5
    for op in ("erase", "wipe"):
        assert saved["date"] in desk.bench.send(PREFIX + op, confirm=False).review
    assert Bench(desk.client, "accessories").send(saved["restore"]).state == "refused"
    data = Path(desk.starts[0][-1]) / "private-data"
    after_challenge(desk, saved["restore"], lambda: data.write_bytes(b"other"))
    changed, = rows(desk)
    assert changed["status"] == "Not finished" and changed["restore"] is None
    assert len(desk.starts) == 1


def after_challenge(desk, target, change):
    post = desk.client.post

    def press(*args, **kwargs):
        reply = post(*args, **kwargs)
        if reply.status_code == 428:
            change()
        return reply

    with patch.object(desk.client, "post", press):
        answer = desk.bench.send(target)
    assert answer.review and answer.state == "refused", answer


def test_changed_cli_and_disconnection_cancel_review(desk):
    after_challenge(desk, PREFIX + "update", lambda: desk.cli.write_bytes(b"edit"))
    devices = desk.client.application.extensions["cc_field"].device_manager
    after_challenge(desk, PREFIX + "erase", lambda: setattr(devices._devices["USB-A"], "connected", False))
    assert not desk.starts


def test_change_after_admission_is_caught_under_the_device_lock(desk):
    original = qflipper_tool.the_flipper

    @contextmanager
    def changed(label):
        with original(label):
            desk.cli.write_bytes(b"changed")
            yield

    with patch.object(qflipper_tool, "the_flipper", changed):
        answer = desk.bench.send(PREFIX + "backup")
    assert answer.state == "refused" and not desk.starts
    assert not desk.client.application.extensions["cc_runtime_work"].snapshot()


def test_storage_failure_does_not_lock_out_erase_or_wipe(desk):
    desk.root.write_bytes(b"not a directory")
    assert desk.bench.send(PREFIX + "backup").state == "refused"
    assert not desk.starts
    for op in ("wipe", "erase"):
        answer = desk.bench.send(PREFIX + op)
        assert "Last finished backup unavailable." in answer.review and answer.state == "done"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows folder protection")
def test_failed_folder_protection_prevents_backup(desk):
    desk.acl.return_value = win_acl.Protection("", False, True)
    assert desk.bench.send(PREFIX + "backup").state == "refused"
    assert not desk.starts and not list(desk.root.iterdir())


def test_completion_record_is_written_before_releasing_the_device_and_close(desk):
    from src.ui.web.workspace.handlers import flippercare

    finish = flippercare._finish
    held = []

    def record(folder):
        held.append(desk.client.application.extensions["cc_runtime_work"].snapshot())
        with pytest.raises(qflipper_tool.FlipperBusy), qflipper_tool.the_flipper("other"):
            pytest.fail("Backup still running")
        return finish(folder)

    with patch.object(flippercare, "_finish", record):
        assert desk.bench.send(PREFIX + "backup").state == "done"
    assert len(held) == 1 and held[0] == desk.holds[0]
    assert rows(desk)[0]["restore"]


def test_mismatched_completion_record_and_linked_data_are_not_offered(desk):
    desk.bench.send(PREFIX + "backup")
    data = Path(desk.starts[0][-1])
    record = data.parent / "finished"
    original = record.read_bytes()
    record.write_bytes(b"0" * 64)
    assert rows(desk)[0]["restore"] is None
    record.write_bytes(original)
    assert rows(desk)[0]["restore"]
    (desk.root / "other").hardlink_to(data / "private-data")
    assert rows(desk)[0]["restore"] is None


def test_restore_returns_only_recent_bounded_messages_without_paths(desk):
    desk.bench.send(PREFIX + "backup")
    desk.code = 2
    desk.lines = ["first", *["progress"] * 16, "long " + "x" * 1000, "USB disconnected",
                  f'Failed to start "{desk.cli}"',
                  r'Cannot read "C:\private-folder\file.bin"', "See /mnt/private-volume/data",
                  "[error] USB connection lost"]
    result = desk.bench.send(rows(desk)[0]["restore"]).result
    assert result["outcome"] == UNKNOWN
    assert 1 <= len(result["log"]) <= 8
    assert all(len(line) <= 240 for line in result["log"])
    assert result["log"][-1] == "[error] USB connection lost"
    assert "first" not in result["log"] and "USB disconnected" in result["log"]
    assert any(line.startswith("long ") for line in result["log"])
    assert "private" not in str(result)


@pytest.mark.parametrize("op", ["install", "backup", "update", "erase"])
def test_stop_all_during_final_check_prevents_start(desk, op):
    from src.ui.web.workspace.handlers import flippercare

    if op == "install":
        desk.find.return_value = qflipper_tool.QFlipperTools(None, None, "")
    checked = flippercare._checked
    app = desk.client.application

    def stop_after_hashing(call, request):
        target = checked(call, request)
        if app.extensions["cc_runtime_work"].snapshot():
            app.extensions["cc_field"].ask_to_stop()
        return target

    with patch.object(flippercare, "_checked", stop_after_hashing):
        reply = desk.bench.send(PREFIX + op)
    assert reply.review and reply.state == "refused" and "STOP ALL" in reply.reason
    assert not desk.starts and not desk.install.called
    assert not desk.root.exists()
    assert not app.extensions["cc_runtime_work"].snapshot()


def test_stop_during_folder_preparation_is_checked_before_start(desk):
    from src.ui.web.workspace.handlers import flippercare

    protect = flippercare._private

    def stop_after_protection(root):
        protect(root)
        desk.client.application.extensions["cc_field"].ask_to_stop()

    with patch.object(flippercare, "_private", stop_after_protection):
        reply = desk.bench.send(PREFIX + "backup")
    assert reply.state == "refused" and "STOP ALL" in reply.reason
    assert not desk.starts


def test_older_install_respects_busy_and_closing(desk):
    def post():
        return desk.client.post("/api/qflipper/install", json={}, headers=desk.headers)

    with qflipper_tool.the_flipper("qFlipper install"):
        busy = post()
    assert busy.status_code == 409 and "qFlipper install" in busy.json["error"]
    desk.client.application.extensions["cc_begin_close"]()
    assert post().status_code == 503
    desk.install.assert_not_called()


def test_older_install_route_preserves_its_answers(desk):
    def post():
        return desk.client.post("/api/qflipper/install", json={}, headers=desk.headers)

    assert post().json == {"ok": True, "cli": str(desk.cli), "log": []}
    desk.install.side_effect = OSError("download stopped")
    reply = post()
    assert reply.status_code == 502
    assert reply.json == {"ok": False, "log": [], "error": "download stopped"}


if __name__ == "__main__":
    with TemporaryDirectory() as folder, opened(Path(folder)) as state:
        for line in sys.stdin:
            message = json.loads(line)
            if "tell" in message:
                if message["tell"] == "missing":
                    state.find.return_value = qflipper_tool.QFlipperTools(None, None, "")
                else:
                    assert message["tell"] == "disconnect"
                    state.code = 2
                    state.lines = ["USB disconnected", r"Cannot read C:\private-folder\data"]
                print("{}", flush=True)
                continue
            message["data"] = message.pop("body")
            response = state.client.open(**message)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)
