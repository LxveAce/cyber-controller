"""Exercise the signed-in Updates panel against local release bytes and an inert close hold."""

import hashlib
import io
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import pytest
from flask import request

from src import version
from src.core import flash_core, install, update_select, updater
from src.core import self_update as su
from src.ui.web import update_install_api as api
from src.ui.web.server_lifecycle import CloseDecision, CloseWork
from src.ui.web.workspace.handlers import update_install as panel
from tests import exe_images
from tests.workspace.bench import INVOKE, Bench
from tests.workspace.test_update_upkeep import desktop

READ = "updates.installState"
RELEASE = "updates.release"
DISMISS = "updates.dismissNotice"
DOWNLOAD = "updates.download"
RESTART = "updates.restart"
BACK = "updates.rollback"
TAG = "v9.1.0"
RUNNING = version.__version__
ASSET = update_select.expected_asset_name(TAG, "windows-x64")
BASE = updater.RELEASES_PAGE + "/download/" + TAG + "/"
IMAGE = exe_images.pe32plus()
ORIGINAL = IMAGE + b"running"
PREVIOUS = IMAGE + b"previous"
WORK = CloseWork("Flash", "board", "writing", "Let the write finish.", False)


class Published:
    def __init__(self):
        self.binary = {"name": ASSET, "size": len(IMAGE), "browser_download_url": BASE + ASSET}
        self.sums = {"name": "SHA256SUMS.txt", "browser_download_url": BASE + "SHA256SUMS.txt"}
        self.row = dict(tag_name=TAG, draft=False, prerelease=False, assets=[self.binary, self.sums])
        self.listing = Mock(return_value=[self.row])
        self.content = {ASSET: IMAGE, "SHA256SUMS.txt": self.manifest(IMAGE)}
        self.requests = []

    def manifest(self, image):
        return f"{hashlib.sha256(image).hexdigest()}  {ASSET}\n".encode()

    def open(self, req, timeout):
        assert req.full_url.startswith(BASE)
        name = req.full_url.removeprefix(BASE)
        self.requests.append(name)
        data = self.content[name]
        if isinstance(data, Exception):
            raise data
        return io.BytesIO(data)


@contextmanager
def installed(root):
    receipt = api.Install()
    published = Published()
    pending = []
    with (patch.object(api, "Install", return_value=receipt),
          patch.object(su, "platform_key", return_value="windows-x64"),
          patch.object(su, "is_frozen", return_value=True),
          patch.object(api, "_start", pending.append),
          patch.object(install, "_kept_copies_file", return_value=root / "copies.json"),
          patch.object(updater, "latest_releases", published.listing),
          patch.object(su, "apply") as apply,
          patch.object(su, "go_back") as go_back,
          desktop(root, manual_cooldown_seconds=0) as desk,
          patch.object(flash_core._OPENER, "open", published.open)):
        desk.published = published
        desk.pending = pending
        desk.apply = apply
        desk.go_back = go_back
        desk.file.write_bytes(ORIGINAL)
        desk.kept = Path(su.kept_copy_path())
        desk.kept.write_bytes(PREVIOUS)
        install.record_kept_copy(su.sha256_file(desk.kept), "1.9.0")
        desk.app.extensions["cc_workspace_host"] = "webview"
        desk.hold = desk.app.extensions["cc_close_hold"]
        desk.hold.on_safe(lambda: None)
        desk.hold.end_now = Mock(side_effect=AssertionError("forced close"))
        desk.hold.close_when_safe = Mock(return_value=CloseDecision(False, (WORK,), waiting=True))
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
        assert desk.file.read_bytes() == ORIGINAL
        su.validate_staged_executable(str(desk.file), "windows-x64")


def complete(desk):
    check = desk.checker.request_operation().view
    assert desk.checker.wait_operation(check.runtime_id, check.operation_id, 5).phase == "completed"


@pytest.fixture
def desk(tmp_path):
    with installed(tmp_path) as session:
        session.page = Bench(session.client, "updates")
        yield session


