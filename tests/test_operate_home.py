"""Operate Home delegates navigation to the host so only one analyzer receives device events."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402

from src.ui.qt.layout_profile import layout_profile, operate_home_layout  # noqa: E402
from src.ui.qt.operate_home import OperateHome, build_operate_home  # noqa: E402
from src.ui.qtshell.theme import colors as C  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_starts_on_the_domain_grid(qapp):
    h = OperateHome()
    assert h.current_domain() is None
    assert h._grid is not None


def test_selecting_wifi_navigates_to_the_real_surface(qapp):
    h = OperateHome()
    seen: list[str] = []
    h.navigate_requested.connect(seen.append)
    h._grid.domain_selected.emit("wifi")
    assert seen == ["wifi"]
    assert h.current_domain() is None
    assert h.domain_view("wifi") is None


def test_selecting_ble_navigates_to_the_real_surface(qapp):
    h = OperateHome()
    seen: list[str] = []
    h.navigate_requested.connect(seen.append)
    h._grid.domain_selected.emit("ble")
    assert seen == ["ble"]
    assert h.domain_view("ble") is None


def test_tools_and_settings_navigate(qapp):
    h = OperateHome()
    seen: list[str] = []
    h.navigate_requested.connect(seen.append)
    h._grid.domain_selected.emit("tools")
    h._grid.domain_selected.emit("settings")
    assert seen == ["tools", "settings"]
    assert h.domain_view("tools") is None and h.domain_view("settings") is None


def test_gps_and_subghz_are_greyed_roadmap_tiles(qapp):
    # GPS and Sub-GHz have no destination yet. Even direct calls must leave those tiles
    # inactive.
    h = OperateHome()
    assert set(h._grid.roadmap_keys()) == {"gps", "subghz"}
    seen: list[str] = []
    h.navigate_requested.connect(seen.append)
    for key in ("gps", "subghz"):
        assert not h._grid._cards[key].isEnabled()
        assert h.domain_view(key) is None
    h.show_domain("gps")
    assert seen == []


def test_build_operate_home_returns_a_single_operate_home(qapp):
    home = build_operate_home()
    assert isinstance(home, OperateHome)


def test_build_operate_home_navigates_wifi_ble(qapp):
    home = build_operate_home()
    assert home.domain_view("wifi") is None and home.domain_view("ble") is None
    seen: list[str] = []
    home.navigate_requested.connect(seen.append)
    home._grid.domain_selected.emit("wifi")
    assert seen == ["wifi"]
    assert home.current_domain() is None


def test_connection_pill_reflects_connection_state(qapp):
    h = OperateHome()
    h.set_summary(0, 0, 0, "")
    assert C.TEXT_MUTED in h._summary._pill.styleSheet()
    h.set_summary(1, 0, 0, "safe")
    assert C.SUCCESS in h._summary._pill.styleSheet()
    h.set_summary(1, 0, 0, "arming")
    assert C.WARNING in h._summary._pill.styleSheet()


def test_set_actions_builds_the_one_tap_strip(qapp):
    from src.protocols.base import CommandInfo
    h = OperateHome()
    fired: list[str] = []
    h.set_actions([CommandInfo("scanall", "WiFi"), CommandInfo("channel", "WiFi", args="ch")],
                  run_fn=lambda ci: fired.append(ci.name), send=lambda *a, **k: None,
                  ready_fn=lambda ci: (lambda: (True, "")), safe_state_fn=lambda: None)
    assert [c.name for c, _ in h._strip._tiles] == ["scanall", "channel"]
    h._strip._tiles[0][1].click()
    assert fired == ["scanall"]


def test_empty_catalog_shows_honest_hint_not_invented_tiles(qapp):
    h = OperateHome()
    h.set_actions([], run_fn=lambda ci: None, send=lambda *a, **k: None,
                  ready_fn=lambda ci: (lambda: (True, "")), safe_state_fn=lambda: None)
    assert h._strip._tiles == []
    assert h._strip._stop_btn is not None
    assert h._strip._hint.text() != ""


def test_refresh_readiness_gates_a_disconnected_tile(qapp):
    from src.protocols.base import CommandInfo
    h = OperateHome()
    h.set_actions([CommandInfo("scanall", "WiFi")], run_fn=lambda ci: None,
                  send=lambda *a, **k: None,
                  ready_fn=lambda ci: (lambda: (False, "connect the device first")),
                  safe_state_fn=lambda: None)
    h.refresh_readiness()
    assert not h._strip._tiles[0][1].isEnabled()


def test_go_deeper_grid_still_navigates_after_the_rework(qapp):
    h = OperateHome()
    assert h._deeper_lbl.text() == "Go deeper"
    seen: list[str] = []
    h.navigate_requested.connect(seen.append)
    h._grid.domain_selected.emit("wifi")
    assert seen == ["wifi"]


def test_apply_home_layout_sheds_chrome_on_compact(qapp):
    from src.protocols.base import CommandInfo
    h = OperateHome()
    h.set_actions([CommandInfo("scanall", "WiFi")], lambda ci: None, lambda *a, **k: None,
                  lambda ci: (lambda: (True, "")), lambda: None)
    h._apply_home_layout(operate_home_layout(layout_profile(1440, 900, touch=False, dpi=96)))
    assert not h._summary._metrics["devices"].isHidden()
    assert not h._deeper_lbl.isHidden()
    # The connection indicator and STOP must stay visible even on the smallest layout.
    h._apply_home_layout(operate_home_layout(layout_profile(400, 800, touch=False, dpi=96)))
    assert h._summary._metrics["devices"].isHidden()
    assert h._deeper_lbl.isHidden()
    assert not h._summary._pill.isHidden()
    assert not h._strip._stop_btn.isHidden()


def test_apply_home_layout_touch_hit_target(qapp):
    from src.protocols.base import CommandInfo
    h = OperateHome()
    h.set_actions([CommandInfo("scanall", "WiFi")], lambda ci: None, lambda *a, **k: None,
                  lambda ci: (lambda: (True, "")), lambda: None)
    h._apply_home_layout(operate_home_layout(layout_profile(1440, 900, touch=True, dpi=96)))
    assert h._strip._tiles[0][1].minimumHeight() == 44
    assert h._strip._stop_btn.minimumHeight() == 44


def test_relayout_home_debounces_on_size_class(qapp):
    h = OperateHome()
    h.resize(400, 800)
    qapp.processEvents()
    h._relayout_home()
    first = h._last_home_size
    h._relayout_home()
    assert h._last_home_size == first and first is not None
