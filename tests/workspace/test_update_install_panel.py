"""Exercise the signed-in Updates panel against local release bytes and an inert close hold."""

import json
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import pytest
from flask import request

from src import version
from src.core import self_update as su
from src.core import updater
from src.ui.web import update_install_api as api
from tests.workspace.bench import Bench
from tests.workspace.test_update_upkeep import desktop

READ = "updates.installState"
RELEASE = "updates.release"
DISMISS = "updates.dismissNotice"
DOWNLOAD = "updates.download"
RESTART = "updates.restart"
BACK = "updates.rollback"
TAG = "v9.1.0"
RUNNING = version.__version__


@contextmanager
def installed(root):
    receipt = api.Install()
    with (patch.object(api, "Install", return_value=receipt),
          patch.object(su, "platform_key", return_value="windows-x64"),
          patch.object(su, "is_frozen", return_value=True),
          desktop(root, manual_cooldown_seconds=0) as desk):
        desk.app.extensions["cc_workspace_host"] = "webview"
        desk.hold = desk.app.extensions["cc_close_hold"]
        desk.hold.on_safe(lambda: None)
        desk.hold.end_now = Mock(side_effect=AssertionError("forced close"))
        desk.receipt = receipt
        desk.notice = Path(su.failed_update_marker())
        desk.notice.write_text("update did not apply private-reason", encoding="utf-8")
        desk.posts = []
        desk.release["html_url"] = updater.RELEASES_PAGE + "/tag/" + TAG
        complete(desk)

        def record(view):
            def wrapped():
                desk.posts.append((request.path, request.json))
                return view()
            return wrapped

        for name, view in desk.app.view_functions.items():
            if name.startswith("update_install_") and name != "update_install_state":
                desk.app.view_functions[name] = record(view)
        yield desk
        desk.hold.end_now.assert_not_called()


def complete(desk):
    check = desk.checker.request_operation().view
    assert desk.checker.wait_operation(check.runtime_id, check.operation_id, 5).phase == "completed"


@pytest.fixture
def desk(tmp_path):
    with installed(tmp_path) as session:
        session.page = Bench(session.client, "updates")
        yield session


def test_operator_can_review_release_and_dismiss_only_the_notice(desk):
    page = desk.page
    disabled = page.snapshot()["disabled"]
    assert RELEASE not in disabled, disabled.get(RELEASE)
    state = page.send(READ)
    assert state.state == "done", state
    assert state.result == page.send(READ).result
    assert desk.calls == 1 and not desk.posts
    assert "private-reason" not in str(state.result)
    assert state.result["offered"] == TAG
    result = page.send(state.result["release"])
    assert result.result["address"] == desk.release["html_url"]
    assert result.result["address"] in result.review and "GitHub" in result.review
    assert "Only the notice goes" in page.send(state.result["dismiss"], confirm=False).review
    assert not desk.posts and desk.notice.exists()
    before = desk.file.read_bytes()
    assert page.send(state.result["dismiss"]).state == "done"
    assert not desk.notice.exists() and desk.file.read_bytes() == before
    assert desk.posts == [("/api/updates/install/notice", {})]
    assert page.send(READ).result["dismiss"] is None


def test_no_offer_uses_release_list_and_takes_no_address(desk):
    desk.error = "offline"
    complete(desk)
    send = desk.page.send
    result = send(READ).result
    assert result["offered"] is None
    assert send(result["release"]).result == {"address": updater.RELEASES_PAGE}
    assert send(RELEASE, tag="https://example.invalid/").code == "invalid"
    assert send(RELEASE, tag="releases", address="elsewhere").state == "refused"
    assert desk.calls == 2 and desk.posts == []


def test_read_masks_local_errors_and_withholds_them_elsewhere(desk, monkeypatch):
    desk.receipt.phase = "failed"
    desk.receipt.tag = TAG
    desk.receipt.error = f"No space left on device: {desk.file}"
    response = desk.page.send(READ)
    assert response.again is None and response.expires is None
    assert "No space left on device" in response.result["said"]
    assert str(desk.file.parent) not in response.result["said"]
    for name, value in [("local_only", False), ("behind_proxy", True)]:
        with monkeypatch.context() as patcher:
            patcher.setattr(desk.app.extensions["cc_field"], name, value)
            result = desk.page.send(READ).result
            assert result["phase"] == "failed"
            assert result["said"] == "Open Updates on the computer running the app for the reason."
            assert "No space" not in str(result) and "$offer" not in str(result)
            assert desk.page.send(DISMISS, tag=RUNNING).state == "refused"
    assert desk.posts == []


def test_viewer_sees_notice_without_its_contents_or_actions(desk):
    with patch("src.ui.web.gate_api.state", return_value={"locked": True}):
        state = desk.page.send(READ).result
        assert "private-reason" not in str(state) and "$offer" not in str(state)
        assert state["notApplied"] == api.NOT_APPLIED["update"]
        assert desk.page.send(RELEASE, tag=TAG).state == "refused"


def test_refresh_tracks_progress_and_leaves_the_notice(desk):
    desk.receipt.phase = "downloading"
    desk.receipt.tag = TAG
    desk.receipt.progress = {"done": 20, "total": 80}
    reply = desk.page.send(READ)
    assert (reply.again, reply.expires) == (1, 5)
    assert reply.result["progress"] == "20 of 80 bytes."
    assert reply.result["notApplied"] == api.NOT_APPLIED["update"]
    assert reply.result["dismiss"] and "private-reason" not in str(reply.result)
    assert desk.calls == 1 and desk.posts == []


def test_failed_notice_removal_is_not_reported_as_success(desk):
    with patch.object(su, "clear_failed_update"):
        response = desk.page.send(desk.page.send(READ).result["dismiss"])
    assert response.state == "unknown" and desk.notice.exists()
    assert desk.posts == [("/api/updates/install/notice", {})]


if __name__ == "__main__":
    from tests.workspace.panel_shell import respond

    with TemporaryDirectory() as folder, installed(Path(folder)) as session:
        for line in sys.stdin:
            event = json.loads(line)
            answer = session.posts if "tell" in event else respond(session.client, event)
            print(json.dumps(answer), flush=True)
