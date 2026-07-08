"""A sidebar click selects the active device in the Devices tab."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def isolated_settings(tmp_path, monkeypatch):
    import src.config.settings as S
    monkeypatch.setattr(S, "SETTINGS_DIR", tmp_path)
    monkeypatch.setattr(S, "SETTINGS_PATH", tmp_path / "settings.json")
    return S


@pytest.fixture(autouse=True)
def _no_blocking_sd_probe(monkeypatch):
    """SoftwareTab probes for SD cards with PowerShell on Windows. Stub it to avoid blocking
    window creation.
    """
    import src.core.backends.sd_backend as sd
    monkeypatch.setattr(sd, "detect_sd_cards", lambda *a, **k: [])


def _quiesce(win) -> None:
    from PyQt5.QtCore import QTimer
    try:
        win._health.stop()
    except Exception:  # noqa: BLE001
        pass
    for timer in win.findChildren(QTimer):
        timer.stop()


@pytest.fixture
def make_window(qapp, isolated_settings):
    from src.core.cross_comm import EventBus, TargetPool
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.ui.qt.main_window import CyberControllerWindow

    created: list = []

    def _factory():
        bus = EventBus()
        win = CyberControllerWindow(DeviceManager(), FlashEngine(), bus, TargetPool(bus))
        created.append(win)
        _quiesce(win)
        return win

    yield _factory

    for win in created:
        try:
            win.close()
        except Exception:  # noqa: BLE001
            pass
        win.deleteLater()
    qapp.processEvents()


def _select_in_sidebar(win, port: str) -> None:
    from PyQt5.QtCore import Qt

    lst = win._sidebar_device_list
    for i in range(lst.count()):
        item = lst.item(i)
        if item is not None and item.data(Qt.UserRole) == port:
            lst.setCurrentItem(item)
            return
    raise AssertionError(f"no sidebar row for {port!r}; rows="
                         f"{[lst.item(i).data(Qt.UserRole) for i in range(lst.count())]}")


def test_sidebar_selection_sets_devices_tab_active_device(make_window):
    from src.models.device import Device

    win = make_window()
    win._dm.add_device(Device(port="COMA", name="Board A"))
    win._dm.add_device(Device(port="COMB", name="Board B"))
    win._refresh_sidebar_devices()

    assert win._device_tab._active_port == ""

    _select_in_sidebar(win, "COMB")
    assert win._device_tab._active_port == "COMB"

    _select_in_sidebar(win, "COMA")
    assert win._device_tab._active_port == "COMA"


def test_device_selected_signal_has_a_subscriber(make_window):
    """Emit directly to check the connection independently of the sidebar list."""
    from src.models.device import Device

    win = make_window()
    win._dm.add_device(Device(port="COM7", name="Solo"))
    win.device_selected.emit("COM7")
    assert win._device_tab._active_port == "COM7"


def test_periodic_sidebar_refresh_does_not_force_the_devices_tab(make_window):
    """A timer refresh restores the highlight every three seconds. Emitting device_selected then
    would keep pulling the user back to Devices.
    """
    from PyQt5.QtCore import Qt
    from src.models.device import Device

    win = make_window()
    win._dm.add_device(Device(port="COMB", name="Board B"))
    win._refresh_sidebar_devices()
    _select_in_sidebar(win, "COMB")
    assert win._device_tab._active_port == "COMB"

    # Settings is always in the loadout.
    win._tabs.setCurrentWidget(win._settings_tab)
    assert win._tabs.currentWidget() is win._settings_tab

    win._refresh_sidebar_devices()

    assert win._tabs.currentWidget() is win._settings_tab, (
        "periodic sidebar refresh force-switched the main tabs back to Connect > Devices"
    )
    cur = win._sidebar_device_list.currentItem()
    assert cur is not None and cur.data(Qt.UserRole) == "COMB"
