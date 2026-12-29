import json
from dataclasses import replace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from src.core.alerts.drive_watch import DriveWatch
from src.core.alerts.notices import KINDS, NoticeBook
from src.core.field.source import SourceRef
from src.models.device import Device
from src.ui.web.workspace.kit import status
from tests.test_notice_book import detection
from tests.test_packet_workspace import away_frame, sighting
from tests.workspace.bench import signed_in, workspace_app
from tests.workspace.test_door import HOME, INVOKE, event
from tests.workspace.test_route_warning import recording
from tests.workspace.test_status_feed import PATH


@pytest.fixture
def desk(tmp_path):
    with workspace_app(outcomes=False) as app:
        bench = signed_in(app, "broadcast")
        field = app.extensions["cc_field"]
        watch = DriveWatch(field.hub, dict, tmp_path)
        field._services["alert_watch"] = watch
        watch.start("trip")
        try:
            yield app, bench, field, watch
        finally:
            watch.stop()


def test_operator_and_viewer(desk):
    app, bench, field, watch = desk
    watch._admit(detection(1, key="private", vendor="private", receiver={"lat": 23.141, "lon": 15.16},
                            sources=(SourceRef("board", "private", via="private"),)))
    for i in range(2, 101):
        watch._admit(detection(i, state="silenced"))
    for _ in range(64):
        field.notices.board("private", here=False)
    socket = app.extensions["socketio"]
    peer = socket.test_client(app, flask_test_client=bench.client, auth={"csrf": bench.csrf})
    socket.start_background_task = Mock()
    sources = app.extensions["cc_workspace_status"]
    sources.clock = lambda: 123456
    response = bench.get(PATH)
    assert response.json["operator"]
    alerts = response.json["alerts"]
    assert len(alerts["value"]) == 164 and len(response.data) < 100_000
    assert alerts["current"]["rows"][0]["held"] == 99
    peer.emit("watch_workspace_status")
    pushed, = peer.get_received()
    assert pushed["args"][0]["alerts"] == alerts
    for payload in (pushed["args"][0], response.json):
        assert "private" not in json.dumps(payload) and "23.141" not in json.dumps(payload)
    field.local_only = False
    task, = socket.start_background_task.call_args.args
    task(wait=Mock(side_effect=[False, True]))
    pushed, = peer.get_received()
    for payload in (pushed["args"][0], bench.get(PATH).json):
        assert not payload["operator"] and payload["safety"]["value"]
        assert payload["alerts"]["value"] is None and "current" not in payload["alerts"]
        assert alerts["value"][0]["id"] not in json.dumps(payload)
    peer.disconnect()


def test_notices_order(desk):
    _, bench, field, watch = desk
    watch._admit(detection(0))
    watch._admit(detection(1))
    watch._admit(detection(2, category="airtag"))
    watch._revise(watch._history.items()[0], 800, -20)
    for i in range(21):
        watch._admit(detection(3 + i, category="airtag", state="silenced"))
    field.notices.event("stop_all")
    field.notices.board("private", here=False)
    field.notices.event("stop", "Close")
    for kind in ("storage", "save_failed", "fix_lost", "battery_failed", "evidence_failed", "battery_saved"):
        field.notices.warning(uuid4().hex, kind, "Warning", first=1, at=1, state="new")
    field.notices.event("start_failed")
    rows = bench.get(PATH).json["alerts"]["value"]
    assert list(dict.fromkeys(r["kind"] for r in rows)) == [k for k in KINDS if k != "flood"]
    assert [r["at"] for r in rows if r["kind"] == "detection" and r["state"] == "new"] == [101, 100, 102]


def test_the_page_is_told_which_kind_of_device_was_heard(desk):
    _, bench, _, watch = desk
    watch._settings = {"categories": ["airtag"]}
    for number, status_byte in enumerate((0x00, 0x10, 0x20, 0x30)):
        for when in (100, 101):
            watch._process("observation", replace(sighting(away_frame(status_byte)), heard_at=when,
                                                  address=f"C2:00:00:00:00:{number:02X}"))
    rows = bench.get(PATH).json["alerts"]["value"]
    assert {row["message"] for row in rows} == {
        "Apple device or homemade tag", "AirTag", "Find My accessory", "Find My headphones"}


