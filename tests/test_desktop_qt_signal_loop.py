"""The Qt window's signal handling against a real Qt event loop (offscreen, no window).

The signal is raised from another thread while the main thread sits inside the Qt loop, so the
handler can only run when the shell's timer gives the interpreter a turn. Without that timer the
loop would not end, and the safety timer below would end it and fail the test.
"""
from __future__ import annotations

import signal
import threading
import time

import pytest

pytest.importorskip("PyQt5.QtCore")

from src.ui.web import desktop_qt  # noqa: E402

SIGNALS = [signal.SIGTERM] + ([signal.SIGBREAK] if hasattr(signal, "SIGBREAK") else [])


@pytest.mark.parametrize("signum", SIGNALS)
def test_a_signal_from_outside_ends_the_running_qt_loop(qapp, signum):
    from PyQt5.QtCore import QTimer

    reasons = []

    def quit_for(reason):
        reasons.append(reason)
        qapp.quit()

    def send():
        time.sleep(0.2)
        if signal.getsignal(signum) is not signal.SIG_DFL:   # never end the test run itself
            signal.raise_signal(signum)

    safety = QTimer()
    safety.setSingleShot(True)
    safety.timeout.connect(lambda: quit_for("the signal never reached Python"))
    safety.start(5000)
    sender = threading.Thread(target=send, daemon=True)
    started = time.monotonic()
    with desktop_qt.quit_on_termination(
            lambda: quit_for("signal"), lambda: desktop_qt.start_signal_pump(QTimer)):
        sender.start()
        qapp.exec_()
    safety.stop()
    sender.join(5)

    assert reasons == ["signal"]
    assert time.monotonic() - started < 3.0