@pytest.fixture
def patcher(desk):
    # The shared monkeypatch ends after desk and would put desk's own stand-ins back for good.
    with pytest.MonkeyPatch.context() as patch_first:
        yield patch_first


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


def test_read_masks_local_errors_and_withholds_them_elsewhere(desk, patcher):
    desk.receipt.phase = "failed"
    desk.receipt.tag = TAG
    desk.receipt.error = f"No space left on device: {desk.file}"
    response = desk.page.send(READ)
    assert response.again is None and response.expires is None
    assert "No space left on device" in response.result["said"]
    assert str(desk.file.parent) not in response.result["said"]
    for name, value in [("local_only", False), ("behind_proxy", True)]:
        with patcher.context() as briefly:
            briefly.setattr(desk.app.extensions["cc_field"], name, value)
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


def test_install_commands_are_bound_for_the_desktop(desk):
    snapshot = desk.page.snapshot()
    for command in [DOWNLOAD, RESTART, BACK]:
        assert command not in snapshot["disabled"], snapshot["disabled"].get(command)
        item = next(row for row in snapshot["commands"] if row["id"] == command)
        assert item["dangerClass"] == ["WRITES", "ADMIN"] + (["SHARES"] if command == DOWNLOAD else [])
        assert item["hosts"] == ["webview", "qtwebengine"]
        assert item["roles"] == ["operator"] and item["confirmation"] == "required"


def stage(desk):
    send = desk.page.send
    offer = send(READ).result["download"]
    result = send(offer)
    assert result.state == "done", result
    assert TAG in result.review and "GitHub" in result.review and "separate step" in result.review
    assert desk.posts == [("/api/updates/install", {"confirm": "install-update", "tag": TAG})]
    assert not desk.published.requests
    reading = send(READ)
    assert reading.again == 1 and reading.result["notApplied"]
    assert reading.result["download"]["blocked"]
    assert reading.result["rollback"] is None
    desk.pending.pop()()
    return send(READ).result


def staged(desk):
    result = stage(desk)
    assert result["phase"] == "staged", result
    assert desk.published.requests == ["SHA256SUMS.txt", ASSET]
    assert Path(desk.receipt.staged).read_bytes() == IMAGE
    assert not result["download"].get("blocked")
    return result


@pytest.mark.parametrize("command", ["restart", "rollback"])
def test_review_then_wait_for_flash_and_ask_again_without_another_helper(desk, command):
    result = staged(desk)
    send = desk.page.send
    if command == "restart":
        desk.error = "offline"
        complete(desk)
        result = send(READ).result
        assert result["offered"] is None
        target, helper = TAG, desk.apply
        post = ("/api/updates/install/restart", {"confirm": "restart-to-install"})
    else:
        target, helper = "1.9.0", desk.go_back
        post = ("/api/updates/install/go-back", {"confirm": "go-back", "from": RUNNING, "to": target})
    answer = send(result[command])
    assert answer.state == "done", answer
    assert RUNNING in answer.review and target in answer.review
    assert ("the one running now" if command == "rollback" else result["replaces"]) in answer.review
    assert desk.posts[1:] == [post]
    assert "safe to leave" in answer.result["message"]
    assert "Flash" in answer.result["work"][0] and "writing" in answer.result["work"][0]
    again = send(READ).result[command]
    assert again["label"] == "Ask again to close"
    desk.hold.close_when_safe.return_value = CloseDecision(False, (), error="Window busy")
    assert send(again).result["error"] == "Window busy"
    assert desk.posts[1:] == [post, post]
    helper.assert_called_once()
    assert desk.hold.close_when_safe.call_count == 2


