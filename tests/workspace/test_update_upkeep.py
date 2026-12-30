"""Signed-in Updates with a real scheduler and a gated, offline release list."""

import json
import sys
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import pytest

from src import version
from src.config import settings
from src.core import update_checker as uc
from src.ui.web import gate_api
from src.ui.web.app import create_app
from src.ui.web.update_runtime import UpdateAvailability, WebRuntimeCleanup
from tests.workspace.bench import INVOKE, Bench
from tests.workspace.test_wire_appearance import workspace

READ = "upkeep.read"
CHECK = "upkeep.check"
START = datetime(2026, 1, 1, tzinfo=timezone.utc)


class Releases:
    def __init__(self, **options):
        self.seconds = 0
        self.gate = threading.Event()
        self.gate.set()
        self.calls = 0
        self.error = None
        self.release = dict(tag_name="v9.1.0", draft=False, prerelease=False)
        self.checker = uc.UpdateChecker(version.__version__, enabled=False, fetch=self.fetch,
                                        monotonic=lambda: self.seconds, wall_clock=self.wall, **options)

    def wall(self):
        return START + timedelta(seconds=self.seconds)

    def fetch(self):
        self.calls += 1
        if not self.gate.wait(30):
            raise AssertionError("fetch never released")
        if self.error:
            raise uc._FetchError(self.error)
        return [self.release]

    def finish(self, run):
        self.gate.set()
        result = self.checker.wait_operation(*run["$run"].split("."), timeout=4)
        assert result.phase == "completed"
        return result


@contextmanager
def desktop(root, **options):
    service = Releases(**options)
    service.file = root / "example"
    service.file.write_bytes(b"original")

    def configured(*args, **kwargs):
        return create_app(*args, **kwargs, availability=UpdateAvailability(service.checker))

    forbidden = Mock(side_effect=AssertionError("unexpected transport, write or launch"))
    with (patch("tests.workspace.test_dispatch.create_app", configured),
          patch("src.core.self_update.installed_kind", return_value="onefile"),
          patch("src.core.self_update.current_exe", return_value=str(service.file)),
          patch.object(uc.flash_core._OPENER, "open", forbidden),
          workspace(root) as (app, client, _),
          patch.object(settings, "patch_settings", forbidden),
          patch.object(settings, "save_settings", forbidden),
          patch("subprocess.Popen", forbidden),
          patch("webbrowser.open", forbidden)):
        owner = WebRuntimeCleanup(None, None)
        owner.checker = service.checker
        owner.attach_app(app)
        service.app = app
        service.client = client
        service.checker.start()
        try:
            yield service
        finally:
            service.gate.set()
            assert service.checker.stop()
            forbidden.assert_not_called()


@pytest.fixture
def desk(tmp_path):
    with desktop(tmp_path) as service:
        service.page = Bench(service.client, "updates")
        yield service


def test_read_cancel_and_two_documents_follow_one_run(desk):
    page = desk.page
    other = Bench(desk.client, "updates")
    assert page.document != other.document
    for _ in range(2):
        local = page.send(READ)
        assert local.state == "done", local
        assert local.result["check"]["lastGood"] is None
        assert local.result["build"]["state"] == "same"
        assert (local.again, local.expires) == (10, 30)
    review = page.send(CHECK, confirm=False)
    assert review.status == 428 and "No project files or credentials are sent." in review.review
    assert desk.calls == 0
    desk.gate.clear()
    first = page.send(CHECK)
    assert first.result["status"] == "Check queued."
    run = first.result["run"]
    joined = other.send(CHECK).result
    assert joined["status"] == "Following a check already running."
    assert joined["run"]["$run"] == run["$run"] == run["follow"]["fixed"]["operation"]
    running = page.send(run["follow"])
    assert running.result["check"]["active"] == "Checking releases. You can keep working."
    assert (running.again, running.expires) == (1, 5)
    desk.finish(run)
    assert desk.calls == 1


