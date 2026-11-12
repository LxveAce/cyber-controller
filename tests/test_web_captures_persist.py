"""The capture library must outlive the process that recorded it.

The desktop window and browser mode both build their runtime through ``_build_web_runtime``. A
handshake captured in one run has to be listed, with its recovered password, in the next.
"""

from __future__ import annotations

import pytest

pytest.importorskip("flask")
pytest.importorskip("flask_socketio")

from src.core.cross_comm import EventBus, TargetPool  # noqa: E402
from src.core.device_manager import DeviceManager  # noqa: E402
from src.core.flash_engine import FlashEngine  # noqa: E402
from src.core.install import captures_dir  # noqa: E402
from src.models.capture import CaptureRecord  # noqa: E402
from src.ui.web import app as webapp  # noqa: E402


def _runtime():
    app, _socketio, begin_close, finish_close = webapp._build_web_runtime(
        DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
        host="127.0.0.1", port=5000, audit=None, desktop_token=None)
    return app, begin_close, finish_close


def _close(begin_close, finish_close):
    begin_close()
    finish_close()


def test_capture_recorded_in_one_run_is_listed_in_the_next():
    app, begin_close, finish_close = _runtime()
    try:
        app.config["cc_hub"].captures.add(CaptureRecord(
            bssid="aa:bb:cc:dd:ee:ff", capture_type="pmkid", ssid="lab-ap",
            crack_status="cracked", password="correct horse"))
    finally:
        _close(begin_close, finish_close)

    assert (captures_dir() / "captures.json").is_file()

    app, begin_close, finish_close = _runtime()
    try:
        restored = app.config["cc_hub"].captures.all()
    finally:
        _close(begin_close, finish_close)

    assert [(c.bssid, c.capture_type, c.ssid, c.password) for c in restored] == [
        ("aa:bb:cc:dd:ee:ff", "pmkid", "lab-ap", "correct horse")]


def test_a_fresh_profile_starts_with_an_empty_library_and_writes_nothing():
    app, begin_close, finish_close = _runtime()
    try:
        assert app.config["cc_hub"].captures.all() == []
    finally:
        _close(begin_close, finish_close)

    assert not (captures_dir() / "captures.json").exists()
