"""Child tabs don't get a close event when their parent closes. The main window must wait for
flash and update workers because destroying a running QThread can abort the process. Shared
serial connections also need a single owner for password prompts.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import types

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def isolated_settings(tmp_path, monkeypatch):
    import src.config.settings as S
    monkeypatch.setattr(S, "SETTINGS_DIR", tmp_path, raising=False)
    monkeypatch.setattr(S, "SETTINGS_PATH", tmp_path / "settings.json", raising=False)
    return S


@pytest.fixture(autouse=True)
def _fast_offline_window(monkeypatch):
    """Avoid network lookups and PowerShell drive scans during window construction."""
    import src.core.backends.sd_backend as sd
    monkeypatch.setattr(sd, "detect_sd_cards", lambda *a, **k: [], raising=False)
    from src.core.flash_engine import FlashEngine
    monkeypatch.setattr(FlashEngine, "list_variants", lambda self, profile: [], raising=False)


def _make_window():
    from src.core.cross_comm import EventBus, TargetPool
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.ui.qt.main_window import CyberControllerWindow

    bus = EventBus()
    return CyberControllerWindow(DeviceManager(), FlashEngine(), bus, TargetPool(bus))


class _FakeWorker:
    """Record the timeout and report a running thread until wait() joins it."""

    def __init__(self):
        self._running = True
        self.wait_ms = None

    def isRunning(self):
        return self._running

    def wait(self, ms=None):
        self.wait_ms = ms
        self._running = False
        return True


def test_closeevent_joins_flashtab_bg_workers(qapp, isolated_settings):
    win = _make_window()
    worker = _FakeWorker()
    win._flash_tab._bg_workers.add(worker)
    win.close()
    assert worker.wait_ms is not None, "closeEvent did not wait on the FlashTab background worker"
    assert worker.isRunning() is False


def test_flashtab_shutdown_joins_flash_detect_op_workers(qapp, isolated_settings):
    # Shutdown must also join workers held outside _bg_workers.
    win = _make_window()
    ft = win._flash_tab
    flash_w, detect_w, op_w = _FakeWorker(), _FakeWorker(), _FakeWorker()
    ft._worker = flash_w
    ft._detect_worker = detect_w
    ft._op_worker = op_w
    try:
        ft.shutdown()
        assert flash_w.wait_ms is not None, "shutdown did not wait on the flash worker"
        assert detect_w.wait_ms is not None, "shutdown did not wait on the detect worker"
        assert op_w.wait_ms is not None, "shutdown did not wait on the op worker"
    finally:
        win.close()


def test_closeevent_joins_update_workers(qapp, isolated_settings):
    win = _make_window()
    update_w, self_update_w = _FakeWorker(), _FakeWorker()
    win._update_worker = update_w
    win._self_update_worker = self_update_w
    win.close()
    assert update_w.wait_ms is not None, "closeEvent did not wait on the update-check worker"
    assert self_update_w.wait_ms is not None, "closeEvent did not wait on the self-update worker"


def test_dms_single_check_line_across_coowned_callbacks(qapp, isolated_settings, monkeypatch):
    win = _make_window()
    try:
        conn = types.SimpleNamespace(is_connected=True, write=lambda *_a: None)
        win._pterm_conns["COM7"] = conn
        win._device_tab._devtab_line_cbs["COM7"] = lambda *_a: None
        # DeviceTab._on_line_received resolves the emitting connection via get_connection.
        monkeypatch.setattr(win._dm, "get_connection", lambda port: conn if port == "COM7" else None)

        calls = []
        # Both handlers share the same DeadManAuth. A duplicate response could cost another
        # password attempt and trigger a wipe.
        win._dms_auth.check_line = lambda line, send_fn: (calls.append(line), False)[1]

        line = "suicide-gate: enter 'unlock <password>'"
        win._pterm_on_line("COM7", line)
        win._device_tab._on_line_received("COM7", line)  # Same line, second callback.

        assert calls == [line], f"DMS prompt was processed {len(calls)}x on a co-owned port (want 1x)"
    finally:
        win.close()


def test_dms_pterm_still_handles_port_it_owns_alone(qapp, isolated_settings):
    # The terminal still owns prompts on ports the Devices tab doesn't share.
    win = _make_window()
    try:
        conn = types.SimpleNamespace(is_connected=True, write=lambda *_a: None)
        win._pterm_conns["COM7"] = conn
        win._device_tab._devtab_line_cbs.pop("COM7", None)

        calls = []
        win._dms_auth.check_line = lambda line, send_fn: (calls.append(line), False)[1]

        line = "suicide-gate: enter 'unlock <password>'"
        win._pterm_on_line("COM7", line)
        assert calls == [line], "terminal must handle DMS on a port it owns alone"
    finally:
        win.close()


def test_flashtab_shutdown_joins_batch_worker(qapp, isolated_settings):
    # The batch worker lives outside _bg_workers. Destroying it mid-write can leave the board
    # unbootable or send callbacks to deleted widgets.
    win = _make_window()
    ft = win._flash_tab
    batch_w = _FakeWorker()
    ft._batch_worker = batch_w
    try:
        ft.shutdown()
        assert batch_w.wait_ms is not None, "shutdown did not wait on the batch worker"
        assert batch_w.isRunning() is False
    finally:
        win.close()


def test_flash_releases_open_port_before_esptool(qapp, isolated_settings, monkeypatch):
    # Windows opens COM ports exclusively. Release the serial monitor before esptool tries to
    # open the same port.
    win = _make_window()
    ft = win._flash_tab
    released: list[str] = []
    monkeypatch.setattr(ft._dm, "close_connection", lambda port, owner=None: released.append(port))
    try:
        ft._release_port_for_flash("COM7")
        assert released == ["COM7"], "flash must release the port before spawning esptool"
    finally:
        win.close()


def test_release_port_for_flash_never_raises(qapp, isolated_settings, monkeypatch):
    # A monitor cleanup error mustn't block flashing.
    win = _make_window()
    ft = win._flash_tab

    def _boom(port, owner=None):
        raise RuntimeError("dm exploded")

    monkeypatch.setattr(ft._dm, "close_connection", _boom)
    try:
        ft._release_port_for_flash("COM7")
    finally:
        win.close()