@pytest.mark.parametrize("name", ["offer", "phase", "staged", "kept"])
def test_change_during_review_stops_before_post(desk, name):
    page = desk.page
    command = dict(offer="download", phase="download", staged="restart", kept="rollback")[name]
    offer = (staged(desk) if name == "staged" else page.send(READ).result)[command]
    event = dict(id=offer["$offer"], request=offer["fixed"], documentId=page.document,
                 revision=page.boot["revision"], registryRevision=page.snapshot()["revision"])
    headers = {"X-CSRF-Token": page.csrf, "X-Workspace-Request": "0123456789abcdef"}
    assert desk.client.post(INVOKE, json=event).status_code == 403
    review = desk.client.post(INVOKE, json=event, headers=headers)
    assert review.status_code == 428
    before = list(desk.posts)
    if name == "offer":
        desk.release["tag_name"] = "v10.0.0"
        complete(desk)
    elif name == "phase":
        desk.receipt.phase = "failed"
    elif name == "staged":
        desk.receipt.tag = "v10.0.0"
    else:
        install.record_kept_copy(su.sha256_file(desk.kept), "1.8.0")
    headers.update({"X-Workspace-Confirm": "true", "X-Workspace-Decision": review.json["decision"]})
    confirmed = desk.client.post(INVOKE, json=event, headers=headers)
    assert confirmed.json["refused"] and desk.posts == before


@pytest.mark.parametrize("kind", ["source", "onedir", "unknown"])
def test_build_without_in_place_install_explains_why(desk, kind):
    with patch.object(su, "installed_kind", return_value=kind):
        state = desk.page.send(READ).result
        assert state["build"] == kind and state["notInPlace"] == api.BUILT[kind]
        assert state["download"]["blocked"] == api.BUILT[kind] and state["rollback"] is None
        assert desk.page.send(DOWNLOAD, tag=TAG).state == "refused"
        assert not desk.posts


@pytest.mark.parametrize("host", ["browser", "webview", "qtwebengine"])
def test_desktop_only_actions(desk, host):
    desk.app.extensions["cc_workspace_host"] = host
    send = desk.page.send
    state = send(READ).result
    assert state["release"] and state["dismiss"]
    if host == "browser":
        assert state["notInPlace"] == "Install, restart and go back from the app's own window."
        with patch.object(su, "installed_kind", return_value="onedir"):
            assert send(READ).result["notInPlace"] == api.BUILT["onedir"]
        with patch.object(desk.app.extensions["cc_field"], "local_only", False):
            desk.receipt.phase = "failed"
            remote = send(READ).result
            assert remote["said"] == panel.REMOTE and not remote["notInPlace"]
        assert not any(state[name] for name in ("download", "restart", "rollback"))
        assert send(DOWNLOAD, tag=TAG).state == "refused"
        assert not desk.posts
    else:
        assert not state["notInPlace"]
        assert state["download"] and state["rollback"] and state["restart"]["blocked"]
        assert send(DOWNLOAD, tag=TAG, file="program").state == "refused"
        assert send(RESTART, tag=TAG).state == "refused"
        assert send(BACK, **{"from": RUNNING, "to": "1.8.0"}).state == "refused"
        assert not desk.posts


