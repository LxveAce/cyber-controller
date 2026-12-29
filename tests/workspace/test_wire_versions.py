"""Offline reads of the running build, installation receipt and completed checks."""

import json
import sys
from contextlib import ExitStack, contextmanager, redirect_stderr
from datetime import datetime, timezone
from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from src import version
from src.core import install, update_checker
from src.core.device_manager import DeviceManager
from src.ui.web import update_install_api
from src.ui.web.app import create_app
from src.ui.web.update_runtime import UpdateAvailability, WebRuntimeCleanup
from tests.workspace.test_dispatch import COMMANDS, INVOKE, OfflineField, bootstrap, sign_in

PAGE = "/work/settings/updates"
COMMAND = "updates.status"


def complete(desk, minute, releases):
    checker = desk.checker
    desk.fetch.assert_not_called()
    desk.clock.return_value = datetime(2025, 1, 1, 12, minute, tzinfo=timezone.utc)
    desk.fetch.side_effect = [releases]
    with checker._lock:
        pending = checker._new_operation_locked()
    checker._do_check_cycle(pending.operation_id)
    desk.fetch.assert_called_once_with()
    assert checker.latest_completed().operation_id == pending.operation_id
    desk.fetch.reset_mock()


def change(desk):
    desk.marker.return_value = "private-record"
    desk.receipt.phase = "failed"
    desk.receipt.error = "private-detail"
    complete(desk, 10, [dict(tag_name="v4.1.0", draft=False)])
    complete(desk, 29, OSError("private-network"))


@contextmanager
def desktop(current="2.0.0"):
    with ExitStack() as stack:
        denied = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            "socket.socket.connect", "socket.getaddrinfo", "subprocess.Popen",
            "serial.Serial.open", "serial.tools.list_ports.comports",
            "src.core.device_manager.DeviceManager.scan_ports",
            "src.core.device_manager.DeviceManager.open_connection",
            "src.core.update_checker.UpdateChecker.start",
            "src.core.update_checker.UpdateChecker.request_operation",
            "src.ui.web.update_install_api._start",
            "src.core.self_update.stage", "src.core.self_update.apply",
        )]
        stack.enter_context(patch("src.security.win_acl._run_icacls", return_value=False))
        stack.enter_context(patch("platform.node", return_value="offline"))
        stack.enter_context(patch("socket.gethostname", return_value="offline"))
        stack.enter_context(patch.object(version, "__version__", current))
        stack.enter_context(patch.object(install, "__version__", current))
        stack.enter_context(patch.object(install, "_last_reconciliation", None))
        stack.enter_context(patch.object(install, "has_existing_state", return_value=True))
        marker = stack.enter_context(patch.object(install, "installed_version", return_value=current))
        receipt = update_install_api.Install()
        stack.enter_context(patch.object(update_install_api, "Install", return_value=receipt))
        clock, fetch = MagicMock(), MagicMock()
        checker = update_checker.UpdateChecker(current, enabled=False, fetch=fetch, wall_clock=clock)
        availability = UpdateAvailability(checker)
        with redirect_stderr(StringIO()):
            app, _ = create_app(DeviceManager(), MagicMock(), MagicMock(), MagicMock(),
                                desktop_token="one-use", host_shell_loopback=True,
                                availability=availability, field=OfflineField)
        stack.callback(app.extensions["cc_finish_close"])
        stack.callback(app.extensions["cc_begin_close"])
        owner = WebRuntimeCleanup(None, None)
        owner.checker = checker
        owner.attach_app(app)
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        marker.reset_mock()
        yield SimpleNamespace(app=app, client=client, headers=headers, checker=checker,
                              marker=marker, receipt=receipt, clock=clock, fetch=fetch)
        fetch.assert_not_called()
        for operation in denied:
            operation.assert_not_called()


def event(desk):
    _, boot, _ = bootstrap(desk.client, PAGE)
    book = desk.client.get(COMMANDS).json
    item, = (row for row in book["commands"] if row["id"] == COMMAND)
    assert item["dangerClass"] == ["READ"] and item["confirmation"] == "none"
    assert "fixture" not in boot["capabilities"] and COMMAND not in book["disabled"]
    return dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                registryRevision=book["revision"], request={})


