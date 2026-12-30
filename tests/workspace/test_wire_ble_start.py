from unittest.mock import patch

import pytest

from src.core import safety
from tests.support.sim_gate import PROMPT
from tests.workspace.test_dispatch import COMMANDS
from tests.workspace.test_wire_ble_reports import NEWEST, PAGE, READ, STOP
from tests.workspace.test_wire_wifi_survey import desktop

START = "ble.startSurvey"


@pytest.fixture
def page(tmp_path):
    with desktop(tmp_path, page_path=PAGE, history_mode="persistent") as workspace:
        yield workspace


def review(page, port):
    reply = page.invoke(START, port=port)
    assert reply.status_code == 428, reply.json
    return reply.json["decision"]


@pytest.mark.parametrize(("port", "stop"), [("COM7", STOP), ("COM8", "stop-all")])
def test_reviewed_ble_survey_and_stop_on_simulated_boards(page, port, stop):
    initial = page.invoke(READ, **NEWEST).json["result"]
    assert sorted(initial["boards"]) == ["COM7", "COM8"]
    assert initial["running"] == []
    decision = review(page, port)
    assert not any(conn.written for conn in page.boards.values())
    with patch("src.config.settings.patch_settings") as settings:
        reply = page.invoke(START, decision, port=port)
        settings.assert_not_called()
    assert reply.status_code == 200, reply.json
    run_id = reply.json["result"]["runId"]
    assert reply.json["result"] == {"kind": "bleStart", "port": port, "runId": run_id}
    page.wait_for_row(run_id)
    live = page.invoke(READ, **NEWEST).json["result"]
    assert [run["runId"] for run in live["running"]] == [run_id]
    assert port in live["running"][0]["board"]
    first = live["reports"]["rows"][-1]
    assert (first["device_source"], first["label"], first["rssi"]) == (port, "Tracker", -60)
    assert page.boards[port].written == ["sniffbt\n"]
    assert not any(conn.written for key, conn in page.boards.items() if key != port)

    busy = page.invoke(START, review(page, port), port=port)
    assert busy.status_code == 409 and "already has" in busy.json["error"]
    stopped = page.invoke(stop, runId=run_id) if stop == STOP else page.invoke(stop)
    assert stopped.status_code == 200, stopped.json
    page.wait_for_end(run_id)
    assert page.boards[port].written == ["sniffbt\n", "stopscan\n"]
    assert not page.boards[port].board.scanning
    assert page.invoke(READ, **NEWEST).json["result"]["running"] == []
    assert page.service.get(run_id)[0].state == "done"


@pytest.mark.parametrize("mode", [None, "disabled", "memory"])
def test_no_survey_is_saved_without_ble_disk_consent(tmp_path, mode):
    with desktop(tmp_path, page_path=PAGE, history_mode=mode) as page:
        live = page.invoke(READ, **NEWEST).json["result"]
        reply = page.invoke(START, review(page, "COM7"), port="COM7")
        assert reply.status_code == 409, reply.json
        assert "BLE history" in live["startReason"]
        assert live["startReason"] == reply.json["error"]
        assert not page.service.list()
        assert not any(conn.written for conn in page.boards.values())


def test_ble_rechecks_disk_availability_after_confirmation(page):
    assert not page.invoke(READ, **NEWEST).json["result"]["startReason"]
    decision = review(page, "COM7")
    with patch("src.ui.web.ble_history_runtime.BleHistoryRuntime.segments", side_effect=OSError):
        assert page.invoke(START, decision, port="COM7").status_code == 409
    assert not page.service.list()
    assert not page.boards["COM7"].written


def test_ble_surveys_on_two_boards_keep_both_outcomes(page):
    runs = {}
    for port in page.boards:
        reply = page.invoke(START, review(page, port), port=port)
        assert reply.status_code == 200, reply.json
        run_id = reply.json["result"]["runId"]
        runs[run_id] = port
        page.wait_for_row(run_id)
    live = page.invoke(READ, **NEWEST).json["result"]
    for run_id, port in runs.items():
        assert page.invoke(STOP, runId=run_id).status_code == 200
        page.wait_for_end(run_id)
        assert not page.boards[port].board.scanning
    latest = page.invoke(READ, **NEWEST).json["result"]["latest"]
    assert {run["runId"] for run in latest} == set(runs)
    assert {run["runId"]: run["port"] for run in live["running"]} == runs
    assert all(run["board"].endswith(run["port"]) for run in live["running"])
    assert {row["device_source"] for row in live["reports"]["rows"]} == set(page.boards)


def test_ble_start_requires_review_of_this_board_and_revision(page):
    snapshot = page.client.get(COMMANDS).json
    start = next(c for c in snapshot["commands"] if c["id"] == START)
    assert start["dangerClass"] == ["TX", "WRITES"]
    assert start["roles"] == ["operator"] and start["confirmation"] == "required"
    assert start["requestSchema"] == {"port": "string"}
    assert page.invoke(START, port="other").status_code == 403
    assert page.invoke(START, port="COM7", mode="wifi").status_code == 409
    assert page.invoke(START, port="COM7", plaintext_ack=True).status_code == 409
    decision = review(page, "COM7")
    assert page.invoke(START, decision, port="COM8").status_code == 403
    assert page.invoke(START, decision, port="COM7").status_code == 403
    decision = review(page, "COM7")
    page.boot["revision"] += 1
    stale = page.invoke(START, decision, port="COM7")
    assert stale.status_code == 409 and stale.json["stale"]
    assert not page.service.list()
    assert not any(conn.written for conn in page.boards.values())


def test_ble_start_needs_csrf_at_confirmation(page):
    decision = review(page, "COM7")
    page.headers.clear()
    assert page.invoke(START, decision, port="COM7").status_code == 403
    assert not page.service.list()
    assert not any(conn.written for conn in page.boards.values())


def test_ble_start_refuses_a_changed_danger_after_review(page):
    decision = review(page, "COM7")
    with patch.object(safety, "device_danger", return_value=safety.LAB_ONLY):
        reply = page.invoke(START, decision, port="COM7")
    assert reply.status_code == 409 and reply.json["refused"]
    assert not page.service.list()
    assert not page.boards["COM7"].written


def test_ble_reports_the_board_gate_refusal_after_start(page):
    decision = review(page, "COM7")
    page.boards["COM7"]._hand(PROMPT)
    reply = page.invoke(START, decision, port="COM7")
    assert reply.status_code == 200, reply.json
    page.wait_for_end(reply.json["result"]["runId"])
    reports = page.invoke(READ, **NEWEST).json["result"]
    assert not reports["running"]
    latest, = reports["latest"]
    assert latest["runId"] == reply.json["result"]["runId"]
    assert latest["state"] == "failed" and "Dead Man" in latest["message"]
    assert not page.boards["COM7"].written
