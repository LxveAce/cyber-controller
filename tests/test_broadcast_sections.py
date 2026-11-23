"""Broadcast addresses connected devices together. The Console owns per-device firmware
selection. Single-port plans still underpin broadcasts. Qt runs offscreen.
"""
from __future__ import annotations

import os
import types

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402

from src.core.cross_comm import EventBus, TargetPool  # noqa: E402
from src.core.cross_comm_hub import CrossCommHub  # noqa: E402
from src.core.device_manager import DeviceManager  # noqa: E402
from src.models.device import Device  # noqa: E402
from src.ui.qt.broadcast_tab import BroadcastBar  # noqa: E402
from src.ui.qt.operate_tab import OperateTab  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _bar():
    dm = DeviceManager()
    bus = EventBus()
    hub = CrossCommHub(dm, bus, TargetPool(bus))
    return BroadcastBar(hub.broadcast, dm, bus), dm


def test_broadcast_is_fanout_only_no_sections(qapp):
    bar, dm = _bar()
    assert not hasattr(bar, "_sections")
    assert not hasattr(bar, "_sections_layout")
    assert not hasattr(bar, "_empty_hint")
    assert bar._buttons, "fan-out verb buttons must still exist"
    assert bar._stop_btn is not None
    dm.add_device(Device(port="COM7", firmware="marauder", connected=True))
    bar._on_timer()
    assert not hasattr(bar, "_sections")


def test_console_force_firmware_sets_and_clears_forced(qapp):
    dm = DeviceManager()
    dm.add_device(Device(port="COM7", firmware="marauder", connected=True))
    tab = OperateTab(dm)               # __init__ reloads devices + selects the only connected one
    assert tab._active_port == "COM7"

    # Force to the first real firmware in the combo (index 0 is "Clear forced firmware").
    tab._fw_combo.setCurrentIndex(1)
    forced_key = tab._fw_combo.itemData(1)
    dev = dm.get_device("COM7")
    assert dev.firmware == str(forced_key) and dev.firmware_forced is True

    # Selecting "Clear forced firmware" releases the force (keeps the firmware, no re-probe).
    tab._fw_combo.setCurrentIndex(0)
    assert dm.get_device("COM7").firmware_forced is False


def test_console_force_firmware_traces_to_the_terminal(qapp):
    # Forcing firmware changes which commands a device accepts. The terminal must record that
    # choice.
    from src.core.activity_log import activity_log
    seen: list[tuple[str, str, str]] = []
    activity_log().line.connect(lambda s, lvl, t: seen.append((s, lvl, t)))
    dm = DeviceManager()
    dm.add_device(Device(port="COM7", firmware="marauder", connected=True))
    tab = OperateTab(dm)
    tab._fw_combo.setCurrentIndex(1)
    tab._fw_combo.setCurrentIndex(0)
    ops = [(lvl, t) for s, lvl, t in seen if s == "operate"]
    assert any(lvl == "warn" and "forced firmware" in t for lvl, t in ops)
    assert any("cleared forced firmware" in t for _lvl, t in ops)


def test_console_force_combo_first_item_is_honest_clear_label(qapp):
    dm = DeviceManager()
    dm.add_device(Device(port="COM7", firmware="marauder", connected=True))
    tab = OperateTab(dm)
    # Clearing a forced selection does not probe the board.
    assert tab._fw_combo.itemText(0) == "Clear forced firmware"
    assert tab._fw_combo.itemData(0) is None


def test_plan_for_port_targets_only_that_port(qapp):
    from src.core.broadcast import BroadcastVerb
    bar, dm = _bar()
    # A board with no live connection is skipped, so each has one.
    for port in ("COM7", "COM8"):
        dm.attach_connection(Device(port=port, firmware="marauder"),
                             types.SimpleNamespace(is_connected=True))
    plan = bar._engine.plan_for_port("COM7", BroadcastVerb.FIND_APS)
    assert [c.port for c in plan.concrete] == ["COM7"]


def test_plan_raw_single_port_classifies_and_skips_unknown(qapp):
    bar, dm = _bar()
    dm.add_device(Device(port="COM7", firmware="marauder", connected=True))
    plan = bar._engine.plan_raw("COM7", "scanap", label="Scan APs")
    assert [c.port for c in plan.concrete] == ["COM7"]
    assert plan.concrete[0].command == "scanap"
    assert plan.action.label == "Scan APs"

    skip = bar._engine.plan_raw("COM_NONE", "scanap")
    assert skip.concrete == [] and skip.skipped
