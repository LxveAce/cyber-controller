"""Offscreen smoke test for the Qt Software-OS tab. Drive scan is mocked (no hardware/network)."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _drain_drive_scan(tab, qapp):
    """Process events until the scan worker populates the drive list."""
    w = tab._drive_scan
    if w is not None:
        w.wait()
    qapp.processEvents()


def test_software_tab_lists_oses_and_drives(qapp, monkeypatch):
    from src.ui.qt import software_tab
    monkeypatch.setattr(software_tab.sd, "detect_sd_cards",
                        lambda *_a, **_k: [{"device": r"\\.\PhysicalDrive9", "name": "USB", "size": 16 << 30}])
    tab = software_tab.SoftwareTab()
    _drain_drive_scan(tab, qapp)

    ids = {tab._os_combo.itemData(i) for i in range(tab._os_combo.count())}
    assert {"tails", "kali", "arch"} <= ids
    assert tab._os_desc.text()

    assert tab._drive_combo.count() == 1
    assert tab._drive_combo.itemData(0).device == r"\\.\PhysicalDrive9"

    tab._resolved = object()
    tab._os_combo.setCurrentIndex((tab._os_combo.currentIndex() + 1) % tab._os_combo.count())
    assert tab._resolved is None


class _FakeSignal:
    def __init__(self) -> None:
        self._slots: list = []

    def connect(self, fn) -> None:
        self._slots.append(fn)

    def emit(self, *args) -> None:
        for fn in list(self._slots):
            fn(*args)


class _FakeResolver:
    """Control the resolver's running state without a thread or network request."""

    def __init__(self, entry, offline) -> None:
        self.entry = entry
        self.offline = offline
        self._running = False
        self.done = _FakeSignal()
        self.finished = _FakeSignal()

    def start(self) -> None:
        self._running = True

    def isRunning(self) -> bool:  # noqa: N802 (Qt API name)
        return self._running


def test_flash_double_click_does_not_orphan_inflight_resolver(qapp, monkeypatch):
    """A second click must keep the running resolver alive. Replacing its last reference can
    abort Qt.
    """
    from src.ui.qt import software_tab
    monkeypatch.setattr(software_tab.sd, "detect_sd_cards",
                        lambda *_a, **_k: [{"device": r"\\.\PhysicalDrive9", "name": "USB", "size": 16 << 30}])
    monkeypatch.setattr(software_tab, "_ResolveWorker", _FakeResolver)
    tab = software_tab.SoftwareTab()
    _drain_drive_scan(tab, qapp)

    assert tab._resolved is None
    tab._on_flash()
    first = tab._resolver
    assert isinstance(first, _FakeResolver) and first.isRunning()
    assert not tab._btn_flash.isEnabled(), "Flash OS must be disabled while the auto-resolve is pending"

    tab._on_check()
    assert tab._resolver is first, "in-flight resolve QThread was orphaned by a re-entrant check"

    first.done.emit(None, "")
    assert tab._btn_flash.isEnabled()
    first._running = False
    first.finished.emit()
    assert tab._resolver is None
    tab._on_check()
    assert tab._resolver is not None and tab._resolver is not first


def test_shutdown_waits_for_running_workers(qapp, monkeypatch):
    """Shutdown must join both workers. Destroying a running thread can abort the process during
    a USB write.
    """
    from src.ui.qt import software_tab
    monkeypatch.setattr(software_tab.sd, "detect_sd_cards", lambda *_a, **_k: [])
    tab = software_tab.SoftwareTab()

    class _W:
        def __init__(self) -> None:
            self.waited = False
            self._run = True

        def isRunning(self) -> bool:  # noqa: N802
            return self._run

        def wait(self, *_a) -> bool:
            self.waited = True
            self._run = False
            return True

    resolver, worker = _W(), _W()
    tab._resolver = resolver
    tab._worker = worker
    tab.shutdown()
    assert resolver.waited, "shutdown must wait for the in-flight resolve worker"
    assert worker.waited, "shutdown must wait for the running OS-flash worker"


def test_drive_scan_runs_off_the_gui_thread(qapp, monkeypatch):
    """The tab loads at startup, when a PowerShell drive scan would block the event loop."""
    import threading

    from src.ui.qt import software_tab

    gui_ident = threading.get_ident()
    seen: dict = {}

    def fake_detect(*_a, **_k):
        seen["ident"] = threading.get_ident()
        return [{"device": r"\\.\PhysicalDrive9", "name": "USB", "size": 16 << 30}]

    monkeypatch.setattr(software_tab.sd, "detect_sd_cards", fake_detect)
    tab = software_tab.SoftwareTab()
    _drain_drive_scan(tab, qapp)

    assert seen.get("ident") is not None
    assert seen["ident"] != gui_ident
    assert tab._drive_combo.itemData(0).device == r"\\.\PhysicalDrive9"


def test_the_flash_worker_fetches_into_the_private_folder(qapp, monkeypatch, tmp_path):
    from src.ui.qt import software_tab

    asked, fetched_into = [], []
    monkeypatch.setattr(software_tab.sd, "private_cache_dir",
                        lambda name, *_a: asked.append(name) or str(tmp_path))

    def download(_url, dest_dir, *_a, **_k):
        fetched_into.append(dest_dir)
        raise ValueError("stop here")

    monkeypatch.setattr(software_tab.oc, "download", download)
    entry = software_tab.oc.get_image("arch")
    resolved = software_tab.oc.Resolved("arch", "v", "https://example.invalid/a.iso", "iso",
                                        "image_sig")
    target = software_tab.sd.DriveTarget.from_card({"device": "fake-disk"})
    software_tab._OSFlashWorker(entry, resolved, target).run()

    assert asked == ["os_arch"]
    assert fetched_into == [str(tmp_path)]