def read(desk):
    response = desk.client.post(INVOKE, json=event(desk), headers=desk.headers)
    assert response.status_code == 200
    assert b"private-" not in response.data
    return response.json["result"]


def test_installed_build_without_a_check():
    for running in ("2.0.0", "3.1.0-beta.2"):
        with desktop(running) as desk:
            data = read(desk)
            assert data["version"] == running
            assert data["installation"] == dict(current=running, recorded=running,
                                                outcome="same", warning=None)
            assert data["install"]["build"] == "source"
            assert data["update"] is None and data["last_reliable"] is None
            desk.marker.return_value = "5.0.0"
            assert read(desk)["installation"]["outcome"] == "downgrade"


def test_cached_attempt_keeps_last_answer_and_verification_separate():
    with desktop() as desk:
        complete(desk, 0, [dict(tag_name="v2.0.0", prerelease=False, draft=False)])
        assert read(desk)["update"]["status"] == "UP_TO_DATE"
        change(desk)
        data = read(desk)
        assert data["installation"]["outcome"] == "unknown"
        assert data["installation"]["recorded"] == "[withheld]"
        assert data["install"]["phase"] == "failed"
        assert data["update"]["reason"] == "offline"
        answer = data["last_reliable"]
        assert answer["latest_tag"] == "v4.1.0" and answer["behind"] == 1
        assert answer["refused_by"] == "prerelease"
        assert answer["checked_at"] == desk.checker.latest_answered().result.checked_at
        assert answer["latest_url"] == "[withheld]"
        complete(desk, 30, [{}])
        data = read(desk)
        assert data["update"]["reason"] == "payload"
        assert data["last_reliable"] == answer


def test_unsaved_version_keeps_the_prior_record_in_the_reply():
    with desktop() as desk:
        desk.marker.return_value = "1.9.0"
        with patch.object(install, "record_version", return_value=False):
            install.reconcile("2.0.0")
        assert read(desk)["installation"] == dict(
            current="2.0.0", recorded="1.9.0", outcome="record_failed",
            warning="The installed version could not be saved. Check that the data folder is writable.",
        )


def test_refusal_precedes_both_reads():
    with desktop() as desk:
        call = event(desk)
        assert desk.app.test_client().post(INVOKE, json=call).status_code == 401
        assert desk.client.post(INVOKE, json=call).status_code == 403
        completed = desk.checker.latest_completed
        with patch.object(desk.checker, "latest_completed", wraps=completed) as checks:
            for changes in (dict(revision=call["revision"] + 1), dict(registryRevision="old"),
                            dict(request={"check": True})):
                response = desk.client.post(INVOKE, json=call | changes, headers=desk.headers)
                assert response.status_code == 409 and "result" not in response.json
            checks.assert_not_called()
            desk.marker.assert_not_called()


def exchange(desk, message):
    if "change" in message:
        change(desk)
    if "staged" in message:
        desk.marker.return_value = "1.9.0"
        desk.receipt.phase = "staged"
        desk.receipt.tag = "v4.2.0"
        complete(desk, 30, [dict(tag_name=desk.receipt.tag, draft=False, prerelease=False)])
    if "refused" in message:
        with patch.object(install, "record_version", return_value=False):
            return install.reconcile("2.0.0")
    if "reads" in message:
        return desk.marker.call_count
    if "evidence" in message:
        return [view.result.__dict__ for view in (desk.checker.latest_completed(),
                                                  desk.checker.latest_answered())]
    path = message["path"]
    assert path in (PAGE, COMMANDS, INVOKE, "/api/work/describe?page=updates") or path.startswith("/work/assets/")
    response = desk.client.open(path, method=message["method"], data=message["body"],
                                headers=message["headers"])
    return dict(status=response.status_code, contentType=response.content_type,
                body=response.get_data(as_text=True))


if __name__ == "__main__":
    with desktop() as session:
        complete(session, 0, [dict(tag_name="v2.0.0", draft=False, prerelease=False)])
        for line in sys.stdin:
            print(json.dumps(exchange(session, json.loads(line))), flush=True)