def test_sources_fail_independently(desk, monkeypatch):
    app, bench, field, watch = desk
    sources = app.extensions["cc_workspace_status"]
    settings = sources.alert_settings = Mock(return_value={"placement": "top"})
    watch._admit(detection(0))
    field.notices.event("stop_all")
    first = status.read_notices(sources)
    assert first.complete and first.placement == "top"
    settings.assert_called_once_with()
    failed = Mock(side_effect=OSError("private"))
    for missing in ("watch", "book", "both"):
        with monkeypatch.context() as patch:
            if missing != "book":
                patch.setattr(watch, "notices", failed)
            if missing != "watch":
                patch.setattr(sources, "notices", failed)
            result = bench.get(PATH).json
            alerts = result["alerts"]
            assert not alerts["complete"] and alerts["unknown_because"]
            assert "private" not in json.dumps(result)
            names = {row["name"] for row in result["failures"]}
            if missing != "book":
                assert alerts["temporary"] is None and "alert_watch" in names
            if missing != "watch":
                assert "notices" in names
            if missing == "both":
                assert alerts["value"] is None
            else:
                assert [row["kind"] for row in alerts["value"]] == [
                    "detection" if missing == "book" else "stop_all"]


def test_stop_and_disconnect_hooks(desk, monkeypatch):
    _, bench, field, _ = desk
    board = Device("private")
    field.device_manager._fire_disconnected(board)
    assert bench.get(PATH).json["alerts"]["value"][0]["kind"] == "board_lost"
    field.device_manager._fire_connected(board)
    assert field.notices.rows()[0][0].state == "cleared"
    headers = {"X-CSRF-Token": bench.csrf}
    body = event(bench.client, HOME, "stop-all")
    assert bench.client.post(INVOKE, headers=headers, json=body).status_code == 503
    assert field.notices.rows()[0][-1].kind == "stop_all"
    assert bench.send("specimen.stop", extra=True).state == "refused"
    assert bench.send("specimen.stop", request_id="stop-request-1").state == "done"
    assert bench.send("specimen.stop", request_id="stop-request-1").state == "refused"
    row, = [n for n in field.notices.rows()[0] if n.kind == "stop"]
    assert row.state == "ended" and bench.unseen()[-1]["label"] in row.message
    for method in ("event", "board"):
        monkeypatch.setattr(NoticeBook, method, Mock(side_effect=RuntimeError("book")))
    field.device_manager._fire_disconnected(board)
    assert bench.send("specimen.stop").state == "done"
    assert bench.client.post(INVOKE, headers=headers, json=body).status_code == 503


def test_recorder_on_the_page(tmp_path):
    with recording(tmp_path) as (client, _, _, recorder, change):
        change("fail")
        fault = client.get(PATH).json["alerts"]["value"][0]
        assert fault["kind"] == "save_failed"
        assert recorder.acknowledge_warning(fault["id"])
        assert client.get(PATH).json["alerts"]["value"][0]["state"] == "acknowledged"
        change(180)
        assert client.get(PATH).json["alerts"]["value"][0]["state"] == "cleared"


def test_battery_position_and_evidence_on_the_page(tmp_path):
    with recording(tmp_path) as (client, _, _, recorder, change):
        def events():
            return {n["kind"]: n["state"] for n in client.get(PATH).json["alerts"]["value"]}

        recorder.health = lambda: {"battery_percent": 3}
        change("fail")
        assert events()["battery_failed"] == "new"
        recorder.checkpoint()
        assert events()["battery_failed"] == "cleared" and events()["battery_saved"] == "new"
        change([2, False])
        change([18, False])
        assert events()["fix_lost"] == "new"
        recorder.evidence.dropped += 1
        recorder.checkpoint()
        assert events()["evidence_failed"] == "new"