@pytest.mark.parametrize(("error", "words", "seconds"), [
    ("offline", "GitHub could not be reached.", 0),
    ("timeout", "GitHub did not answer in time.", 0),
    ("rate_limited", "GitHub asks for a wait.", 60),
    ("http_error", "GitHub refused the request.", 60),
    ("too_large", "The release list was too large to read.", 60),
    ("payload", "The release list could not be read.", 60),
])
def test_failures_keep_the_last_good_answer_and_retry_through_review(desk, error, words, seconds):
    send = desk.page.send
    first = send(CHECK).result["run"]
    desk.finish(first)
    good = send(READ).result["check"]["lastGood"]
    assert good["when"] == START.isoformat() and good["behind"] == 1
    desk.seconds = 60
    desk.error = error
    failed = send(CHECK).result["run"]
    desk.finish(failed)
    reply = send(failed["follow"])
    check = reply.result["check"]
    assert check["lastGood"] == good == send(first["follow"]).result["check"]["asked"]
    assert check["asked"] == dict(status=words, when=desk.wall().isoformat(), behind=None,
                                  tag=None, caution="")
    assert check["retrySeconds"] == seconds and "https:" not in str(check)
    assert check["retry"]["label"] == "Retry check"
    if seconds:
        assert (reply.again, reply.expires) == (1, 5)
        assert check["retry"]["blocked"] == "Ask again in 60 seconds."
        recent = send(CHECK).result
        assert recent["status"] == "GitHub answered less than a minute ago. Showing that answer. Nothing was sent."
        assert recent["run"]["$run"] == failed["$run"]
        desk.seconds += seconds
    retry = send(READ).result["check"]["retry"]
    assert not retry["blocked"] and desk.calls == 2
    desk.error = None
    retried = send(retry)
    assert "Ask GitHub" in retried.review
    desk.finish(retried.result["run"])
    assert desk.calls == 3
    lost = send(failed["follow"]).result["check"]
    assert lost["asked"] is None
    assert lost["status"] == "That check is no longer available. Show the latest result."
    assert lost["latest"]["label"] == "Show latest" and lost["latest"]["select"]
    assert send(lost["latest"]).result["check"]["asked"]["when"] == desk.wall().isoformat()


def test_cooldown_before_any_check(tmp_path):
    with desktop(tmp_path, last_checked_at=START.isoformat()) as service:
        page = Bench(service.client, "updates")
        assert page.send(CHECK).result == {"run": None, "status": "Try again in 60 seconds."}
        assert page.send(READ).result["check"]["lastGood"] is None
        assert service.calls == 0


def test_retired_and_closed(desk):
    send = desk.page.send
    desk.gate.clear()
    run = send(CHECK).result["run"]
    desk.checker.stop(0)
    check = send(run["follow"]).result["check"]
    assert check["status"] == "The update service stopped before an answer."
    assert check["retry"] is None and send(CHECK).code == "unavailable"


def test_shutdown_at_admission(desk, monkeypatch):
    admit = desk.checker.request_operation

    def closing():
        desk.checker.stop()
        return admit()

    monkeypatch.setattr(desk.checker, "request_operation", closing)
    assert desk.page.send(CHECK).result == {"status": "The update service has closed.", "run": None}
    assert desk.calls == 0


def test_local_build_without_a_checker(tmp_path):
    with workspace(tmp_path) as (_, client, _):
        page = Bench(client, "updates")
        assert page.send(CHECK).code == "unavailable"
        build = page.send(READ).result["build"]
        assert build["running"] == version.__version__
        assert build["description"].endswith("Only the version file is watched.")
        stale = page.send(READ, operation="a" * 32 + "." + "b" * 32)
        assert stale.result["check"]["latest"]["fixed"] == {"operation": None}


@pytest.mark.parametrize("remote", [False, True])
def test_readers_get_no_offers_or_local_file_evidence(desk, monkeypatch, remote):
    desk.error = "offline"
    send = desk.page.send
    desk.finish(send(CHECK).result["run"])
    if remote:
        monkeypatch.setattr(desk.app.extensions["cc_field"], "local_only", False)
    else:
        monkeypatch.setattr(gate_api, "state", lambda: {"locked": True})
    monkeypatch.setattr("src.core.installed_change.InstalledChange.sample",
                        lambda _: pytest.fail("sampled for a viewer"))
    for operation in [None, "0" * 32 + "." + "1" * 32]:
        reply = send(READ, operation=operation)
        assert reply.again is None and reply.expires is None
        assert "$offer" not in str(reply.result)
        assert reply.result["build"] == dict(running=version.__version__, state="", observed="",
                                             description="Review local changes on the operator's computer.")
    assert send(CHECK).state == "refused"
    assert send("updates.check").state == "refused"
    assert desk.calls == 1


