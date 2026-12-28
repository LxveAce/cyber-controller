import json
import sys
from contextlib import ExitStack, contextmanager, redirect_stderr
from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine, FlashOutcome
from src.core.port_arbitration import PortArbiter
from src.models.device import Device
from src.ui.web.app import create_app
from tests.workspace.test_dispatch import COMMANDS, INVOKE, OfflineField, bootstrap, sign_in

PAGE = "/work/devices/firmware?pane=jobs"
REFRESH = "firmware-jobs.refresh"
CANCEL = "firmware-jobs.cancel"
STOP = "firmware-jobs.stop"


@contextmanager
def desktop():
    with ExitStack() as stack:
        blocked = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            "socket.socket.connect", "socket.getaddrinfo", "subprocess.Popen", "serial.Serial.open",
            "src.core.device_manager.DeviceManager.scan_ports",
            "src.core.device_manager.DeviceManager.open_connection",
            "src.core.device_manager.DeviceManager.close_connection",
            "src.ui.web.server_lifecycle.WorkTracker.dispatch",
        )]
        stack.enter_context(patch("src.security.win_acl._run_icacls", return_value=False))
        arbiter = PortArbiter()
        manager = DeviceManager(arbiter=arbiter)
        for port in ("USB-A", "USB-B", "USB-C"):
            manager.add_device(Device(port, serial_number="private-number"))
        engine = FlashEngine(arbiter=arbiter)
        busy = stack.enter_context(patch.object(engine, "is_port_busy", wraps=engine.is_port_busy))
        cancel = stack.enter_context(patch.object(engine, "cancel", wraps=engine.cancel))
        status = stack.enter_context(patch.object(engine, "close_work", wraps=engine.close_work))
        hub = CrossCommHub(manager, busy=engine.is_port_busy, defer=True)
        with redirect_stderr(StringIO()):
            app, io = create_app(manager, engine, MagicMock(), MagicMock(), desktop_token="one-use",
                                 host_shell_loopback=True, field=OfflineField)
        app.config.update(WORKSPACE_ENABLED=True, cc_hub=hub)
        stack.callback(app.extensions["cc_finish_close"])
        stack.callback(app.extensions["cc_begin_close"])
        client, headers = sign_in(app)
        yield SimpleNamespace(app=app, engine=engine, manager=manager, client=client,
                              headers=headers, busy=busy, cancel=cancel, status=status, io=io)
    for operation in blocked:
        operation.assert_not_called()


def event_for(desk):
    _, boot, _ = bootstrap(desk.client, PAGE)
    snapshot = desk.client.get(COMMANDS).json
    assert boot["scope"] == "firmware-jobs" and not boot["capabilities"].get("fixture")
    assert {REFRESH, CANCEL, STOP}.isdisjoint(snapshot["disabled"])
    # Starts have their own tests (test_wire_firmware_run.py). The queue is a list on the page.
    ids = {item["id"] for item in snapshot["commands"]} | set(snapshot["disabled"])
    assert ids.isdisjoint("firmware-jobs." + name for name in
                          ("flash", "add", "queue", "clear", "up", "down"))
    return dict(id=REFRESH, request={}, documentId=boot["documentId"],
                revision=boot["revision"], registryRevision=snapshot["revision"])


def post(desk, event, **changes):
    return desk.client.post(INVOKE, headers=desk.headers, json=event | changes)


def test_port_preflight_and_job_phases_preserve_reservations():
    with desktop() as desk:
        event = event_for(desk)
        before = post(desk, event).json["result"]
        assert all(not row["busy"] for row in before["ports"])
        lease = desk.manager.port_arbiter.reserve("USB-B")
        try:
            with desk.engine._port_guard("USB-A", "erase", "aa001122"):
                assert desk.engine._writing()
                result = post(desk, event).json["result"]
                assert "private-number" not in json.dumps(result)
                writing, reserved, idle = result["ports"]
                assert writing["busy"] and writing["owners"] == ["Board job"]
                assert writing["jobs"][0]["kind"] == "erase"
                assert writing["jobs"][0]["phase"] == "writing"
                assert reserved["busy"] and not reserved["jobs"]
                assert not idle["busy"] and not idle["jobs"]
                assert desk.manager.port_arbiter.is_reserved("USB-B")
                assert desk.engine.close_work()[0]["writing"]
        finally:
            lease.close()
        assert post(desk, event).json["result"]["ports"] == before["ports"]


@pytest.mark.parametrize("command", [CANCEL, STOP])
def test_exact_work_only_and_no_forced_interruption(command):
    with desktop() as desk:
        event = event_for(desk) | dict(id=command)
        target = dict(port="USB-A", work="ab123456")
        with desk.engine._port_guard("USB-A", "flash", target["work"]):
            stop = desk.engine._here.work.stop
            missing = post(desk, event, request=target | dict(work=""))
            assert missing.status_code == 403
            assert "job ID" in missing.json["error"]
            for bad in [dict(work=""), dict(port="unknown"), dict(work="other"),
                        dict(confirm=True)]:
                assert post(desk, event, request=target | bad).status_code in (403, 409)
            desk.cancel.assert_not_called()
            mismatch = post(desk, event, request=target | dict(work="ab123457"))
            assert mismatch.json["result"]["receipt"]["error"] == "not_running"
            assert not stop.is_set()
            assert desk.engine._writing()
            refused = post(desk, event, request=target).json["result"]
            assert refused["receipt"]["error"] == "confirm_required"
            assert not stop.is_set()
        with desk.engine._port_guard("USB-A", "backup", target["work"]):
            answer = post(desk, event, request=target).json["result"]
            assert answer["receipt"] == dict(target, cancel_requested=True)
            assert desk.engine._here.work.stop.is_set()
            assert desk.engine.active_ports() == ["USB-A"]
            assert all(c.kwargs == {"meant": False} for c in desk.cancel.call_args_list)