@pytest.mark.parametrize("cut,reason", [
    ("list", "interrupted"), ("absent", "no release"), ("twice", "ambiguous release"),
    ("draft", "published"), ("prerelease", "stable"), ("platform", "no exact asset"),
    ("two files", "ambiguous asset"), ("empty", "positive"), ("huge", "maximum"),
    ("http", "non-https"), ("redirect", "refusing redirect"),
    ("no sums", "has no SHA256SUMS"), ("two sums", "ambiguous manifest"),
    ("long sums", "exceeds"), ("no line", "no checksum"), ("conflict", "ambiguous checksum"),
    ("short", "ended at"), ("over", "exceeds"), ("disk", "No space left on device"),
    ("wrong", "checksum mismatch"), ("read", "could not read"), ("header", "executable"),
    ("cpu", "executable"), ("rename", "could not stage"),
])
def test_cut_during_download_leaves_both_programs_and_a_way_back(desk, cut, reason, patcher):
    source = desk.published
    sums = "SHA256SUMS.txt"
    if cut == "list":
        source.listing.side_effect = OSError("interrupted")
    elif cut in ("absent", "twice"):
        source.listing.return_value = [] if cut == "absent" else [source.row] * 2
    elif cut in ("draft", "prerelease"):
        source.row[cut] = True
    elif cut == "platform":
        source.binary["name"] = "another"
    elif cut == "two files":
        source.row["assets"].append(source.binary)
    elif cut in ("empty", "huge"):
        source.binary["size"] = 0 if cut == "empty" else 2**30 + 1
    elif cut == "http":
        source.binary["browser_download_url"] = "http://example.invalid/program"
    elif cut == "redirect":
        def redirect(req, timeout):
            return flash_core._AllowlistRedirectHandler().redirect_request(
                req, None, 302, "", {}, "https://example.invalid/sums")
        patcher.setattr(flash_core._OPENER, "open", redirect)
    elif cut == "no sums":
        source.row["assets"] = [source.binary]
    elif cut == "two sums":
        source.row["assets"].append(source.sums)
    elif cut == "long sums":
        source.content[sums] = b"x" * 65537
    elif cut == "no line":
        source.content[sums] = b""
    elif cut == "conflict":
        source.content[sums] += source.manifest(ORIGINAL)
    elif cut == "short":
        source.content[ASSET] = IMAGE[:-1]
    elif cut == "over":
        source.content[ASSET] += b"x"
    elif cut == "disk":
        source.content[ASSET] = OSError(f"No space left on device: {desk.file}")
    elif cut == "wrong":
        source.content[sums] = source.manifest(ORIGINAL)
    elif cut in ("header", "cpu"):
        data = b"x" * len(IMAGE) if cut == "header" else exe_images.pe32plus(exe_images.PE_ARM64)
        source.content[ASSET] = data
        source.content[sums] = source.manifest(data)
    else:
        fail_partial(patcher, su if cut == "read" else os, "sha256_file" if cut == "read" else "replace")

    state = stage(desk)
    assert state["phase"] == "failed", state
    assert ASSET in state["said"] and reason in state["said"], state["said"]
    assert str(desk.file.parent) not in state["said"]
    assert state["notApplied"] and state["rollback"] and not state["download"]["blocked"]
    assert not desk.receipt.staged and not list(desk.file.parent.glob(ASSET + ".*"))
    assert desk.kept.read_bytes() == PREVIOUS
    if cut == "disk":
        with patch("src.ui.web.gate_api.state", return_value={"locked": True}):
            viewer = desk.page.send(READ).result
            assert "No space" not in str(viewer) and str(desk.file.parent) not in str(viewer)
    if cut == "wrong":
        assert desk.page.send(state["rollback"]).state == "done"
    else:
        desk.go_back.assert_not_called()
    desk.apply.assert_not_called()


def fail_partial(patcher, module, name):
    real = getattr(module, name)

    def interrupted(path, *args, **kwargs):
        if str(path).endswith(".part"):
            raise OSError(f"interrupted: {path}")
        return real(path, *args, **kwargs)
    patcher.setattr(module, name, interrupted)


@pytest.mark.parametrize("which", ["restart", "rollback"])
def test_same_size_and_time_do_not_bypass_readback(desk, which):
    state = staged(desk)
    path = Path(desk.receipt.staged) if which == "restart" else desk.kept
    stamp = path.stat()
    path.write_bytes(b"x" * stamp.st_size)
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    result = desk.page.send(state[which])
    assert result.state == "refused" and result.code == "conflict", result
    assert len(desk.posts) == 2
    desk.apply.assert_not_called()
    desk.go_back.assert_not_called()
    desk.hold.close_when_safe.assert_not_called()


@pytest.mark.parametrize("cut", ["read", "copy", "verify", "rename", "record", "helper", "go back"])
def test_cut_before_close_preserves_the_stage_and_kept_copy(desk, cut, patcher):
    state = staged(desk)
    failure = OSError(f"interrupted: {desk.file}")
    if cut == "read":
        patcher.setattr(su, "sha256_file", Mock(side_effect=failure))
    elif cut == "copy":
        patcher.setattr(su, "_copy_hashed", Mock(side_effect=failure))
    elif cut == "verify":
        fail_partial(patcher, su, "sha256_file")
    elif cut == "rename":
        fail_partial(patcher, os, "replace")
    elif cut == "record":
        patcher.setattr(install, "record_kept_copy", Mock(side_effect=failure))
    else:
        helper = desk.go_back if cut == "go back" else desk.apply
        helper.side_effect = su.SelfUpdateError(str(failure))
    result = desk.page.send(state["rollback" if cut == "go back" else "restart"])
    assert result.state == "refused" and "interrupted" in result.reason, result
    assert str(desk.file.parent) not in result.reason
    assert not Path(su.set_aside_path()).exists() and desk.kept.read_bytes() == PREVIOUS
    assert desk.receipt.phase == "staged" and Path(desk.receipt.staged).read_bytes() == IMAGE
    assert desk.apply.call_count == (cut == "helper") and desk.go_back.call_count == (cut == "go back")
    desk.hold.close_when_safe.assert_not_called()


