from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from src.ui.web.workspace.handlers import power_lease
from tests.workspace.test_power_lease import (
    CANCEL,
    CHECK,
    DRAFT,
    ENABLE,
    HOLD,
    RELEASE,
    result,
    review,
    start,
)
from tests.workspace.test_power_lease import desk as desk


def test_receiver_lock_cannot_hold_up_sleep_start_or_cancellation(desk, monkeypatch):
    monkeypatch.setattr(power_lease, "READY_WAIT", 0.1, raising=False)
    desk.receivers.claim("radio", "reader")
    before = result(desk.send(CHECK))
    decision = review(desk)
    preference = desk.field.loaded_service("desktop_sleep")
    window = power_lease._Window(desk.receivers, desk.runtime["cc_runtime_work"],
                                 desk.system.request, DRAFT["minutes"], DRAFT["includeJobs"])
    with patch.object(power_lease, "_Window", return_value=window), ThreadPoolExecutor(1) as pool:
        with desk.receivers._lock:
            reply = pool.submit(desk.send, ENABLE, DRAFT, decision).result(timeout=1)
            assert reply.status_code == 503
            assert reply.json["error"] == (
                "Sleep prevention did not start in time and was cancelled. Try again."
            )
            assert preference.lock.acquire(blocking=False)
            preference.lock.release()
            assert window.cancel.is_set() and preference.window is None
            status = result(desk.send(CHECK))
            assert status["state"] == "off" and status["generation"] == before["generation"] + 1
            assert desk.send(CANCEL, {"generation": before["generation"]}).status_code == 409
            pool.submit(preference.cancel_all).result(timeout=1)

    window.worker.join(timeout=1)
    assert not window.worker.is_alive()
    assert not desk.system.calls


def test_first_sample_within_deadline_still_holds_and_releases(desk):
    assert power_lease.READY_WAIT == 2.0
    desk.receivers.claim("radio", "reader")
    held = start(desk)
    assert held["state"] == "held" and held["claims"] == 1
    stopped = result(desk.send(CANCEL, {"generation": held["generation"]}))
    assert stopped["state"] == "cancelled"
    assert desk.system.flags == [HOLD, RELEASE]
