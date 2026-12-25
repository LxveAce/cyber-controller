from __future__ import annotations


def test_qt_worker_logs_a_non_os_fault(caplog):
    from src.ui.qt.flash_tab import _OpWorker

    def fail(_progress):
        raise RuntimeError("runner bug")

    _OpWorker(fail).run()

    assert "Flash operation failed" in caplog.text
    assert "runner bug" in caplog.text
