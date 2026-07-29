"""Offscreen network graph tests use a recording sender and preserve user positions across
rebuilds.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _offense_posture():
    # test_target_action_gates_danger exercises the per-command confirm gate, which now sits BEHIND
    # the global posture master gate (src.core.posture). Run in Offense so the offensive action
    # reaches that downstream gate; reset to the safe default after so posture never leaks away.
    from src.core import posture
    posture.set_posture(posture.POSTURE_OFFENSE)
    yield
    posture.set_posture(posture.POSTURE_RECON)


def _make_tab(with_data: bool = True):
    from src.core.device_manager import DeviceManager
    from src.core.cross_comm import EventBus, TargetPool
    from src.core.action_resolver import ActionResolver
    from src.models.device import Device
    from src.models.target import Target, TargetType
    from src.ui.qt.network_tab import NetworkTab

    dm = DeviceManager()
    pool = TargetPool(EventBus())
    sent: "list[tuple[str, str]]" = []
    if with_data:
        dm.add_device(Device(port="COM7", name="Marauder", firmware="marauder", connected=True))
        pool.add(Target(mac="AA:BB:CC:DD:EE:FF", target_type=TargetType.AP, ssid="HomeNet",
                        channel=6, rssi=-40, device_source="COM7"))
    tab = NetworkTab(dm, pool, ActionResolver(dm), lambda port, cmd: sent.append((port, cmd)))
    return tab, sent


def _leaves(node):
    """Short menus are flat. Long menus group the same (label, callback) pairs by category."""
    out = []
    for label, target in node.actions:
        if callable(target):
            out.append((label, target))
        else:
            out.extend(target)
    return out


def test_empty_shows_placeholder(qapp):
    tab, _sent = _make_tab(with_data=False)
    assert "_placeholder" in tab._nodes
    assert len(tab._nodes) == 1


def test_builds_device_and_target_nodes_with_edge(qapp):
    tab, _sent = _make_tab()
    keys = set(tab._nodes)
    assert "dev:COM7" in keys
    assert any(k.startswith("tgt:") for k in keys)
    # An edge links the device to the target it discovered (device_source = COM7).
    assert tab._nodes["dev:COM7"]._edges, "device node should have an edge to its discovered target"


def test_reflash_refreshes_graph_via_device_poll(qapp):
    """DeviceManager emits no lifecycle events for the graph. Polling the device fingerprint
    catches firmware changes after a reflash without rebuilding on every tick.
    """
    tab, _sent = _make_tab()
    tab.isVisible = lambda: True  # Poll directly so the test never needs to show the widget.

    calls = []
    real_rebuild = tab.rebuild

    def _spy():
        calls.append(1)
        real_rebuild()

    tab.rebuild = _spy

    tab._poll_devices()
    assert calls == [], "poll must not rebuild when the device set is unchanged"

    dev = tab._dm.get_device("COM7")
    dev.firmware = "ghostesp"
    assert tab._device_fingerprint() != tab._device_fp, "a firmware change must move the fp"
    tab._poll_devices()
    assert calls == [1], "poll must rebuild exactly once when the device changed (graph un-stales)"
    assert tab._device_fp == tab._device_fingerprint(), "rebuild must refresh the recorded fp"

    tab._poll_devices()
    assert calls == [1], "poll must not re-fire once the fingerprint is current again"


def test_device_disconnect_reconnect_cycle_refreshes_graph(qapp):
    """A reflash can disconnect and reconnect a board without changing its firmware name. Both
    transitions must refresh the graph.
    """
    tab, _sent = _make_tab()
    tab.isVisible = lambda: True
    dev = tab._dm.get_device("COM7")

    fp_connected = tab._device_fp
    dev.connected = False
    assert tab._device_fingerprint() != fp_connected
    tab._poll_devices()
    fp_disconnected = tab._device_fp
    assert fp_disconnected == tab._device_fingerprint()

    dev.connected = True
    assert tab._device_fingerprint() != fp_disconnected
    calls = []
    real = tab.rebuild
    tab.rebuild = lambda: (calls.append(1), real())[1]
    tab._poll_devices()
    assert calls == [1], "the reconnect after a reflash must rebuild the graph"


def test_device_node_command_routes_through_send_cmd(qapp):
    tab, sent = _make_tab()
    dev_node = tab._nodes["dev:COM7"]
    assert dev_node.actions, "device node should list firmware commands"
    _label, cb = _leaves(dev_node)[0]
    cb()
    assert sent and sent[0][0] == "COM7"


def test_target_node_always_has_actions(qapp):
    tab, _sent = _make_tab()
    tgt_key = next(k for k in tab._nodes if k.startswith("tgt:"))
    # A target with no applicable actions still needs an explanatory menu item.
    assert tab._nodes[tgt_key].actions


def test_rebuild_preserves_dragged_position(qapp):
    tab, _sent = _make_tab()
    tab._nodes["dev:COM7"].setPos(123.0, 456.0)
    tab.rebuild()
    moved = tab._nodes["dev:COM7"]
    assert (round(moved.x()), round(moved.y())) == (123, 456)


def test_auto_arrange_resets_layout(qapp):
    tab, _sent = _make_tab()
    tab._nodes["dev:COM7"].setPos(999.0, 999.0)
    tab._auto_arrange()  # no skip -> full reset to the default fan-out
    moved = tab._nodes["dev:COM7"]
    assert (round(moved.x()), round(moved.y())) != (999, 999)


def test_device_node_gates_danger_and_skips_templates(qapp, monkeypatch):
    """Menu actions send real commands. Unfilled templates must stay out of the menu and dangerous
    commands require confirmation.
    """
    monkeypatch.setattr("src.config.settings.load_settings", lambda: {})
    tab, sent = _make_tab()
    dev_node = tab._nodes["dev:COM7"]
    leaves = _leaves(dev_node)
    labels = [lbl for lbl, _cb in leaves]

    assert labels, "device node should still list its non-template commands"
    assert not any("<" in lbl or ">" in lbl for lbl in labels), labels

    from PyQt5.QtWidgets import QMessageBox
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.No))
    deauth = next(cb for lbl, cb in leaves if lbl == "attack -t deauth")
    deauth()
    assert ("COM7", "attack -t deauth") not in sent

    scan = next(cb for lbl, cb in leaves if lbl == "scanall")
    scan()
    assert ("COM7", "scanall") in sent


def test_large_firmware_menu_reaches_all_commands_categorized(qapp):
    """A flat limit would hide commands on devices with large menus. Each command that needs no
    arguments must remain reachable by category.
    """
    from src.protocols import get_protocol

    tab, _sent = _make_tab()
    dev = tab._dm.get_device("COM7")
    dev.firmware = "ghostesp"
    tab.rebuild()
    node = tab._nodes["dev:COM7"]

    assert node.actions and all(not callable(t) for _lbl, t in node.actions), \
        "a long command list should group into submenus"
    assert len(node.actions) > 1, "more than one category submenu"

    cmds = get_protocol("ghostesp").get_commands()
    noarg = {getattr(c, "name", str(c)) for c in cmds
             if not any(ch in getattr(c, "name", str(c)) for ch in "<>[]")}
    reachable = {lbl for _cat, items in node.actions for lbl, _cb in items}
    assert reachable == noarg, f"commands missing from the menu: {sorted(noarg - reachable)}"
    assert len(reachable) > 40, "the fix: more than the old 40-cap is reachable (ghost_esp ~135)"


def test_build_menu_renders_all_commands_through_submenus(qapp):
    from src.protocols import get_protocol

    tab, _sent = _make_tab()
    dev = tab._dm.get_device("COM7")
    dev.firmware = "ghostesp"
    tab.rebuild()
    node = tab._nodes["dev:COM7"]

    menu = node._build_menu()
    top = menu.actions()
    assert top and all(a.menu() is not None for a in top), "large firmware menu should be all submenus"
    rendered = {leaf.text() for a in top for leaf in a.menu().actions()}
    cmds = get_protocol("ghostesp").get_commands()
    noarg = {getattr(c, "name", str(c)) for c in cmds
             if not any(ch in getattr(c, "name", str(c)) for ch in "<>[]")}
    assert rendered == noarg, f"rendered menu missing commands: {sorted(noarg - rendered)}"


def test_small_firmware_menu_stays_flat(qapp):
    tab, _sent = _make_tab()
    dev = tab._dm.get_device("COM7")
    dev.firmware = "flipper"
    tab.rebuild()
    node = tab._nodes["dev:COM7"]
    assert node.actions and all(callable(cb) for _lbl, cb in node.actions), \
        "a short command list should stay a flat menu of leaf actions"


def test_bracket_template_commands_are_not_sendable_leaves(qapp):
    """The menu cannot fill in bracketed arguments. Route templates to Devices so the board never
    receives literal placeholders.
    """
    from src.protocols import get_protocol

    names = {getattr(c, "name", str(c)) for c in get_protocol("ghostesp").get_commands()}
    assert any("[" in n for n in names), "premise: ghost_esp should have a [ ] template command"

    tab, _sent = _make_tab()
    dev = tab._dm.get_device("COM7")
    dev.firmware = "ghostesp"
    tab.rebuild()
    leaves = _leaves(tab._nodes["dev:COM7"])
    assert leaves, "the device should still expose its no-arg commands"
    assert not any("[" in lbl or "]" in lbl for lbl, _cb in leaves), \
        "a [ ] argument-template command must not be offered as a raw send"


def test_target_action_gates_danger(qapp, monkeypatch):
    """Target actions send commands too. They require the same safety confirmation as device
    commands.
    """
    monkeypatch.setattr("src.config.settings.load_settings", lambda: {})

    # The tab imports execute_action lazily, so intercept it in its own module to keep dispatches
    # off hardware.
    calls: "list[tuple[str, str]]" = []
    monkeypatch.setattr(
        "src.core.action_resolver.execute_action",
        lambda action, port, dm, **k: calls.append((getattr(action, "command_template", ""), port)),
    )

    tab, _sent = _make_tab()
    from PyQt5.QtWidgets import QMessageBox  # noqa: E402
    from src.models.action import ActionCategory, TargetAction  # noqa: E402

    attack = TargetAction(
        "Deauth AP", "attack -t deauth", "x", ActionCategory.ATTACK, pre_commands=["select -a 0"],
    )

    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.No))
    tab._run_target_action(attack, "COM7")
    assert calls == [], "a dangerous target action must be gated; answering No aborts the send"

    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.Yes))
    tab._run_target_action(attack, "COM7")
    assert calls == [("attack -t deauth", "COM7")]

    safe = TargetAction("Monitor Channel", "sniffraw", "x", ActionCategory.MONITOR)
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.No))
    tab._run_target_action(safe, "COM7")
    assert ("sniffraw", "COM7") in calls


def test_graph_zoom_ok_bounds():
    # At either zoom limit the user must still be able to reverse direction.
    from src.ui.qt.network_tab import _GRAPH_MAX_SCALE, _GRAPH_MIN_SCALE, _graph_zoom_ok
    assert _graph_zoom_ok(1.0, True) and _graph_zoom_ok(1.0, False)
    assert not _graph_zoom_ok(_GRAPH_MAX_SCALE, True)
    assert _graph_zoom_ok(_GRAPH_MAX_SCALE, False)
    assert not _graph_zoom_ok(_GRAPH_MIN_SCALE, False)
    assert _graph_zoom_ok(_GRAPH_MIN_SCALE, True)
    assert _graph_zoom_ok(0.0001, True)                                 # a below-floor fit-scale zooms in


def test_graph_wheel_zoom_is_clamped(qapp):
    # A wheel event can overshoot the bound by at most one notch.
    from PyQt5.QtCore import QPoint
    from PyQt5.QtWidgets import QGraphicsScene

    from src.ui.qt.network_tab import _GRAPH_MAX_SCALE, _GRAPH_MIN_SCALE, _GraphView

    class _Wheel:
        def __init__(self, dy):
            self._dy = dy

        def angleDelta(self):
            return QPoint(0, self._dy)

        def accept(self):
            pass

    view = _GraphView(QGraphicsScene())
    for _ in range(200):
        view.wheelEvent(_Wheel(120))
    assert view.transform().m11() <= _GRAPH_MAX_SCALE * 1.16
    for _ in range(400):
        view.wheelEvent(_Wheel(-120))
    assert view.transform().m11() >= _GRAPH_MIN_SCALE / 1.16


def test_graph_pans_empty_space_but_not_nodes(qapp, monkeypatch):
    # Dragging a node must not pan the canvas.
    from PyQt5.QtCore import QEvent, QPointF, Qt
    from PyQt5.QtGui import QMouseEvent
    from PyQt5.QtWidgets import QGraphicsScene

    from src.ui.qt.network_tab import _GraphView

    view = _GraphView(QGraphicsScene())

    def _ev(kind):
        return QMouseEvent(kind, QPointF(5, 5), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)

    monkeypatch.setattr(view, "itemAt", lambda _p: None)   # empty background
    view.mousePressEvent(_ev(QEvent.MouseButtonPress))
    assert view._panning
    view.mouseReleaseEvent(_ev(QEvent.MouseButtonRelease))
    assert not view._panning

    monkeypatch.setattr(view, "itemAt", lambda _p: object())  # over a node
    view.mousePressEvent(_ev(QEvent.MouseButtonPress))
    assert not view._panning, "a press on a node must not start a canvas pan"
