"""Graph devices and the targets they discovered, including AP-client links and routing
rules. Drag nodes to rearrange them or double-click for actions. DeviceManager and
TargetPool supply data when available. The Qt scene also works offscreen without
devices.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Callable, Optional

if TYPE_CHECKING:
    # A per-node menu entry is a leaf action (label, callback) or a category submenu; _show_menu
    # renders a callable 2nd element as a QAction, and a list of leaves as a QMenu submenu.
    _Leaf = tuple[str, Callable[[], None]]
    _MenuEntry = _Leaf | tuple[str, list[_Leaf]]

from PyQt5.QtCore import Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QBrush, QColor, QPainter, QPen
from PyQt5.QtWidgets import (
    QGraphicsItem,
    QGraphicsLineItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

# Node palette (mirrors the cyber_dark theme). kind -> (fill, border).
_KIND_COLORS = {
    "device": ("#16321a", "#3fb950"),
    "ap": ("#10243d", "#58a6ff"),
    "client": ("#3a2410", "#f0883e"),
    "ble": ("#2a1a3d", "#d2a8ff"),
    "alpr": ("#3d1a1a", "#f85149"),
    "node": ("#0d1117", "#8b949e"),
}
_NODE_W, _NODE_H = 150.0, 46.0

# Only devices without a text channel need a badge.
_DRIVER_MARKERS = {
    "stream": "stream",
    "controlmap": "web-UI",
}

# Distinguish an unsupported transport from a text shell with no available commands.
_NO_COMMAND_NOTES = {
    "stream": "(no serial commands — protobuf stream, not a text CLI)",
    "controlmap": "(no serial commands — controlled via its web UI)",
}

# Per-device quick-menu: a short command list stays a single flat menu (nothing to gain from nesting
# a handful of items); a long one (ghost_esp ~135 no-arg commands, marauder ~65) is grouped into
# per-category submenus so EVERY command stays reachable. The old flat `cmds[:40]` cap silently hid
# most of a large firmware's commands, defeating the Wave-2 completeness work.
_FLAT_MENU_MAX = 24


class _Node(QGraphicsRectItem):
    """A draggable boxy node. Double-click pops its command/action menu."""

    def __init__(self, label: str, sub: str, kind: str,
                 actions: "list[_MenuEntry]", node_w: float = _NODE_W, node_h: float = _NODE_H,
                 title_chars: int = 22, sub_chars: int = 26) -> None:
        # Wave-3 Batch C: node box + text truncation are size-driven (network_layout geometry); the
        # defaults match the old hard-coded "regular" tier so a bare construction is unchanged.
        super().__init__(0, 0, node_w, node_h)
        self.kind = kind
        self.actions = actions
        self._edges: "list[_Edge]" = []
        fill, border = _KIND_COLORS.get(kind, _KIND_COLORS["node"])
        self.setBrush(QBrush(QColor(fill)))
        self.setPen(QPen(QColor(border), 1.6))
        self.setFlag(QGraphicsItem.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.ItemSendsGeometryChanges, True)
        self.setZValue(1)
        title = QGraphicsSimpleTextItem(label[:title_chars], self)
        title.setBrush(QBrush(QColor("#e6edf3")))
        title.setPos(9, 6)
        if sub:
            st = QGraphicsSimpleTextItem(sub[:sub_chars], self)
            st.setBrush(QBrush(QColor(border)))
            f = st.font(); f.setPointSizeF(max(6.0, f.pointSizeF() - 2)); st.setFont(f)
            st.setPos(9, 24)

    def add_edge(self, edge: "_Edge") -> None:
        self._edges.append(edge)

    def itemChange(self, change, value):  # noqa: N802 (Qt signature)
        if change == QGraphicsItem.ItemPositionHasChanged:
            for e in self._edges:
                e.adjust()
        return super().itemChange(change, value)

    def mouseDoubleClickEvent(self, event):  # noqa: N802 (Qt signature)
        self._show_menu(event)
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event):  # noqa: N802 (Qt signature) — right-click also opens it
        self._show_menu(event)

    def _build_menu(self) -> QMenu:
        """Build the menu without blocking in exec so tests can inspect it offscreen.
        Use a QAction for each leaf and a submenu for (label, leaves).
        """
        menu = QMenu()
        for label, target in self.actions:
            if callable(target):
                menu.addAction(label, target)
            else:
                sub = menu.addMenu(label)
                for sub_label, sub_cb in target:
                    sub.addAction(sub_label, sub_cb)
        return menu

    def _show_menu(self, event) -> None:
        if not self.actions:
            return
        menu = self._build_menu()
        try:
            menu.exec_(event.screenPos())
        except Exception:  # noqa: BLE001 (offscreen / no screen pos)
            menu.exec_()


class _Edge(QGraphicsLineItem):
    """A line between two nodes that follows them as they're dragged."""

    def __init__(self, src: _Node, dst: _Node, color: str = "#30363d") -> None:
        super().__init__()
        self._src = src
        self._dst = dst
        self.setPen(QPen(QColor(color), 1.4))
        self.setZValue(0)
        src.add_edge(self)
        dst.add_edge(self)
        self.adjust()

    def adjust(self) -> None:
        s = self._src.sceneBoundingRect().center()
        d = self._dst.sceneBoundingRect().center()
        self.setLine(s.x(), s.y(), d.x(), d.y())


