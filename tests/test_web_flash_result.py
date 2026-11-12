"""The flash route reports the engine's verdict, and the reason, in its final event."""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.models.device import Device
from src.ui.web.app import create_app

PORT = "COM-FAKE-RESULT"


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


class _SizeCheckOnlyEngine(FlashEngine):
    """Runs the engine's real size check over a scripted esptool result. No tool, no port."""

    def __init__(self, declared_mb, detected_line, rc=0):
        super().__init__()
        self._declared_mb, self._detected_line, self._rc = declared_mb, detected_line, rc

    def _do_flash(self, port, profile, progress):
        def run(capture):
            capture(self._detected_line)
            return self._rc

        return self._flash_with_size_warning(
            self._declared_mb, lambda line: progress(0, line), progress, run)


def _final_flash_event(engine):
    dm = DeviceManager()
    dm.add_device(Device(port=PORT, name="fake board"))
    app, sio = create_app(dm, engine, EventBus(), TargetPool())
    events = []
    sio.emit = lambda name, payload=None, **_kw: events.append((name, payload))
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
    try:
        response = client.post("/api/flash", json={"port": PORT, "profile_id": "Bruce"},
                               headers={"X-CSRF-Token": "tok"})
        assert response.status_code == 200, response.get_data(as_text=True)
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()
    done = [payload for name, payload in events if name == "flash_progress" and payload.get("done")]
    assert len(done) == 1
    return done[0]


def test_a_flash_predicted_not_to_boot_is_reported_as_failed_with_the_reason():
    done = _final_flash_event(_SizeCheckOnlyEngine(16, "Detected flash size: 4MB"))
    assert done["success"] is False
    assert done["percent"] == 0
    assert done["message"].startswith("Flash failed")
    assert "16MB" in done["message"] and "4MB" in done["message"]
    assert "will not boot" in done["message"]


def test_a_matching_image_is_still_reported_as_complete():
    done = _final_flash_event(_SizeCheckOnlyEngine(4, "Detected flash size: 4MB"))
    assert done == {"port": PORT, "percent": 100, "message": "Flash complete",
                    "done": True, "success": True}


def test_a_failed_write_is_reported_as_failed():
    done = _final_flash_event(_SizeCheckOnlyEngine(4, "A fatal error occurred", rc=2))
    assert done["success"] is False and done["message"] == "Flash failed"