def test_pre_post_comparison_catches_a_change_after_admission(desk, patcher):
    state = staged(desk)
    subject = panel.Snapshot.subject

    def compare(snapshot, command, target):
        reviewed = subject(snapshot, command, target)
        if command == RESTART and request.headers.get("X-Workspace-Confirm") == "true":
            # The dispatcher checks the decision, then admits it on a fresh read.
            confirmed.append(reviewed)
            if len(confirmed) == 2:
                desk.receipt.phase = "handed_over"
        return reviewed

    confirmed = []
    patcher.setattr(panel.Snapshot, "subject", compare)
    answer = desk.page.send(state["restart"])
    assert answer.state == "refused" and answer.reason == panel.CHANGED, answer
    assert len(desk.posts) == 1
    desk.hold.close_when_safe.assert_not_called()


@pytest.mark.parametrize("change", ["tag", "missing", "close", "lost"])
def test_restart_answer_names_actual_version_or_reports_unknown_once(desk, patcher, change):
    state = staged(desk)
    routes = desk.app.view_functions
    original = routes["update_install_restart"]

    def answer():
        data = original().get_json()
        if change == "lost":
            raise ConnectionError("no reply")
        if change == "missing":
            return {}
        if change == "tag":
            data["tag"] = "v9.2.0"
        else:
            data["close"]["work"] = [None]
        return data

    patcher.setitem(routes, "update_install_restart", answer)
    result = desk.page.send(state["restart"])
    if change == "tag":
        assert "v9.2.0 was handed over instead of the reviewed " + TAG in result.result["message"]
    else:
        assert result.state == "unknown", result
    assert desk.page.send(READ).result["phase"] == "handed_over"
    assert len(desk.posts) == 2
    desk.apply.assert_called_once()


@pytest.mark.parametrize("action,change,words", [
    ("download", "window", api.NOT_IN_WINDOW),
    ("download", "here", api.NOT_HERE),
    ("download", "build", api.BUILT["onedir"]),
    ("download", "answer", "last check did not offer"),
    ("download", "busy", "Downloading"),
    ("restart", "unstaged", api.NOTHING_STAGED),
    ("restart", "missing", api.GONE),
    ("restart", "withdrawn", "last check offers no update"),
    ("rollback", "missing", api.KEPT_COPY["none"]),
    ("rollback", "unknown", "no record of which version"),
    ("rollback", "changed", "not what was confirmed"),
    ("rollback", "busy", "Downloading"),
    ("rollback", "read", "could not be read"),
    ("dismiss", "source", api.NO_NOTICE),
])
def test_route_refuses_a_change_at_the_call(desk, action, change, words, patcher):
    state = staged(desk) if action == "restart" else desk.page.send(READ).result
    fixed = panel.fixed_view
    before = list(desk.published.requests)

    def changed(app, endpoint, path, **kwargs):
        if kwargs.get("body"):
            if change == "window":
                patcher.setattr(type(desk.hold), "has_window", False)
            elif change == "here":
                request.environ["HTTP_FORWARDED"] = "for=192.0.2.1"
            elif change == "build":
                patcher.setattr(su, "installed_kind", lambda: "onedir")
            elif change == "source":
                patcher.setattr(su, "is_frozen", lambda: False)
            elif change in ("answer", "withdrawn"):
                desk.release["tag_name"] = RUNNING
                complete(desk)
            elif change == "busy":
                desk.receipt.phase, desk.receipt.tag = "downloading", TAG
            elif change == "unstaged":
                desk.receipt.phase = "idle"
            elif change == "missing":
                missing = desk.kept if action == "rollback" else Path(desk.receipt.staged)
                real = os.path.isfile
                patcher.setattr(os.path, "isfile", lambda path: Path(path) != missing and real(path))
            elif change == "unknown":
                patcher.setattr(install, "kept_copy_version", lambda digest: None)
            elif change == "changed":
                install.record_kept_copy(su.sha256_file(desk.kept), "1.8.0")
            elif change == "read":
                patcher.setattr(su, "sha256_file", Mock(side_effect=OSError("interrupted")))
        return fixed(app, endpoint, path, **kwargs)

    patcher.setattr(panel, "fixed_view", changed)
    answer = desk.page.send(state[action])
    assert answer.state == "refused" and words in answer.reason, answer
    assert desk.published.requests == before and not desk.pending
    desk.hold.close_when_safe.assert_not_called()
    desk.apply.assert_not_called()
    desk.go_back.assert_not_called()