@pytest.mark.parametrize("change", ["access", "runtime"])
def test_confirmation_is_bound_to_access_and_runtime(desk, monkeypatch, change):
    page = desk.page
    event = dict(id=CHECK, request={}, documentId=page.document, revision=page.boot["revision"],
                 registryRevision=page.snapshot()["revision"])
    headers = {"X-CSRF-Token": page.csrf, "X-Workspace-Request": "0123456789abcdef"}
    review = desk.client.post(INVOKE, json=event, headers=headers)
    assert review.status_code == 428
    if change == "access":
        monkeypatch.setattr(desk.app.extensions["cc_field"], "local_only", False)
    else:
        monkeypatch.setattr(desk.checker, "_runtime_id", "1" * 32)
    headers.update({"X-Workspace-Confirm": "true", "X-Workspace-Decision": review.json["decision"]})
    confirmed = desk.client.post(INVOKE, json=event, headers=headers)
    assert confirmed.json["refused"] and "result" not in confirmed.json
    assert desk.calls == 0


def test_invalid_pair_cannot_select_a_result(desk):
    pair = "a" * 32 + "." + "b" * 32
    for bad in [pair.upper(), pair + "\n", pair[1:], pair.replace(".", "/")]:
        assert desk.page.send(READ, operation=bad).code == "invalid"


@pytest.mark.parametrize(("flag", "words"), [("draft", "publication"), ("prerelease", "stable release status")])
def test_absent_release_flags_are_not_claims_about_the_release(desk, flag, words):
    del desk.release[flag]
    desk.finish(desk.page.send(CHECK).result["run"])
    answer = desk.page.send(READ).result["check"]["asked"]
    assert answer["tag"] == "v9.1.0"
    assert answer["caution"] == f"The check could not confirm {words}."


def test_historical_version_is_not_displayed_as_a_release_tag(desk):
    desk.release["tag_name"] = "v9.1"
    desk.finish(desk.page.send(CHECK).result["run"])
    answer = desk.page.send(READ).result["check"]["asked"]
    assert answer["tag"] == "Unrecognized release tag."


def test_without_a_window_the_notice_explains_how_to_stop(desk, monkeypatch):
    watch = desk.app.extensions["cc_upkeep"]._watch
    monkeypatch.setattr(watch, "_monotonic", lambda: desk.seconds)
    desk.file.write_bytes(b"rewritten")
    assert desk.page.send(READ).result["build"]["state"] == "settling"
    desk.seconds += 2
    build = desk.page.send(READ).result["build"]
    assert build["state"] == "changed"
    assert "Stop the app where you started it, then start it again." in build["description"]
    assert "Review exit" not in str(build) and str(desk.file) not in str(build)


def serve(service):
    from tests.workspace.panel_shell import respond

    service.app.extensions["cc_close_hold"].on_safe(lambda: None)
    first = service.checker.request_operation().view
    assert service.checker.wait_operation(first.runtime_id, first.operation_id, 4).phase == "completed"
    service.seconds += 60
    service.gate.clear()
    for line in sys.stdin:
        request = json.loads(line)
        if "tell" in request:
            action = request["tell"]
            if action == "replace":
                other = service.file.with_suffix(".new")
                other.write_bytes(b"new copy")
                other.replace(service.file)
            elif isinstance(action, int):
                service.seconds += action
            elif action == "hold":
                service.gate.clear()
            elif action != "count":
                service.error = None if action == "success" else action
                service.gate.set()
            answer = service.calls
        else:
            answer = respond(service.client, request)
        print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    with TemporaryDirectory() as folder, desktop(Path(folder)) as session:
        serve(session)