def test_no_engine_on_denied_role_missing_csrf_or_a_closed_page_but_its_stop():
    with desktop() as desk:
        closed = event_for(desk)
        for _ in range(4):
            event = event_for(desk)
        desk.status.reset_mock()
        stop = event | dict(id=STOP, request=dict(port="USB-A", work="01234567"))
        for item in [event, stop]:
            assert desk.client.post(INVOKE, json=item).status_code == 403
            with patch("src.ui.web.gate_api.state", return_value={"locked": True}):
                assert post(desk, item).status_code == 403
        refused = post(desk, event, documentId=closed["documentId"])
        assert refused.status_code == 409 and refused.json["reopen"] is True
        assert refused.json["error"].endswith("Reopen it to continue.")
        desk.busy.assert_not_called()
        desk.status.assert_not_called()
        desk.cancel.assert_not_called()
        # The page newer pages closed keeps its stops: the exact work only, never forced.
        stopped = post(desk, stop, documentId=closed["documentId"])
        assert stopped.status_code == 200, stopped.json
        assert stopped.json["result"]["receipt"]["error"] == "not_running"
        assert [call.kwargs for call in desk.cancel.call_args_list] == [{"meant": False}]
        with patch("src.ui.web.gate_api.state", return_value={"locked": True}):
            assert post(desk, stop, documentId=closed["documentId"]).status_code == 403


@pytest.mark.parametrize("command", [CANCEL, STOP])
def test_a_stop_is_never_held_up_by_the_shared_limit_on_requests(command):
    with desktop() as desk:
        event = event_for(desk) | dict(id=command)
        target = dict(port="USB-A", work="ab123456")
        with desk.engine._port_guard("USB-A", "backup", target["work"]), \
                patch("src.security.web_auth.RateLimiter.allow", return_value=False):
            assert desk.client.post("/api/cancel", headers=desk.headers,
                                    json=target).status_code == 429
            desk.cancel.assert_not_called()
            answer = post(desk, event, request=target)
            assert answer.status_code == 200, answer.json
            assert answer.json["result"]["receipt"] == dict(target, cancel_requested=True)
            assert desk.engine._here.work.stop.is_set()
            assert [call.kwargs for call in desk.cancel.call_args_list] == [{"meant": False}]


def test_tool_release_and_unstoppable_work_remain_distinct():
    with desktop() as desk:
        event = event_for(desk)
        target = dict(port="USB-B", work="deadbeef")
        released = False
        with desk.engine._port_guard("USB-B", "flash-file", target["work"]):
            assert desk.engine._writing(stoppable=False)
            reply = post(desk, event, id=STOP, request=target).json["result"]
            assert reply["receipt"]["error"] == "cannot_stop"
            assert not desk.engine._here.work.stop.is_set()
            tool = SimpleNamespace(gone=lambda: released, close=MagicMock())
            desk.engine._here.work.held.append(tool)
        try:
            held = post(desk, event).json["result"]["ports"][1]
            assert held["busy"] and held["jobs"][0]["phase"] == "unknown"
            assert held["owners"] == ["Board tool (release unconfirmed)"]
            tool.close.assert_not_called()
        finally:
            released = True
            assert not desk.engine.held_ports()
        tool.close.assert_called_once()


def exchange(desk, data):
    path = data["path"]
    assert path.startswith("/work/assets/") or path in (
        PAGE, COMMANDS, INVOKE, "/static/vendor/socket.io.min.js", "/api/work/describe?page=firmware")
    if path == INVOKE:
        response = desk.client.post(path, headers=data["headers"], data=data["body"])
    else:
        response = desk.client.get(path, headers=data["headers"])
    with response:
        return dict(status=response.status_code, contentType=response.content_type,
                    body=response.get_data(as_text=True))


def browser():
    with desktop() as desk, ExitStack() as running:
        lease = desk.manager.port_arbiter.reserve("USB-A")
        running.callback(lease.close)
        running.enter_context(desk.engine._port_guard("USB-B", "flash", "1234abcd"))
        for line in sys.stdin:
            data = json.loads(line)
            if "auth" in data:
                peer = desk.io.test_client(desk.app, flask_test_client=desk.client,
                                           auth=data["auth"])
                assert peer.is_connected()
                running.callback(peer.disconnect)
                result = {}
            elif "progress" in data:
                event = dict(port="USB-B", flash="1234abcd", percent=data["progress"],
                             message="private-output", path="private-file")
                if data["progress"] == 100:
                    outcome = FlashOutcome(ok=True)
                    event.update(done=True, success=outcome.ok, wrote=outcome.wrote,
                                 verified=outcome.verified)
                desk.io.emit("flash_progress", event)
                result = peer.get_received()[0]
            elif "burst" in data:
                for index in range(126):
                    desk.io.emit("backup_progress", dict(port="USB-C", work="abcd1234",
                                                         percent=index % 100, timestamp=index))
                result = peer.get_received()
            elif "replace" in data:
                desk.manager.add_device(Device("USB-B", serial_number="replacement"))
                result = {}
            elif "counts" in data:
                result = dict(busy=desk.busy.call_count, status=desk.status.call_count,
                              cancel=desk.cancel.call_count,
                              stop=desk.engine._here.work.stop.is_set())
            else:
                result = exchange(desk, data)
            print(json.dumps(result), flush=True)


if __name__ == "__main__":
    browser()
