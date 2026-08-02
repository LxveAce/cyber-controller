"""Rebuilding Home's action strip closes any open OpPanel, so only a change of port or firmware
should trigger it. The rebuild selects the console device even if the user never opens Control.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtCore import QTimer  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _no_blocking_sd_probe(monkeypatch):
    import src.core.backends.sd_backend as sd
    monkeypatch.setattr(sd, "detect_sd_cards", lambda *a, **k: [])


def _make_window():
    from src.core.cross_comm import EventBus, TargetPool
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.ui.qt.main_window import CyberControllerWindow
    bus = EventBus()
    return CyberControllerWindow(DeviceManager(), FlashEngine(), bus, TargetPool(bus))


def _quiesce(win) -> None:
    try:
        win._health.stop()
    except Exception:  # noqa: BLE001
        pass
    for timer in win.findChildren(QTimer):
        timer.stop()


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


def _wire_fake_device(win, monkeypatch, dev):
    """Record console selections without populating the device combo."""
    primed: list[str] = []
    monkeypatch.setattr(win, "_primary_operate_port", lambda: dev.port)
    monkeypatch.setattr(win._hub.dm, "get_device", lambda p: dev if p == dev.port else None)
    monkeypatch.setattr(win._operate_console, "select_device", lambda p: primed.append(p))
    win._home_actions_key = None   # force the first call to be a "change"
    return primed


def test_strip_rebuilds_only_on_firmware_change_not_on_the_poll(win, monkeypatch):
    from src.models.device import Device
    home = win._operate_home
    calls: list[int] = []
    orig = home.set_actions
    monkeypatch.setattr(
        home, "set_actions",
        lambda *a, **k: (calls.append(len(a[0]) if a else 0), orig(*a, **k))[1])
    dev = Device(port="COM7", firmware="marauder", connected=True)
    primed = _wire_fake_device(win, monkeypatch, dev)

    win._refresh_home_actions()
    assert len(calls) == 1
    assert home._strip._tiles
    assert primed == ["COM7"]

    win._refresh_home_actions()
    assert len(calls) == 1

    dev.firmware = "lxveos"
    win._refresh_home_actions()
    assert len(calls) == 2
    assert primed == ["COM7", "COM7"]


def test_disconnect_yields_the_honest_empty_strip(win, monkeypatch):
    from src.models.device import Device
    home = win._operate_home
    dev = Device(port="COM7", firmware="marauder", connected=True)
    _wire_fake_device(win, monkeypatch, dev)
    win._refresh_home_actions()
    assert home._strip._tiles

    monkeypatch.setattr(win, "_primary_operate_port", lambda: "")
    win._refresh_home_actions()
    assert home._strip._tiles == []
    assert home._strip._stop_btn is not None


def test_stop_mode_is_arm_for_lxveos_and_a_verb_for_marauder(win, monkeypatch):
    from src.models.device import Device
    home = win._operate_home

    dev = Device(port="COM7", firmware="lxveos", connected=True)
    _wire_fake_device(win, monkeypatch, dev)
    win._refresh_home_actions()
    assert home._strip._supports_arm is True  # STOP disarms through safe_state.
    assert home._strip._stop_ci is None

    dev2 = Device(port="COM8", firmware="marauder", connected=True)
    _wire_fake_device(win, monkeypatch, dev2)
    win._refresh_home_actions()
    assert home._strip._supports_arm is False
    assert home._strip._stop_ci is not None
