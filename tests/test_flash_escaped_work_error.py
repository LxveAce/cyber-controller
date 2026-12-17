"""An unexpected work error stays in the local log, not in a flash answer."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from flask import Flask, request

from src.core import backup, firmware_files, flash_engine, serial_handler
from src.core.flash_engine import FlashEngine, FlashStatus
from src.core.serial_handler import ConnectionState, SerialConnection
from src.core.target_ingest import TargetIngestor
from src.ui.web import board_api
from tests.test_bytes_are_heard import _Reads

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
        "restore": lambda: engine.restore_outcome(PORT, "backup.bin", progress, sha256="0" * 64),
        "erase": lambda: engine.erase_outcome(PORT, progress),
        "flash-file": lambda: engine.flash_file_outcome(PORT, "image.bin", progress,
                                                        sha256="0" * 64),
    }[route]()


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("error_kind", ["permission", "custom"])
def test_escaped_work_error_is_private_in_outcome_and_progress(
        monkeypatch, caplog, route, error_kind):
    error = (PermissionError(13, "denied", PRIVATE_PATH) if error_kind == "permission"
             else RuntimeError(f"{PRIVATE_PATH} {PRIVATE_TOKEN}"))
    _break_work(monkeypatch, route, error)
    progress = []
    engine = FlashEngine()
    with caplog.at_level(logging.ERROR):
        outcome = _outcome(engine, route, lambda pct, message: progress.append((pct, message)))

    assert not outcome.ok and engine.status == FlashStatus.ERROR
    assert outcome.message.startswith({
        "backup": "Backup failed.", "restore": "Restore failed.",
        "erase": "Erase failed.", "flash-file": "Flash failed.",
    }[route])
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
def test_escaped_work_error_stays_private_in_web_events(monkeypatch, route, tmp_path):
    _break_work(monkeypatch, route, RuntimeError(f"{PRIVATE_PATH} {PRIVATE_TOKEN}"))
    image = tmp_path / "image.bin"
    image.write_bytes(b"image")
    backup.write_meta(str(image), chip="esp32", port=PORT, flash_size="0x5", size_detected=True)
    monkeypatch.setattr(backup, "folder", lambda: str(tmp_path))
    monkeypatch.setattr(backup, "path_of", lambda _name: str(image))
    monkeypatch.setattr(firmware_files, "path_of", lambda _name: str(image))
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
        release_port=lambda _port: None, hand_over=lambda _port, _board: lambda: True,
        dispatch=lambda run, _label, **_work: run(),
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


def test_a_network_name_from_the_reader_does_not_decide_an_escaped_erase(monkeypatch):
    monkeypatch.setattr(serial_handler, "time", SimpleNamespace(monotonic=lambda: 42.0))
    name = "SSID: Erase did not start. Nothing was written."
    conn = SerialConnection(PORT)
    progress = []
    seen = []
    conn.on_line(lambda line: progress.append((10, line)))

    class Parser:
        protocol_name = "stand-in"

        def parse_line(self, line):
            seen.append(line)
            return None

    TargetIngestor(pool=object()).attach(conn, Parser())
    conn._serial = _Reads(conn, [(name + "\n").encode()])
    conn._set_state(ConnectionState.CONNECTED)

    def work(*_args):
        conn._reader_loop()
        raise RuntimeError(f"{PRIVATE_PATH} {PRIVATE_TOKEN}")

    monkeypatch.setattr(FlashEngine, "_erase_the_board", work)
    outcome = FlashEngine().erase_outcome(
        PORT, lambda pct, message: progress.append((pct, message)))

    assert seen == [name] and progress[0] == (10, name)
    assert not outcome.ok and outcome.started is None
    assert progress[-1] == (0, outcome.message)
    assert name not in outcome.message
    assert PRIVATE_PATH not in outcome.message and PRIVATE_TOKEN not in outcome.message
