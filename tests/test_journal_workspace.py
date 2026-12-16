import json
import multiprocessing
from unittest.mock import patch

import pytest
from flask import Flask

from src.core import recording_ledger as history
from src.integrations.ruview import client
from src.ui.web import ruview_api

START = "/api/ruview/recording/start"
LOCAL = "/api/ruview/recordings?local=1"


def _desktop(folder):
    app = Flask(__name__)
    app.testing = True
    with patch.object(ruview_api.app_settings, "SETTINGS_DIR", folder):
        ruview_api.register(
            app, requires_auth=lambda view: view, requires_csrf=lambda view: view,
            audit=lambda *args, **kwargs: None,
            load_settings=lambda: {"ruview": {"url": "http://localhost"}},
            patch_settings=lambda update: update,
        )
    return app.test_client()


def _reply(success):
    return {"success": success, "recording_id": None, "error": None, "watermark": None}


def _race(folder, name, ready, refused, results):
    desktop = _desktop(folder)

    def listing(target):
        ready.wait(30)
        return client.Listing([], 0)

    def start(target, chosen):
        results.put(("start", chosen))
        assert refused.wait(30)
        current = desktop.get(LOCAL).get_json()
        assert current["requests"][-1]["name"] == chosen
        assert current["requests"][-1]["outcome"] == "unanswered"
        assert current["last_refusal"]["name"] != chosen
        return _reply(True)

    with patch.object(client, "list_recordings", listing), \
            patch.object(client, "start_recording", start):
        response = desktop.post(START, json={"id": name, "exact": True})
        results.put((response.status_code, name))
        if response.status_code == 409:
            refused.set()


def test_two_desktops_race_for_one_slot(tmp_path):
    earlier = [{"name": "a" * 64, "requested_at": i} for i in range(history.LIMIT - 1)]
    (tmp_path / "ruview-starts.json").write_text(json.dumps(earlier), encoding="utf-8")
    ctx = multiprocessing.get_context("spawn")
    ready, refused, results = ctx.Barrier(2), ctx.Event(), ctx.Queue()
    writers = [ctx.Process(target=_race, args=(tmp_path, name, ready, refused, results))
               for name in ("walk", "run")]
    for writer in writers:
        writer.start()
    for writer in writers:
        writer.join(60)
    assert [writer.exitcode for writer in writers] == [0, 0]
    saved = _desktop(tmp_path).get(LOCAL).get_json()
    assert saved["remaining"] == 0
    assert saved["requests"][:-1] == earlier
    winner = saved["requests"][-1]
    assert winner["outcome"] == "started"
    loser = saved["last_refusal"]["name"]
    assert {winner["name"], loser} == {"walk", "run"}
    assert {results.get(timeout=5) for _ in range(3)} == {
        ("start", winner["name"]), (200, winner["name"]), (409, loser),
    }


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    monkeypatch.setattr(client, "list_recordings", lambda target: client.Listing([], 0))
    return _desktop(tmp_path)


def test_timeout_stays_unanswered_across_reopen_and_retry(desktop, tmp_path):
    timeout = client.RuViewError("timeout", "No reply", maybe_done=True)
    with patch.object(client, "start_recording", side_effect=[timeout, _reply(False)]) as start:
        first = desktop.post(START, json={"id": "walk", "ending": "aaaaaa"})
        assert first.status_code == 502 and first.get_json()["recording"] is None
        assert start.call_count == 1
        reopened = _desktop(tmp_path)
        assert reopened.post(START, json={"id": "walk_aaaaaa", "exact": True}).status_code == 200
    rows = _desktop(tmp_path).get(LOCAL).get_json()["requests"]
    assert [(row["name"], row["outcome"]) for row in rows] == [
        ("walk_aaaaaa", "unanswered"), ("walk_aaaaaa", "refused"),
    ]


def test_replies_match_slots_even_for_identical_names_and_times(desktop, tmp_path):
    def start(target, name):
        with patch.object(client, "start_recording", return_value=_reply(False)):
            assert desktop.post(START, json={"id": name, "exact": True}).status_code == 200
        return _reply(True)

    with patch.object(history.time, "time", return_value=123), \
            patch.object(client, "start_recording", start):
        assert desktop.post(START, json={"id": "walk", "exact": True}).status_code == 200
    rows = _desktop(tmp_path).get(LOCAL).get_json()["requests"]
    assert [row["outcome"] for row in rows] == ["started", "refused"]


def test_full_history_refuses_before_contacting_server(desktop, tmp_path):
    rows = [{"name": "earlier", "requested_at": 1}] * history.LIMIT
    (tmp_path / "ruview-starts.json").write_text(json.dumps(rows), encoding="utf-8")
    with patch.object(client, "list_recordings") as listing, \
            patch.object(client, "start_recording") as start:
        response = desktop.post(START, json={"id": "next"})
        assert response.status_code == 409
        listing.assert_not_called()
        start.assert_not_called()
    saved = _desktop(tmp_path).get(LOCAL).get_json()
    assert saved["requests"] == rows
    assert saved["last_refusal"]["name"] == "next"


def test_unwritable_history_prevents_start(desktop):
    with patch.object(history.files, "atomic_write_private", side_effect=OSError), \
            patch.object(client, "start_recording") as start:
        assert desktop.post(START, json={"id": "walk"}).status_code == 503
        start.assert_not_called()


def test_corrupt_history_is_never_replaced(desktop, tmp_path):
    path = tmp_path / "ruview-starts.json"
    data = b'[{"name":"walk","requested_at":1,"outcome":"started"}]'
    path.write_bytes(data)
    with patch.object(client, "start_recording") as start:
        assert desktop.post(START, json={"id": "walk"}).status_code == 503
        start.assert_not_called()
    assert path.read_bytes() == data


def test_definite_connection_failure_does_not_look_unanswered(desktop):
    error = client.RuViewError("unreachable", "No connection")
    with patch.object(client, "start_recording", side_effect=error):
        assert desktop.post(START, json={"id": "walk"}).status_code == 502
    assert desktop.get(LOCAL).get_json()["requests"][0]["outcome"] == "failed"


def test_longest_new_rows_fit_with_a_refusal(tmp_path):
    path = tmp_path / "ruview-starts.json"
    rows = [history.StartRequest(name="x" * 64, requested_at=253_402_300_799,
                                 request_id=f"{i:032x}", outcome="unanswered")
            for i in range(history.LIMIT - 1)]
    path.write_text(json.dumps(rows, separators=(",", ":")), encoding="utf-8")
    ledger = history.Ledger(path)
    ledger.record("y" * 64)
    with pytest.raises(history.Full):
        ledger.record("z" * 64)
    saved = history.Ledger(path).snapshot()
    assert saved["requests"][:-1] == rows
    assert saved["last_refusal"]["name"] == "z" * 64


def test_failed_result_write_preserves_the_reply_and_reservation(desktop, tmp_path):
    write = history.files.atomic_write_private

    def save_once(path, data):
        if path.exists():
            raise OSError
        write(path, data)

    with patch.object(history.files, "atomic_write_private", save_once), \
            patch.object(client, "start_recording", return_value=_reply(True)) as start:
        reply = desktop.post(START, json={"id": "walk", "exact": True}).get_json()
        assert reply["success"] is True
        assert "history" in reply["note"]
        start.assert_called_once()
    assert _desktop(tmp_path).get(LOCAL).get_json()["requests"][0]["outcome"] == "unanswered"