@pytest.mark.parametrize("bad", [
    {"current": "2.0.9"}, {"latest_tag": "v9/1"}, {"latest_tag": RUNNING},
    {"behind": True}, {"behind": 2**53}, {"ok": False}, {"status": "UP_TO_DATE"},
    {"status": "OFFLINE", "ok": False},
])
def test_malformed_check_never_supplies_a_target_or_stops_recovery(desk, patcher, bad):
    answer = dict(ok=True, status="NEWER", latest_tag=TAG, current=RUNNING, behind=1)
    patcher.setitem(desk.app.view_functions, "api_version",
                        lambda: {"version": RUNNING, "update": answer | bad})
    state = desk.page.send(READ).result
    assert state["offered"].startswith("Unrecognized") and state["download"]["blocked"]
    assert state["rollback"] and state["release"]["fixed"] == {"tag": "releases"}
    assert desk.page.send(DOWNLOAD, tag=TAG).state == "refused" and not desk.posts


@pytest.mark.parametrize("missing", ["draft", "prerelease"])
def test_check_that_cannot_establish_publication_blocks_install_only(desk, missing):
    del desk.release[missing]
    complete(desk)
    state = desk.page.send(READ).result
    assert state["offered"] == TAG and state["download"]["blocked"] == state["notInPlace"]
    assert state["notInPlace"] and state["rollback"]
    assert desk.page.send(DOWNLOAD, tag=TAG).state == "refused" and not desk.posts


def test_without_a_check_or_kept_record_there_is_no_post(desk):
    with (patch.object(desk.checker, "latest_completed", return_value=None),
          patch.object(install, "kept_copy_version", return_value=None)):
        state = desk.page.send(READ).result
        assert state["offered"] is None and state["download"]["blocked"]
        assert state["kept"] and state["rollback"] is None
        assert desk.page.send(DOWNLOAD, tag=TAG).state == "refused"
        assert desk.page.send(BACK, **{"from": RUNNING, "to": "1.9.0"}).state == "refused"
    assert not desk.posts and not desk.published.requests


if __name__ == "__main__":
    from tests.workspace.panel_shell import respond

    with TemporaryDirectory() as folder, installed(Path(folder)) as session:
        for line in sys.stdin:
            event = json.loads(line)
            if event.get("tell") == "finish":
                session.pending.pop()()
                answer = session.receipt.phase
            elif event.get("tell") == "bad sum":
                session.published.content["SHA256SUMS.txt"] = session.published.manifest(ORIGINAL)
                session.pending.pop()()
                session.published.content["SHA256SUMS.txt"] = session.published.manifest(IMAGE)
                answer = session.receipt.phase
            elif event.get("tell") == "busy":
                session.apply.side_effect = su.SelfUpdateError(f"No space left on device: {folder}")
                answer = True
            elif event.get("tell") == "count":
                answer = [session.calls, session.published.requests, session.apply.call_count]
            else:
                answer = session.posts if "tell" in event else respond(session.client, event)
            print(json.dumps(answer), flush=True)
