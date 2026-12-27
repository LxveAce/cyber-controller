from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from src.core.alerts import drive_watch
from src.core.alerts.drive_watch import DriveWatch
from tests.test_notice_book import detection
from tests.workspace.bench import Bench, workspace_app
from tests.workspace.test_dispatch import INVOKE, sign_in
from tests.workspace.test_route_policy import command, confirm


@pytest.fixture
def desk(tmp_path):
    with workspace_app(specimen=False) as app, patch.object(drive_watch, "time") as clock:
        clock.time.return_value = datetime(2026, 1, 5, 23, 58).timestamp()
        client, headers = sign_in(app)
        field = app.extensions["cc_field"]
        settings = {**field.load_settings(), "alerts": {}}
        field.load_settings = lambda: settings
        field.patch_settings = Mock(side_effect=AssertionError)
        watch = DriveWatch(field.hub, field.load_settings, tmp_path)
        field._services["alert_watch"] = watch
        try:
            yield SimpleNamespace(client=client, headers=headers, bench=Bench(client, "notifications"),
                                  watch=watch, field=field, saved=settings["alerts"], clock=clock.time)
        finally:
            watch.stop()
            field.patch_settings.assert_not_called()


def read(desk, selected=None):
    answer = desk.bench.send("notices.read", selected=selected)
    assert answer.state == "done", answer
    assert (answer.again, answer.expires) == (2, 6)
    return answer.result


def test_one_clock(desk):
    desk.watch.quiet(10)
    assert desk.client.get("/api/alerts/state").json["quiet_seconds"] == 600
    desk.watch.quiet(0)
    assert desk.bench.send(read(desk)["change"]).result["message"] == "Quiet for ten minutes."
    for delta, left in [(0, 600), (599.5, 1), (0.5, 0)]:
        desk.clock.return_value += delta
        assert desk.client.get("/api/alerts/feed").json["quiet_seconds"] == left
        feed = desk.watch.notices({})
        assert feed.temporary_until == (desk.watch._quiet_until if left else 0)
    desk.client.post("/api/alerts/quiet", headers=desk.headers, json={"quiet": True})
    panel = read(desk)
    assert "10 min 0 s" in panel["quiet"]
    assert desk.bench.send(panel["change"]).state == "done"
    assert not desk.client.get("/api/alerts/state").json["quiet"]


def test_hours_and_start(desk):
    desk.saved["quiet_hours"] = {"broken": True}
    assert "Check the saved quiet hours." in read(desk)["quiet"]
    desk.saved["quiet_hours"] = dict(enabled=True, start="22:00", end="06:00", days=[0])
    result = desk.bench.send(read(desk)["change"])
    assert "The quiet hours go on after that." in result.review
    desk.watch.start("second")
    desk.clock.return_value += 180
    panel = read(desk)
    assert "7 min 0 s" in panel["quiet"] and "06:00" in panel["quiet"]
    desk.watch.set_quiet_hours(dict(desk.saved["quiet_hours"], end="07:00"))
    assert desk.bench.send(panel["change"]).review.endswith("07:00.")
    assert "07:00" in read(desk)["quiet"]


def test_competing_reviews(desk):
    def review():
        change = read(desk)["change"]
        event = command(desk.client, change["$offer"], change["fixed"])
        return event, desk.client.post(INVOKE, headers=desk.headers, json=event)

    a, b = review(), review()
    assert not desk.watch.status()["quiet"]
    assert confirm(desk.client, desk.headers, *a).status_code == 200
    deadline = desk.watch._quiet_until
    desk.clock.return_value += 1
    assert confirm(desk.client, desk.headers, *b).status_code == 403
    assert desk.watch._quiet_until == deadline
    a, b = review(), review()
    desk.clock.return_value += 600
    assert confirm(desk.client, desk.headers, *a).status_code == 403
    desk.watch.quiet(10)
    assert confirm(desk.client, desk.headers, *b).status_code == 403
    assert desk.watch.status()["quiet_seconds"] == 600


def test_stale_deadline_under_lock(desk):
    desk.watch.quiet(10)
    old = read(desk)["change"]
    desk.clock.return_value += 60
    desk.watch.quiet(10)
    reply = desk.bench.send(old)
    assert reply.reason == "The quiet time changed. Look again."
    assert desk.watch.status()["quiet_seconds"] == 600


def test_selected_id(desk):
    assert not desk.watch.running()
    assert "Choose a notice" in read(desk)["status"]
    assert not desk.watch.running()
    desk.watch.start("trip")
    desk.watch.dropped = 3
    desk.watch.quiet(10)
    row = detection(4, state="silenced")
    desk.watch._admit(row)
    desk.watch._admit(detection(10))
    book = desk.field.notices
    book.board("private", here=False)
    book.event("stop_all")
    book.warning("a" * 32, "save_failed", "Save failed.", first=40, at=45, state="new")
    panel = read(desk, row.id)
    assert panel["selected"]["made"] == "Held, not announced"
    assert panel["selected"]["peak"] == -70 and "private" not in str(panel)
    assert [item["state"] for item in panel["history"]].count("new") == 4
    assert panel["totals"][0]["held"] == 1
    assert "3 inputs dropped" in panel["losses"]
    assert read(desk, "a" * 32)["selected"]["grade"] == "Not graded"
    assert "no longer" in read(desk, "0" * 32)["status"]
    desk.watch.stop()
    desk.watch.settle("discarded")
    assert "discarded" in read(desk)["status"].lower()


def test_watch_missing_or_broken(desk):
    desk.field.notices.event("stop_all")
    with patch.object(desk.field, "service", return_value=None):
        panel = read(desk)
        assert panel["history"] and not panel["change"]
    with patch.object(desk.watch, "quiet_state", side_effect=OSError("private")):
        panel = read(desk)
        assert panel["history"] and not panel["change"] and "private" not in str(panel)


def test_viewer_and_old_document(desk):
    event = command(desk.client, "notices.quiet", {"deadline": "0"})
    assert desk.client.post(INVOKE, headers=desk.headers, json=dict(event, revision=-1)).status_code == 409
    with patch("src.ui.web.workspace.kit.dispatch.made_here", return_value=False):
        remote = command(desk.client, "notices.quiet", event["request"])
        assert desk.client.post(INVOKE, headers=desk.headers, json=remote).status_code == 403
    desk.field.local_only = False
    assert desk.client.post(INVOKE, headers=desk.headers, json=event).status_code in (403, 409)
    assert not desk.watch.status()["quiet"]