# Keep the graph visible at both zoom limits.
_GRAPH_MIN_SCALE, _GRAPH_MAX_SCALE = 0.05, 25.0


def _graph_zoom_ok(cur_scale: float, zoom_in: bool,
                   lo: float = _GRAPH_MIN_SCALE, hi: float = _GRAPH_MAX_SCALE) -> bool:
    """Block wheel zoom only at or beyond a limit when the next notch moves farther out.
    This lets users zoom back into range after fitting the graph. Like
    clamped_zoom_factor, this needs no Qt.
    """
    if zoom_in and cur_scale >= hi:
        return False
    if not zoom_in and cur_scale <= lo:
        return False
    return True


class _GraphView(QGraphicsView):
    """QGraphicsView with wheel-zoom (clamped) and click-drag panning of empty space. Node items keep their
    own drag: a press on a node moves that node; a press on the empty background pans the canvas."""

    def __init__(self, scene: QGraphicsScene) -> None:
        super().__init__(scene)
        self.setRenderHint(QPainter.Antialiasing)
        self.setBackgroundBrush(QBrush(QColor("#0d1117")))
        # NoDrag (not ScrollHandDrag): we pan manually only when the press misses every node, so dragging a
        # node still moves the node. ScrollHandDrag would swallow the press before the movable node sees it.
        self.setDragMode(QGraphicsView.NoDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self._user_zoomed = False   # once the user zooms, stop auto-framing
        self._refitting = False
        self._panning = False
        self._pan_last = None       # last mouse pos while panning empty space

    def wheelEvent(self, event):  # noqa: N802 (Qt signature)
        zoom_in = event.angleDelta().y() > 0
        if _graph_zoom_ok(self.transform().m11(), zoom_in):
            factor = 1.15 if zoom_in else 1 / 1.15
            self.scale(factor, factor)
            self._user_zoomed = True
        event.accept()   # consume the notch so it can't also scroll the view

    def mousePressEvent(self, event):  # noqa: N802 (Qt signature)
        # Left-press on empty background -> pan; on a node -> let the node handle its own drag.
        if event.button() == Qt.LeftButton and self.itemAt(event.pos()) is None:
            self._panning = True
            self._pan_last = event.pos()
            self.setCursor(Qt.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802 (Qt signature)
        if self._panning and self._pan_last is not None:
            delta = event.pos() - self._pan_last
            self._pan_last = event.pos()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802 (Qt signature)
        if self._panning and event.button() == Qt.LeftButton:
            self._panning = False
            self._pan_last = None
            self.setCursor(Qt.ArrowCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def fit_content(self) -> None:
        """Fit on resize and rebuild until the user zooms. The initial viewport can have
        zero size and clip the graph.
        """
        from PyQt5.QtCore import Qt
        if self._user_zoomed or self._refitting:
            return
        rect = self.scene().itemsBoundingRect()
        if rect.isValid() and not rect.isEmpty() and self.viewport().width() > 1:
            self._refitting = True
            try:
                self.fitInView(rect, Qt.KeepAspectRatio)
            finally:
                self._refitting = False

    def resizeEvent(self, ev) -> None:  # noqa: N802 (Qt override)
        super().resizeEvent(ev)
        self.fit_content()


class NetworkTab(QWidget):

    # Emitted (from any thread) when the shared TargetPool changes, so the graph auto-fills as a device
    # scans instead of only on a manual Rebuild. Delivered queued to the GUI thread, then debounced.
    _targets_changed = pyqtSignal()

    def __init__(self, device_manager=None, target_pool=None, action_resolver=None,
                 send_cmd: "Optional[Callable[[str, str], None]]" = None, event_bus=None) -> None:
        super().__init__()
        self._dm = device_manager
        self._pool = target_pool
        self._resolver = action_resolver
        self._send_cmd = send_cmd
        self._bus = event_bus
        self._nodes: "dict[str, _Node]" = {}
        self._device_fp: tuple = ()   # last-seen device fingerprint; drives the device-change poll
        self._net_geom = None   # Wave-3 Batch C: current NetworkLayout geometry (None = defaults)
        self._last_network_size: "Optional[str]" = None   # last size class (relayout debounce)

        root = QVBoxLayout(self)
        # Toolbar lives in its own container so Simple mode can hide the whole control row at once.
        self._controls = QWidget()
        bar = QHBoxLayout(self._controls)
        bar.setContentsMargins(0, 0, 0, 0)
        btn_rebuild = QPushButton("Rebuild")
        btn_rebuild.setToolTip("Re-read connected devices + discovered targets (keeps the layout you arranged)")
        btn_rebuild.clicked.connect(lambda: self.rebuild())
        bar.addWidget(btn_rebuild)
        btn_arrange = QPushButton("Auto-arrange")
        btn_arrange.setToolTip("Reset every node to the default fan-out layout")
        btn_arrange.clicked.connect(lambda: self._auto_arrange())
        bar.addWidget(btn_arrange)
        bar.addStretch(1)
        hint = QLabel("Drag nodes to orient the web · drag empty space to pan · double-click a node for "
                      "its commands · scroll to zoom")
        hint.setStyleSheet("color:#8b949e;")
        self._hint_label = hint   # Wave-3 Batch C: demoted on dense chrome (compact)
        bar.addWidget(hint)
        root.addWidget(self._controls)

        self._scene = QGraphicsScene(self)
        self._view = _GraphView(self._scene)
        root.addWidget(self._view, 1)

        # Simple-mode stand-in for the (advanced, send-capable) graph. Hidden in Pro.
        self._simple_notice = QLabel(
            "The network graph is an advanced, experimental send surface — double-clicking a node "
            "fires a command at a device. Switch to Pro mode (View ▸ Interface Mode, or Ctrl+M) to "
            "use it."
        )
        self._simple_notice.setWordWrap(True)
        self._simple_notice.setStyleSheet("color:#8b949e;")
        self._simple_notice.hide()
        root.addWidget(self._simple_notice, 1)

        self.rebuild()

        # The bus runs on the ingest thread. Queue one layout update per burst on the GUI thread
        # and retain dragged positions. Without a bus the graph refreshes manually.
        self._dirty = False   # a bus target-change arrived while hidden -> rebuild on the next show
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(400)
        self._refresh_timer.timeout.connect(self._debounced_rebuild)
        self._targets_changed.connect(self._refresh_timer.start)  # queued → GUI thread restarts the timer
        if self._bus is not None:
            for topic in ("target.added", "target.updated", "target.removed", "target.cleared"):
                try:
                    self._bus.subscribe(topic, self._on_bus_target_event)
                except Exception:  # noqa: BLE001 — never let bus wiring break tab construction
                    pass

        # The bus reports target changes only. Poll for device changes such as a different
        # firmware after reconnecting.
        self._device_timer = QTimer(self)
        self._device_timer.setInterval(2500)
        self._device_timer.timeout.connect(self._poll_devices)

    def _on_bus_target_event(self, _topic: str, _payload) -> None:
        """Request a debounced GUI-thread rebuild from any EventBus thread."""
        self._targets_changed.emit()

    def _debounced_rebuild(self) -> None:
        """Rebuild only while visible; if hidden, mark dirty and defer to the next showEvent, so a scan
        burst doesn't repeatedly rebuild an off-screen QGraphicsScene."""
        if self.isVisible():
            self.rebuild()
        else:
            self._dirty = True

    def _device_fingerprint(self) -> tuple:
        """Track (port, connected, firmware) per device so reconnects and firmware
        changes after flashing trigger a rebuild.
        """
        return tuple(
            (getattr(d, "port", ""), bool(getattr(d, "connected", False)),
             getattr(d, "firmware", "") or "")
            for d in self._devices()
        )

    def _poll_devices(self) -> None:
        """Visibility-gated device-change check (see the _device_timer wiring). Rebuilds only when
        the fingerprint changed, so a reflashed board resurfaces in the graph without waiting on a
        target.* event that a stalled ingest may never send."""
        if self.isVisible() and self._device_fingerprint() != self._device_fp:
            self.rebuild()   # rebuild() refreshes _device_fp, so it won't re-fire until it changes

    def showEvent(self, ev) -> None:  # noqa: N802 (Qt override)
        super().showEvent(ev)
        self._device_timer.start()   # resume the device-change poll while the tab is visible
        if self._dirty or self._device_fingerprint() != self._device_fp:
            self._dirty = False
            self.rebuild()   # catch up on target/device changes (e.g. a reflash) while hidden
        else:
            self._view.fit_content()   # re-frame in case the view was resized while hidden

    def hideEvent(self, ev) -> None:  # noqa: N802 (Qt override)
        super().hideEvent(ev)
        self._device_timer.stop()    # don't poll an off-screen graph

    def set_ui_mode(self, mode: str) -> None:
        """Simple hides the whole experimental graph — a real send surface (double-click a node to
        fire a command at a device) that Simple deliberately keeps out of reach — and shows a short
        notice pointing at Pro. Pro restores the graph and its Rebuild / Auto-arrange controls."""
        pro = str(mode).lower() != "simple"
        self._controls.setVisible(pro)
        self._view.setVisible(pro)
        self._simple_notice.setVisible(not pro)

    def _devices(self):
        dm = self._dm
        if dm is None:
            return []
        try:
            return list(dm.list_devices())
        except Exception:  # noqa: BLE001
            return []

    def _targets(self):
        pool = self._pool
        if pool is None or not hasattr(pool, "all"):
            return []
        try:
            return list(pool.all())
        except Exception:  # noqa: BLE001
            return []

    def rebuild(self) -> None:
        """Rebuild the graph from current devices + targets, preserving any layout the user dragged.

        Nodes that already existed keep their position, so re-running after a fresh scan adds the new
        APs without scrambling the web you arranged (key for wardriving, where you Rebuild as targets
        stream in). Only brand-new nodes get auto-placed; the Auto-arrange button forces a full re-layout.
        """
        prev = {k: (n.x(), n.y()) for k, n in self._nodes.items()}
        self._scene.clear()
        self._nodes = {}

        for dev in self._devices():
            port = getattr(dev, "port", "?")
            label = getattr(dev, "display_name", None) or getattr(dev, "name", None) or port
            fw = getattr(dev, "firmware", "") or ""
            # Mark a node that has no text command channel (Meshtastic protobuf stream / BlueJammer web-UI)
            # right in the subtitle, so the graph doesn't imply you can drive every connected box over serial.
            sub = str(port)
            if fw:
                sub = f"{sub} · {fw}"
            marker = _DRIVER_MARKERS.get(getattr(dev, "driver_type", "text-cli"))
            if marker:
                sub = f"{sub} · {marker}"
            node = self._new_node(str(label), sub, "device", self._device_actions(dev))
            self._scene.addItem(node)
            self._nodes["dev:" + str(port)] = node

        for t in self._targets():
            kind = self._target_kind(t)
            label = getattr(t, "ssid", "") or getattr(t, "mac", "") or "target"
            sub = getattr(t, "mac", "")
            node = self._new_node(str(label), str(sub), kind, self._target_actions(t))
            self._scene.addItem(node)
            key = "tgt:" + str(getattr(t, "mac", id(t)))
            self._nodes[key] = node
            src = self._nodes.get("dev:" + str(getattr(t, "device_source", "")))
            if src is not None:
                self._scene.addItem(_Edge(src, node))

        if not self._nodes:
            placeholder = self._new_node("No devices / targets yet",
                                         "connect a device, scan, then Rebuild", "node", [])
            self._scene.addItem(placeholder)
            self._nodes["_placeholder"] = placeholder
        # Restore the positions of nodes that survived the rebuild; only new ones get auto-placed.
        restored: "set[str]" = set()
        for k, (x, y) in prev.items():
            n = self._nodes.get(k)
            if n is not None:
                n.setPos(x, y)
                restored.add(k)
        self._auto_arrange(skip=restored)
        self._view.fit_content()   # frame the (re)built graph until the user zooms
        # A target refresh can also pick up device changes. Avoid a second rebuild.
        self._device_fp = self._device_fingerprint()

    # ── responsive layout (Wave-3 Batch C) ───────────────────────────
    def _new_node(self, label: str, sub: str, kind: str, actions: "list[_MenuEntry]") -> "_Node":
        """Build a node at the current size-driven geometry (falls back to _Node's regular defaults
        before the first layout pass)."""
        g = self._net_geom
        if g is None:
            return _Node(label, sub, kind, actions)
        return _Node(label, sub, kind, actions, g.node_w, g.node_h, g.title_chars, g.sub_chars)

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().resizeEvent(event)
        self._relayout_network()

    def _relayout_network(self, force: bool = False) -> None:
        """Rescale the node geometry when the size class changes (debounced)."""
        from src.ui.qt.layout_profile import layout_profile, network_layout
        dpi = self.logicalDpiX() or 96
        from src.ui.qt.touch_mode import touch_active
        profile = layout_profile(max(1, self.width()), max(1, self.height()),
                                 touch=touch_active(), dpi=dpi)
        if not force and profile.size == self._last_network_size:   # debounce on the size class
            return
        self._last_network_size = profile.size
        self._apply_network_layout(network_layout(profile))

    def _apply_network_layout(self, nl) -> None:
        """Apply the Network resolver: nodes redraw at the size's geometry (box + truncation,
        node_h floored to the hit target); dense chrome demotes the hint; rebuild repaints the
        graph at the new geometry (dragged positions are preserved)."""
        self._net_geom = nl
        self._hint_label.setVisible(not nl.collapse_chrome)
        self.rebuild()

    @staticmethod
    def _target_kind(t) -> str:
        tt = getattr(getattr(t, "target_type", None), "value", "") or str(getattr(t, "target_type", ""))
        tt = tt.lower()
        if "alpr" in tt:
            return "alpr"
        if "client" in tt:
            return "client"
        if "ble" in tt:
            return "ble"
        return "ap"

    def _device_actions(self, dev) -> "list[_MenuEntry]":
        port = getattr(dev, "port", "")
        fw = getattr(dev, "firmware", "") or ""
        out: "list[_MenuEntry]" = []
        try:
            from src.protocols import get_protocol
            proto = get_protocol(fw) if fw else None
            cmds = proto.get_commands() if proto else []
        except Exception:  # noqa: BLE001
            cmds = []
        # This menu has no argument editor. Leave templates to the command palette.
        def _no_arg(ci) -> bool:
            name = getattr(ci, "name", str(ci))
            return not any(ch in name for ch in "<>[]")

        sendable = [ci for ci in cmds if _no_arg(ci)]
        if not sendable:
            note = _NO_COMMAND_NOTES.get(getattr(dev, "driver_type", "text-cli"),
                                         "(no commands for this firmware)")
            return [(note, lambda: None)]

        def _leaf(ci) -> "tuple[str, Callable[[], None]]":
            name = getattr(ci, "name", str(ci))
            return (name, lambda c=name, p=port, info=ci: self._run_device_cmd(p, c, info))

        # Group long lists by category so every item stays reachable.
        if len(sendable) <= _FLAT_MENU_MAX:
            return [_leaf(ci) for ci in sendable]

        groups: "dict[str, list[tuple[str, Callable[[], None]]]]" = {}
        for ci in sendable:
            cat = (getattr(ci, "category", "") or "").strip() or "Other"
            groups.setdefault(cat, []).append(_leaf(ci))
        # A submenu entry is (label, [leaf, ...]); _show_menu renders the list as a QMenu.addMenu.
        for cat, items in groups.items():
            out.append((f"{cat}  ({len(items)})", items))
        return out

    def _target_actions(self, t) -> "list[_MenuEntry]":
        out: "list[_MenuEntry]" = []
        resolver = self._resolver
        if resolver is not None:
            try:
                by_port = resolver.resolve(t)
            except Exception:  # noqa: BLE001
                by_port = {}
            for port, actions in (by_port or {}).items():
                for a in actions:
                    label = f"{getattr(a, 'name', 'action')}  →  {port}"
                    out.append((label, lambda act=a, p=port: self._run_target_action(act, p)))
        if not out:
            out.append(("(no actions — connect the discovering device)", lambda: None))
        return out

    def _run_device_cmd(self, port: str, cmd: str, ci=None) -> None:
        if self._send_cmd is None or not port:
            return
        # This is a real send surface, so dangerous commands (deauth / jam / spam) must clear the same
        # safety gate as the Devices tab (_on_send) and Device View — otherwise the experimental Network
        # tab is a silent bypass that fires attack commands with no confirmation.
        from src.config.settings import load_settings
        from src.core import posture, safety
        danger = safety.classify(cmd, ci)
        # Master posture gate (over safety.py, never weakening it): a Recon posture blocks every
        # offensive verb before the confirm gate — this real send surface must honor it too.
        if posture.offensive_blocked(danger):
            self._posture_refuse()
            return
        if safety.should_confirm(danger, load_settings()):
            from PyQt5.QtWidgets import QMessageBox
            reply = QMessageBox.warning(
                self, "Confirm dangerous command",
                safety.lab_only_warning_text(cmd, danger),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return
        try:
            self._send_cmd(port, cmd)
        except Exception as exc:  # noqa: BLE001 — surface the failure instead of swallowing it
            self._publish_action(cmd, port, "failed", str(exc))
            return
        self._publish_action(cmd, port, "sent", cmd)

    def _publish_action(self, action_name: str, port: str, status: str, detail: str) -> None:
        """Publish both success and failure to action.executed and the status bar, as
        TargetsTab does. Action History reads action, port, status and detail.
        """
        if self._bus is not None:
            try:
                self._bus.publish("action.executed", {
                    "action": action_name, "port": port, "status": status, "detail": detail,
                })
            except Exception:  # noqa: BLE001 — telemetry must never break the send path
                pass
        window = self.window()
        if window is not None and hasattr(window, "toast"):
            window.toast(f"{action_name} {status} on {port}: {detail}", timeout=5000)

    def _posture_refuse(self) -> None:
        """Surface the master posture-gate refusal in the shell toast (no-op if hosted alone)."""
        from src.core import posture
        window = self.window()
        if window is not None and hasattr(window, "toast"):
            window.toast(posture.block_reason(), level="warning", timeout=6000)

    def _run_target_action(self, action, port: str) -> None:
        if self._dm is None:
            return
        # A target action (Deauth AP / Beacon Clone / Karma evil-twin) is a real attack send, so it must
        # clear the SAME safety gate as _run_device_cmd — otherwise the experimental Network tab is a silent
        # bypass that fires attack commands with no confirmation. Classify over the action's rendered
        # command AND its pre-commands (worst wins), and floor an ATTACK-category action at lab-only so a
        # keyword-free attack template is still gated.
        from src.config.settings import load_settings
        from src.core import posture, safety
        from src.models.action import ActionCategory
        cmds = [getattr(action, "command_template", "") or ""]
        cmds += list(getattr(action, "pre_commands", None) or [])
        danger = safety.worst_of(*(safety.classify(c) for c in cmds))
        if getattr(action, "category", None) == ActionCategory.ATTACK:
            danger = safety.worst_of(danger, safety.LAB_ONLY)
        # Master posture gate (over safety.py) — a Recon posture refuses an offensive action.
        if posture.offensive_blocked(danger):
            self._posture_refuse()
            return
        if safety.should_confirm(danger, load_settings()):
            from PyQt5.QtWidgets import QMessageBox
            reply = QMessageBox.warning(
                self, "Confirm dangerous command",
                safety.lab_only_warning_text(getattr(action, "command_template", ""), danger),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return
        action_name = getattr(action, "name", "action")
        detail = getattr(action, "command_template", "") or ""
        try:
            from src.core.action_resolver import execute_action
            # Action History expects different field names from execute_action. Publish both
            # outcomes here to avoid incompatible or duplicate events.
            ok = execute_action(action, port, self._dm)
        except Exception as exc:  # noqa: BLE001 — surface the failure instead of swallowing it
            self._publish_action(action_name, port, "failed", str(exc))
            return
        self._publish_action(action_name, port, "success" if ok else "failed", detail)

    def _auto_arrange(self, skip: "Optional[set]" = None) -> None:
        """Place device nodes in a column on the left and fan their targets out to the right; other nodes
        spread on a ring. The user then drags to taste. ``skip`` keeps already-positioned nodes put (used
        by Rebuild to preserve a dragged layout); the Auto-arrange button passes no skip to reset all."""
        skip = skip or set()
        devices = [k for k in self._nodes if k.startswith("dev:") and k not in skip]
        targets = [k for k in self._nodes if k.startswith("tgt:") and k not in skip]
        for i, k in enumerate(devices):
            self._nodes[k].setPos(40.0, 40.0 + i * 90.0)
        cols = max(1, int(math.sqrt(max(1, len(targets)))) + 1)
        if self._net_geom is not None:
            cols = max(1, min(cols, self._net_geom.columns))
        stacked = bool(self._net_geom and self._net_geom.stack)
        base_x = 40.0 if stacked else 300.0
        base_y = 40.0 + len(devices) * 90.0 + 40.0 if stacked else 30.0
        for i, k in enumerate(targets):
            r, c = divmod(i, cols)
            self._nodes[k].setPos(base_x + c * 190.0, base_y + r * 80.0)
        for k, n in self._nodes.items():
            if not k.startswith(("dev:", "tgt:")) and k not in skip:
                n.setPos(300.0, 30.0)
        # refresh edges + fit the scene rect around everything
        for n in self._nodes.values():
            for e in n._edges:  # noqa: SLF001
                e.adjust()
        self._scene.setSceneRect(self._scene.itemsBoundingRect().adjusted(-60, -60, 60, 60))
