"""Operate Home delegates navigation to the host so only one analyzer receives device events."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402

from src.ui.qt.operate_home import OperateHome, build_operate_home  # noqa: E402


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
