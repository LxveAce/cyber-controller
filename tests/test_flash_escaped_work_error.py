"""An unexpected work error stays in the local log, not in a flash answer."""

from __future__ import annotations

import logging

import pytest
from flask import Flask, request

from src.core import backup, firmware_files, flash_engine
from src.core.flash_engine import FlashEngine, FlashStatus
from src.ui.web import board_api


PORT = "PORT-OF-A-TEST"
PRIVATE_PATH = r"C:\Users\someone\private\image.bin"
PRIVATE_TOKEN = "private-token-from-error"
ROUTES = ("backup", "restore", "erase", "flash-file")


def _break_work(monkeypatch, route, error, *, after_start=False):
    method = {
        "backup": "_backup_into_the_store",
        "restore": "_restore_from_the_store",
        "erase": "_erase_the_board",
        "flash-file": "_flash_a_file",
    }[route]
    started = []

    def broken(*_args, **_kwargs):
        if after_start:
            started.append(True)
        raise error

    monkeypatch.setattr(FlashEngine, method, broken)
    return started


def _outcome(engine, route, progress):
    return {
        "backup": lambda: engine.backup_outcome(PORT, progress),
        "restore": lambda: engine.restore_outcome(PORT, "backup.bin", progress),
        "erase": lambda: engine.erase_outcome(PORT, progress),
        "flash-file": lambda: engine.flash_file_outcome(PORT, "image.bin", progress),
    }[route]()


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("error", [
    PermissionError(13, "denied", PRIVATE_PATH),
    RuntimeError(f"{PRIVATE_PATH} {PRIVATE_TOKEN}"),
])
def test_escaped_work_error_is_private_in_outcome_and_progress(
        monkeypatch, caplog, route, error):
    _break_work(monkeypatch, route, error)
    progress = []
    engine = FlashEngine()
    with caplog.at_level(logging.ERROR):
        outcome = _outcome(engine, route, lambda pct, message: progress.append((pct, message)))

    assert not outcome.ok and engine.status == FlashStatus.ERROR
    assert outcome.message.startswith({"backup": "Backup failed.", "restore": "Restore failed.",
                                       "erase": "Erase failed.", "flash-file": "Flash failed."}[route])
    assert "diagnostic report" in outcome.message
    assert progress[-1] == (0, outcome.message)
    assert PRIVATE_PATH not in outcome.message
    assert PRIVATE_TOKEN not in outcome.message
    assert str(error) in caplog.text


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("after_start", [False, True])
def test_escaped_work_error_does_not_claim_a_write_never_began(
        monkeypatch, route, after_start):
    started = _break_work(
        monkeypatch, route, RuntimeError("Nothing was written. Erase did not start."),
        after_start=after_start)
    outcome = _outcome(FlashEngine(), route, None)

    assert started == ([True] if after_start else [])
    assert "Nothing was written" not in outcome.message
    assert "Erase did not start" not in outcome.message
    if route in ("restore", "flash-file"):
        assert outcome.wrote is None
    if route == "erase":
        assert outcome.started is None


@pytest.mark.parametrize("route", ROUTES)
def test_escaped_work_error_stays_private_in_web_events(monkeypatch, route):
    _break_work(monkeypatch, route, RuntimeError(f"{PRIVATE_PATH} {PRIVATE_TOKEN}"))
    monkeypatch.setattr(backup, "path_of", lambda _name: "fake-backup")
    monkeypatch.setattr(firmware_files, "what_is", lambda _name: object())
    monkeypatch.setattr(flash_engine, "written_as_it_is_at", lambda *_args: None)
    engine = FlashEngine()
    app = Flask(__name__)
    app.secret_key = "test-only"
    events = []
    board_api.register(
        app, engine=engine, emit=lambda name, data: events.append((name, data)),
        requires_auth=lambda fn: fn, requires_csrf=lambda fn: fn,
        body=lambda: request.get_json(), audit=lambda *_args, **_kwargs: None,
        load_settings=lambda: {}, limited=lambda: False, known_port=lambda _port: True,
        release_port=lambda _port: None, dispatch=lambda run, _label: run(),
        local_only=True, behind_proxy=False)
    response = app.test_client().post(
        f"/api/{route}", json={"port": PORT, "name": "image.bin", "confirm": True})

    assert response.status_code == 200
    assert events
    assert all(PRIVATE_PATH not in event["message"] and PRIVATE_TOKEN not in event["message"]
               for _name, event in events)
    final = [event for _name, event in events if event.get("done")]
    assert len(final) == 1 and final[0]["success"] is False
    if route in ("restore", "flash-file"):
        assert final[0]["wrote"] is None
    if route == "erase":
        assert final[0]["started"] is None
