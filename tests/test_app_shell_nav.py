"""The sidebar drives the hidden tab widget. Loadout changes must keep destinations and
device status in sync with the visible tools.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtCore import QTimer  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

from src.ui.qt.page_layout import PageLayout  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _make_window():
    from src.core.cross_comm import EventBus, TargetPool
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.ui.qt.main_window import CyberControllerWindow
    bus = EventBus()
    return CyberControllerWindow(DeviceManager(), FlashEngine(), bus, TargetPool(bus))


def _quiesce(win):
    try:
        win._health.stop()
    except Exception:  # noqa: BLE001
        pass
    for t in win.findChildren(QTimer):
        t.stop()


@pytest.fixture
def win(qapp):
    w = _make_window()
    _quiesce(w)
    yield w
    try:
        w.close()
    except Exception:  # noqa: BLE001
        pass
    w.deleteLater()
    qapp.processEvents()


_SURFACES = {"rig", "hunt", "operate", "crack", "map", "settings"}


def test_app_shell_is_the_splitter_top_widget(win):
    assert isinstance(win._app_shell, PageLayout)
    assert win._main_splitter.widget(0) is win._app_shell   # shell is the top slot
    assert win._main_splitter.count() == 2                  # shell + terminal (unchanged shape)


def test_tabs_live_inside_the_shell_content(win):
    assert win._app_shell._content is not None
    assert win._tabs.count() == 6                            # the 5 verb surfaces + pinned Settings


def test_shell_sidebar_has_a_destination_per_surface(win):
    dests = set(win._app_shell._destinations)
    assert _SURFACES <= dests, f"missing shell nav destinations: {_SURFACES - dests}"


def test_shell_nav_selects_the_surface_in_the_tabs(win):
    win._app_shell.select_destination("rig")
    assert win._tabs.currentWidget() is win._rig_surface
    win._app_shell.select_destination("hunt")
    assert win._tabs.currentWidget() is win._hunt_surface
    win._app_shell.select_destination("crack")
    assert win._tabs.currentWidget() is win._crack_surface


def test_tab_bar_is_hidden_sidebar_is_sole_nav(win):
    assert win._tabs.tabBar().isHidden()
    win._app_shell.select_destination("map")
    assert win._tabs.currentWidget() is win._map_surface
    win._app_shell.select_destination("rig")
    assert win._tabs.currentWidget() is win._rig_surface


def test_tab_bar_stays_hidden_after_a_loadout_change(win):
    # Rebuilding the tabs for a loadout must leave the strip hidden. Qt preserves the explicit
    # hide while tabBarAutoHide is off.
    from src.config.loadout import default_loadout
    win.apply_loadout(default_loadout(), persist=False)
    assert win._tabs.tabBar().isHidden()


def test_detach_stays_reachable_with_the_bar_hidden(win):
    # With the tab strip hidden, detach must remain available from the palette, shortcut and
    # API.
    labels = [c.label for c in win._palette._commands]
    assert "Detach Current Tab" in labels
    assert callable(win._tabs.detach_current)


def test_shell_sidebar_mirrors_the_visible_tab_set(win):
    # A loadout can hide a tool. The sidebar must drop its destination too.
    from src.config.loadout import default_loadout
    win.apply_loadout(default_loadout(), persist=False)
    for key, surface in win._shell_surfaces.items():
        present = win._tabs.indexOf(surface) >= 0
        dest = win._app_shell._destinations[key]
        assert (not dest.isHidden()) == present, f"{key} sidebar visibility != tab presence"


def test_shell_sidebar_highlights_the_current_tab(win):
    win._tabs.setCurrentWidget(win._rig_surface)
    assert win._app_shell._destinations["rig"].isChecked()
    win._tabs.setCurrentWidget(win._settings_tab)
    assert win._app_shell._destinations["settings"].isChecked()
    assert not win._app_shell._destinations["rig"].isChecked()   # only one active


def test_device_sidebar_folded_into_the_app_shell(win):
    from PyQt5.QtWidgets import QFrame
    assert isinstance(win._device_sidebar, QFrame)
    anc, in_shell = win._device_sidebar.parent(), False
    while anc is not None:
        if anc is win._app_shell:
            in_shell = True
            break
        anc = anc.parent()
    assert in_shell, "device-sidebar is not inside the app-shell"
    assert win._sidebar_device_list is not None


def test_binder_refresh_devices_repushes_device_status(win):
    # refresh_devices can invoke the binder repeatedly as the device set changes.
    pushed = []
    win._app_shell_binder._push_device_status = lambda: pushed.append(1)
    win._app_shell_binder.refresh_devices()
    assert pushed, "refresh_devices() did not re-push device status"


def test_device_refresh_repushes_the_app_shell_status(win):
    # Device count and armed status can change after construction, independently of bus badges.
    calls = []
    win._app_shell_binder.refresh_devices = lambda: calls.append(1)
    win._refresh_sidebar_devices()
    assert calls, "_refresh_sidebar_devices did not re-push the app-shell device status"


def test_armed_state_reaches_the_app_shell_end_to_end(win):
    from src.models.device import Device
    dev = Device(port="COM15", firmware="marauder", connected=True)
    dev.arm_state = "armed"
    win._dm.add_device(dev)
    win._refresh_sidebar_devices()
    assert win._app_shell._status["armed"].text() == "ARMED"
    dev.connected = False
    win._refresh_sidebar_devices()
    assert win._app_shell._status["armed"].text() == ""


def test_rail_is_driven_by_nav_model(win):
    # Follow visible_nav() so a surface without a provider stays out of both navigation lists.
    import src.core.nav_model as nav
    titles = [win._tabs.tabText(i) for i in range(win._tabs.count())]
    expected = [n.label for n in nav.visible_nav(win._nav_capabilities())] + [nav.settings_node().label]
    assert titles == expected
    assert "SENSE" not in titles
    assert "sense" not in win._app_shell._destinations
