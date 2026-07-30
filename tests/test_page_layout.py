from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication, QLabel, QWidget  # noqa: E402

from src.ui.qt.page_layout import (  # noqa: E402
    POSTURE_OFFENSE,
    POSTURE_RECON,
    PageLayout,
)


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_frame_builds_with_empty_slots(qapp):
    p = PageLayout()
    assert p.posture == POSTURE_RECON
    assert p.collapsed is False
    assert p._destinations == {}


def test_destinations_select_and_emit(qapp):
    p = PageLayout()
    p.add_destination("wifi", "Wi-Fi", "📶")
    p.add_destination("ble", "BLE", "📱")
    got = []
    p.destination_selected.connect(got.append)
    p.select_destination("ble")
    assert got == ["ble"]
    assert p._destinations["ble"].isChecked() and not p._destinations["wifi"].isChecked()
    p.add_destination("wifi", "Wi-Fi again")
    assert len(p._destinations) == 2


def test_count_badge_shows_and_hides(qapp):
    p = PageLayout()
    p.add_destination("captures", "Captures")
    p.set_badge("captures", 3)
    assert "(3)" in p._destinations["captures"].text()
    p.set_badge("captures", 0)
    assert "(0)" not in p._destinations["captures"].text()
    p.set_badge("nope", 5)


def test_status_fields_set_and_hide(qapp):
    p = PageLayout()
    # isHidden() reflects the explicit visibility flag (isVisible() needs the window shown,
    # which never happens in an offscreen test).
    p.set_status("link", "LoRa", color=None)
    assert p._status["link"].text() == "LoRa" and not p._status["link"].isHidden()
    p.set_status("link", "")
    assert p._status["link"].isHidden()
    p.set_status("bogus", "x")


def test_posture_escalation_is_a_boundary_not_a_one_click_flip(qapp):
    # Security-relevant: escalating to Offense must NOT flip on one click. It emits a request;
    # only the host's post-auth set_posture applies it (mirrors domain_view's active boundary).
    p = PageLayout()
    requests, changes = [], []
    p.posture_escalation_requested.connect(requests.append)
    p.posture_changed.connect(changes.append)

    p._on_posture_clicked()             # click to escalate
    assert p.posture == POSTURE_RECON   # did NOT flip — still Recon
    assert requests == [POSTURE_OFFENSE]  # emitted the authorization request
    assert changes == []                # nothing actually changed yet

    p.set_posture(POSTURE_OFFENSE)      # host authorised -> apply
    assert p.posture == POSTURE_OFFENSE and changes == [POSTURE_OFFENSE]

    p._on_posture_clicked()             # de-escalating to Recon is safe -> applies directly
    assert p.posture == POSTURE_RECON and changes == [POSTURE_OFFENSE, POSTURE_RECON]
    assert requests == [POSTURE_OFFENSE]  # no escalation request on a de-escalation

    p.set_posture(POSTURE_RECON)
    assert changes == [POSTURE_OFFENSE, POSTURE_RECON]


def test_sidebar_collapses(qapp):
    p = PageLayout()
    p.add_destination("wifi", "Wi-Fi", "📶")
    assert p.collapsed is False
    full = p._destinations["wifi"].text()
    p.toggle_sidebar()
    assert p.collapsed is True and p.nav_mode == "rail"
    # Labels must stay legible on the narrow touch rail.
    rail_text = p._destinations["wifi"].text()
    assert rail_text != full
    assert "\n" in rail_text and "Wi-Fi" in rail_text
    assert p._sidebar.maximumWidth() == 64
    p.toggle_sidebar()
    assert p.collapsed is False and p.nav_mode == "sidebar"


def test_set_nav_mode_three_modes(qapp):
    p = PageLayout()
    p.add_destination("wifi", "Wi-Fi", "📶")
    d = p._destinations["wifi"]

    p.set_nav_mode("sidebar")
    assert p.nav_mode == "sidebar" and p.collapsed is False
    assert "\n" not in d.text() and "Wi-Fi" in d.text()
    assert p._sidebar.maximumWidth() == 220

    p.set_nav_mode("rail")                                       # the 7" touch deck
    assert p.nav_mode == "rail" and p.collapsed is True
    assert "\n" in d.text() and "Wi-Fi" in d.text()
    assert p._sidebar.maximumWidth() == 64 and p._sidebar.minimumWidth() == 64

    p.set_nav_mode("bottombar")
    assert p.nav_mode == "bottombar" and p.collapsed is True

    p.set_nav_mode("garbage")
    assert p.nav_mode == "sidebar"


def test_primary_action_docks_on_rail_only(qapp):
    from PyQt5.QtWidgets import QPushButton
    p = PageLayout()
    p.add_destination("wifi", "Wi-Fi", "📶")
    btn = QPushButton("Start")
    p.set_primary_action(btn)
    # The full sidebar already shows this action inline.
    assert p.nav_mode == "sidebar" and not p._primary_bar.isVisibleTo(p)
    p.set_nav_mode("rail")
    assert p._primary_bar.isVisibleTo(p)
    assert btn.parent() is not None
    p.set_primary_action(None)
    assert not p._primary_bar.isVisibleTo(p)


def test_touch_density_applies_and_clears(qapp):
    p = PageLayout()
    p.set_touch_density(44)                       # a touch deck -> 44px hit-target floor
    assert "min-height: 44px" in p.styleSheet()
    p.set_touch_density(28)                       # a pointer profile -> 28px
    assert "min-height: 28px" in p.styleSheet()
    p.set_touch_density(0)
    assert p.styleSheet() == ""


def test_set_content_replaces(qapp):
    p = PageLayout()
    a, b = QLabel("A"), QLabel("B")
    p.set_content(a)
    assert p._content is a
    p.set_content(b)
    assert p._content is b and a.parent() is None


def test_omnibar_emits_nonempty(qapp):
    p = PageLayout()
    seen = []
    p.omnibar_submitted.connect(seen.append)
    p._omnibar.setText("  scan wifi  ")
    p._on_omnibar()
    assert seen == ["scan wifi"]
    p._omnibar.setText("   ")
    p._on_omnibar()
    assert seen == ["scan wifi"]


def test_content_lives_in_the_frame_not_a_separate_window(qapp):
    # A detached child could open a separate window.
    p = PageLayout()
    c = QWidget()
    p.set_content(c)
    assert c.window() is p.window()
