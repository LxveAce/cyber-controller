"""The main window must mount the same widget instances its attributes expose, in the order shown
on the navigation rail.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import (  # noqa: E402
    QApplication,
    QCheckBox,
    QComboBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTextBrowser,
    QTextEdit,
)


# Tab title and window attribute in nav_model.visible_nav() order.
EXPECTED_TABS = [
    # RIG — get a rig ready: Devices/Health/Nodes/Firmware/Software OS/Mesh. See test_rig_surface_subtabs.
    ("RIG", "_rig_surface"),
    ("HUNT", "_hunt_surface"),
    ("OPERATE", "_operate_surface"),
    ("CRACK", "_crack_surface"),
    ("MAP", "_map_surface"),
    # Settings — the pinned utility surface.
    ("Settings", "_settings_tab"),
    # How-To is in the Help menu (CC-6); Operate Home is an OPERATE sub-view (P2.5) — neither is top-level.
]


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def isolated_settings(tmp_path, monkeypatch):
    import src.config.settings as S
    monkeypatch.setattr(S, "SETTINGS_DIR", tmp_path)
    monkeypatch.setattr(S, "SETTINGS_PATH", tmp_path / "settings.json")
    return S


def _make_window():
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.core.cross_comm import EventBus, TargetPool
    from src.ui.qt.main_window import CyberControllerWindow

    bus = EventBus()
    return CyberControllerWindow(DeviceManager(), FlashEngine(), bus, TargetPool(bus))


def test_tab_count_is_6(qapp, isolated_settings):
    # 6 top-level surfaces: the 5 Spade verbs (RIG/HUNT/OPERATE/CRACK/MAP) + the pinned Settings. P2.5 wired
    # the rail from nav_model.visible_nav(), collapsing the old 7 noun tabs (which included the double-Operate).
    win = _make_window()
    assert win._tabs.count() == len(EXPECTED_TABS) == 6


def test_lands_on_operate_home_launcher(qapp, isolated_settings):
    # P2.5: the double-Operate is gone — Operate Home is the launcher sub-view of the ONE OPERATE surface, and
    # the window lands on it (OPERATE selected + its Home sub-view current).
    win = _make_window()
    assert win._tabs.currentWidget() is win._operate_surface
    assert win._operate_surface.currentWidget() is win._operate_home


def test_rig_surface_subtabs(qapp, isolated_settings):
    # P2.5 folds the old Flash + Connect surfaces into RIG — Devices (leads), Health, Nodes, Firmware,
    # Software OS, and Mesh (Cross-Comm re-homed here from the dissolved Analyze bundle). The re-parented
    # widgets are the SAME objects the window still exposes on named attrs.
    win = _make_window()
    surface = win._rig_surface
    titles = [surface.tabText(i) for i in range(surface.count())]
    assert titles == ["Devices", "Health", "Nodes", "Firmware", "Software OS", "Mesh"]
    assert surface.widget(0) is win._device_tab, "Devices sub-tab must be the DeviceTab object"
    assert surface.widget(1) is win._health_tab, "Health sub-tab must be the HealthTab object"
    assert surface.widget(2) is win._nodes_tab, "Nodes sub-tab must be the NodesTab object"
    assert surface.widget(3) is win._flash_tab, "Firmware sub-tab must be the FlashTab object"
    assert surface.widget(4) is win._software_tab, "Software OS sub-tab must be the SoftwareTab object"
    assert surface.widget(5) is win._cross_comm_tab, "Mesh sub-tab must be the CrossCommTab object"
    # None of these are direct top-level tabs anymore (the old Flash/Connect labels are gone too).
    toplevel = [win._tabs.tabText(i) for i in range(win._tabs.count())]
    for gone in ("Devices", "Health", "Software OS", "Firmware", "Flash", "Connect", "Cross-Comm"):
        assert gone not in toplevel, f"{gone!r} should be a RIG sub-tab, not top-level"
    assert "RIG" in toplevel


def test_operate_surface_subtabs(qapp, isolated_settings):
    win = _make_window()
    surface = win._operate_surface
    titles = [surface.tabText(i) for i in range(surface.count())]
    assert titles == ["Home", "Control", "Macros"]
    assert surface.widget(0) is win._operate_home, "Home sub-view must be the OperateHome launcher"
    assert surface.widget(1) is win._operate_action, "Control must be the merged Operate splitter"
    assert surface.widget(2) is win._macro_tab, "Macros sub-tab must be the MacroTab object"
    merged = {win._operate_action.widget(i) for i in range(win._operate_action.count())}
    assert win._broadcast_bar in merged, "fan-out BroadcastBar must live in the merged Control screen"
    assert win._operate_console in merged, "single-device console must live in the merged Control screen"
    toplevel = [win._tabs.tabText(i) for i in range(win._tabs.count())]
    for gone in ("Targets", "Control", "Macros", "Home", "Operate Home"):
        assert gone not in toplevel, f"{gone!r} should be inside OPERATE, not top-level"
    assert "OPERATE" in toplevel


def test_map_surface_subtabs(qapp, isolated_settings):
    win = _make_window()
    surface = win._map_surface
    titles = [surface.tabText(i) for i in range(surface.count())]
    assert titles == ["Wardrive", "Multi-Wardrive", "Flock Map"]
    assert surface.widget(0) is win._wardrive_tab, "Wardrive sub-tab must be the WardriveTab object"
    assert surface.widget(1) is win._wardrive_multi_tab, "Multi-Wardrive must be the WardriveMultiTab object"
    assert surface.widget(2) is win._flock_heatmap, "Flock Map must be the FlockHeatmapTab object"
    toplevel = [win._tabs.tabText(i) for i in range(win._tabs.count())]
    for gone in ("Wardrive", "Multi-Wardrive", "Flock Map", "Survey"):
        assert gone not in toplevel, f"{gone!r} should be a MAP sub-tab, not top-level"
    assert "MAP" in toplevel


def test_ble_analyzer_fed_by_ingestor_events(qapp, isolated_settings):
    # The signal runs on the GUI thread here, so the analyzer model updates synchronously.
    from src.protocols import get_protocol

    win = _make_window()

    class _Conn:
        port = "COM4"

        def __init__(self) -> None:
            self._cbs = []

        def on_line(self, cb) -> None:
            self._cbs.append(cb)

        def feed(self, line: str) -> None:
            for cb in list(self._cbs):
                cb(line)

    conn = _Conn()
    win._ingestor.attach(conn, get_protocol("marauder"))
    conn.feed("BLE: 12:34:56:78:9a:bc Name: Fitbit RSSI: -44")

    dev = win._ble_analyzer.model.get("12:34:56:78:9a:bc")
    assert dev is not None, "the ingestor's ble_found event never reached the analyzer model"
    assert dev.rssi == -44 and dev.name == "Fitbit"


def test_hunt_surface_subtabs(qapp, isolated_settings):
    # Unavailable analyzers should leave no empty tabs.
    win = _make_window()
    surface = win._hunt_surface
    members = {surface.widget(i) for i in range(surface.count())}
    titles = [surface.tabText(i) for i in range(surface.count())]
    expected = []
    if win._wifi_analyzer is not None:
        expected.append("Wi-Fi")
        assert win._wifi_analyzer in members, "Wi-Fi analyzer must live in HUNT"
    if win._ble_analyzer is not None:
        expected.append("BLE")
        assert win._ble_analyzer in members, "BLE analyzer must live in HUNT"
    expected += ["Targets", "Graph"]
    assert titles == expected
    assert win._targets_tab in members, "Targets sub-tab must be the TargetsTab object, in HUNT"
    assert win._network_tab in members, "Graph sub-tab must be the NetworkTab object, in HUNT"
    toplevel = [win._tabs.tabText(i) for i in range(win._tabs.count())]
    for gone in ("Graph", "Targets", "Analyze", "Network"):
        assert gone not in toplevel
    assert "HUNT" in toplevel


def test_crack_surface_subtabs(qapp, isolated_settings):
    win = _make_window()
    surface = win._crack_surface
    titles = [surface.tabText(i) for i in range(surface.count())]
    assert titles == ["Crack Lab"]
    assert surface.widget(0) is win._crack_lab_tab, "Crack Lab sub-tab must be the CrackLabTab object"
    rig_members = {win._rig_surface.widget(i) for i in range(win._rig_surface.count())}
    assert win._cross_comm_tab in rig_members, "Cross-Comm (Mesh) re-homes to RIG, not CRACK"
    toplevel = [win._tabs.tabText(i) for i in range(win._tabs.count())]
    assert "Crack Lab" not in toplevel and "CRACK" in toplevel


def test_tab_titles_and_order(qapp, isolated_settings):
    win = _make_window()
    titles = [win._tabs.tabText(i) for i in range(win._tabs.count())]
    assert titles == [t for t, _ in EXPECTED_TABS]


def test_each_tab_widget_identity(qapp, isolated_settings):
    win = _make_window()
    for i, (title, attr) in enumerate(EXPECTED_TABS):
        assert hasattr(win, attr), f"window is missing attribute {attr!r} for tab {title!r}"
        assert win._tabs.widget(i) is getattr(win, attr), (
            f"tab #{i} {title!r} is not the widget held by {attr!r}"
        )


def test_verb_order_is_the_mission_arc(qapp, isolated_settings):
    win = _make_window()
    titles = [win._tabs.tabText(i) for i in range(win._tabs.count())]
    assert titles == ["RIG", "HUNT", "OPERATE", "CRACK", "MAP", "Settings"]


def test_broadcast_tab_widget_inventory(qapp, isolated_settings):
    # STOP ALL must remain accessible from the broadcast bar.
    win = _make_window()
    bar = win._broadcast_bar
    assert isinstance(bar._stop_btn, QPushButton)
    assert "STOP" in bar._stop_btn.text().upper()
    assert isinstance(bar._status, QLabel)


def test_cross_comm_tab_widget_inventory(qapp, isolated_settings):
    t = _make_window()._cross_comm_tab
    assert isinstance(t._pool_table, QTableWidget) and t._pool_table.columnCount() == 6
    assert isinstance(t._action_table, QTableWidget)
    assert isinstance(t._rule_list, QListWidget)
    for attr in ("_stream_card", "_rules_card", "_action_card"):
        assert hasattr(t, attr), f"CrossCommTab missing {attr!r}"
    for btn in ("_refresh_pool_btn", "_clear_pool_btn", "_add_rule_btn", "_remove_rule_btn"):
        assert isinstance(getattr(t, btn), QPushButton), f"CrossCommTab.{btn} not a QPushButton"


def test_health_tab_widget_inventory(qapp, isolated_settings):
    t = _make_window()._health_tab
    for g in ("_cpu_gauge", "_ram_gauge", "_disk_gauge", "_batt_gauge"):
        assert getattr(t, g) is not None, f"HealthTab missing gauge {g!r}"
    assert isinstance(t._device_table, QTableWidget)
    assert hasattr(t, "_dev_card")


def test_macro_tab_widget_inventory(qapp, isolated_settings):
    t = _make_window()._macro_tab
    assert isinstance(t._macro_list, QListWidget)
    assert isinstance(t._steps_table, QTableWidget)
    assert isinstance(t._macro_name_label, QLabel)
    for combo in ("_port_combo", "_speed_combo"):
        assert isinstance(getattr(t, combo), QComboBox), f"MacroTab.{combo} not a QComboBox"
    for btn in ("_btn_record", "_btn_stop", "_btn_play", "_btn_save"):
        assert isinstance(getattr(t, btn), QPushButton), f"MacroTab.{btn} not a QPushButton"
    for var in ("_var_mac", "_var_ssid", "_var_channel"):
        assert isinstance(getattr(t, var), QLineEdit), f"MacroTab.{var} not a QLineEdit"


def test_howto_widget_inventory(qapp, isolated_settings):
    # The window creates How-To on demand.
    from src.ui.qt.howto_tab import HowToTab

    t = HowToTab()
    assert isinstance(t._view, QTextBrowser)


def test_howto_available_via_help_not_tabstrip(qapp, isolated_settings):
    win = _make_window()
    assert hasattr(win, "_on_howto")
    assert not hasattr(win, "_howto_tab")


def test_terms_available_in_help_menu(qapp, isolated_settings):
    # WS-10: Terms of Service & Use is reachable from the Help menu, not a tab.
    from PyQt5.QtWidgets import QMenu
    win = _make_window()
    assert hasattr(win, "_on_terms")
    help_menu = next((m for m in win.menuBar().findChildren(QMenu)
                      if m.title().replace("&", "") == "Help"), None)
    assert help_menu is not None
    actions = [a.text().replace("&", "") for a in help_menu.actions()]
    assert any("Terms of Service" in a for a in actions), actions


def test_devices_tab_widget_inventory(qapp, isolated_settings):
    t = _make_window()._device_tab
    assert isinstance(t._device_list, QListWidget)
    assert isinstance(t._firmware_combo, QComboBox)
    assert isinstance(t._terminal, QTextEdit)
    assert isinstance(t._cmd_palette, QComboBox)
    assert isinstance(t._cmd_input, QLineEdit)
    for btn in ("_btn_connect", "_btn_disconnect", "_btn_send"):
        assert isinstance(getattr(t, btn), QPushButton), f"DeviceTab.{btn} not a QPushButton"
    # The BlueJammer panel must keep its STOP button.
    assert isinstance(t._bj_stop_btn, QPushButton)
    assert "STOP" in t._bj_stop_btn.text().upper()


def test_flash_tab_widget_inventory(qapp, isolated_settings):
    t = _make_window()._flash_tab
    for combo in ("_port_combo", "_profile_combo", "_variant_combo"):
        assert isinstance(getattr(t, combo), QComboBox), f"FlashTab.{combo} not a QComboBox"
    for btn in ("_btn_browse", "_btn_flash", "_btn_backup", "_btn_erase"):
        assert isinstance(getattr(t, btn), QPushButton), f"FlashTab.{btn} not a QPushButton"
    assert isinstance(t._progress, QProgressBar)
    assert isinstance(t._log_output, QTextEdit)
    assert isinstance(t._queue_list, QListWidget)
    assert isinstance(t._suicide_checkbox, QCheckBox)
    assert isinstance(t._vault_status, QLabel)
