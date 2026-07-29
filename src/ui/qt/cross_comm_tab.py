"""Shared TargetPool, EventBus feed and AutoRouter rules. Subscribe to * for the feed
and target.added and target.updated for the table. Add Rule registers a RoutingRule
through AutoRouter.add_rule.

Callbacks run synchronously on the publisher's thread, often a serial or hot-plug
worker. Forward them through a Qt signal before touching widgets.
"""

from __future__ import annotations

import logging
from typing import Any

from PyQt5.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from src.core.cross_comm import AutoRouter, EventBus, RoutingRule, TargetPool
from src.core.device_manager import DeviceManager
from src.models.target import TargetType

log = logging.getLogger(__name__)

_MAX_EVENT_LINES = 500

_MAX_ACTION_HISTORY = 100


def _make_card(title: str | None = None) -> tuple[QFrame, QVBoxLayout]:
    """Create a card-styled QFrame with optional title label."""
    card = QFrame()
    card.setObjectName("card")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(16, 16, 16, 16)
    layout.setSpacing(8)
    if title:
        lbl = QLabel(title)
        lbl.setObjectName("card_title")
        layout.addWidget(lbl)
    return card, layout


class _BusBridge(QObject):
    """Marshals EventBus callbacks (any thread) onto the Qt GUI thread."""

    event = pyqtSignal(str, dict)  # (topic, payload)


class AddRuleDialog(QDialog):
    """Dialog that builds a :class:`RoutingRule` from user input."""

    def __init__(self, device_ports: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Add Auto-Routing Rule")
        self.setMinimumWidth(420)

        form = QFormLayout(self)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("e.g. Deauth strong APs")
        form.addRow("Rule name:", self.name_edit)

        # The wildcard maps to None.
        self.type_combo = QComboBox()
        self.type_combo.addItem("* (any type)", None)
        for tt in TargetType:
            self.type_combo.addItem(tt.value.upper(), tt)
        form.addRow("Match target type:", self.type_combo)

        self.ssid_edit = QLineEdit()
        self.ssid_edit.setPlaceholderText("substring match (blank = any)")
        form.addRow("SSID contains:", self.ssid_edit)

        self.min_rssi_spin = QSpinBox()
        self.min_rssi_spin.setRange(-100, 0)
        self.min_rssi_spin.setValue(-100)
        self.min_rssi_spin.setSuffix(" dBm")
        form.addRow("Minimum RSSI:", self.min_rssi_spin)

        self.port_combo = QComboBox()
        if device_ports:
            for port in device_ports:
                self.port_combo.addItem(port, port)
        else:
            self.port_combo.setEditable(True)
            self.port_combo.setEditText("")
        self.port_combo.setEditable(True)
        form.addRow("Send to device port:", self.port_combo)

        self.command_edit = QLineEdit()
        self.command_edit.setPlaceholderText("e.g. deauth {mac} on ch {channel}")
        self.command_edit.setToolTip("Placeholders: {mac}, {ssid}, {channel}")
        form.addRow("Command template:", self.command_edit)

        self.cooldown_spin = QSpinBox()
        self.cooldown_spin.setRange(0, 3600)
        self.cooldown_spin.setValue(30)
        self.cooldown_spin.setSuffix(" s")
        form.addRow("Per-target cooldown:", self.cooldown_spin)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def get_rule(self) -> RoutingRule:
        """Build a :class:`RoutingRule` from the dialog's current state."""
        name = self.name_edit.text().strip() or "rule"
        port = (self.port_combo.currentData() or self.port_combo.currentText()).strip()
        return RoutingRule(
            name=name,
            target_type=self.type_combo.currentData(),
            ssid_pattern=self.ssid_edit.text().strip(),
            min_rssi=self.min_rssi_spin.value(),
            device_port=port,
            command_template=self.command_edit.text().strip(),
            enabled=True,
            cooldown=float(self.cooldown_spin.value()),
        )


class CrossCommTab(QWidget):
    """Cross-device coordination tab.

    Constructor:
        ``CrossCommTab(event_bus, target_pool, auto_router, device_manager)``
    """

    def __init__(
        self,
        event_bus: EventBus,
        target_pool: TargetPool,
        auto_router: AutoRouter,
        device_manager: DeviceManager,
    ) -> None:
        super().__init__()
        self._bus = event_bus
        self._pool = target_pool
        self._router = auto_router
        self._dm = device_manager
        self._last_cc_size: "str | None" = None   # Wave-3: last size class (relayout debounce)

        # Bridge bus callbacks (worker threads) onto the GUI thread.
        self._bridge = _BusBridge()
        self._bridge.event.connect(self._on_bus_event, Qt.QueuedConnection)

        # Rebuilding for every sighting takes quadratic time during a scan. Batch table updates
        # while keeping the log and history immediate. The timer catches deferred updates.
        self._pool_refresh_timer = QTimer(self)
        self._pool_refresh_timer.setSingleShot(True)
        self._pool_refresh_timer.setInterval(400)
        self._pool_refresh_timer.timeout.connect(self._debounced_refresh_pool)

        self._build_ui()
        self._subscribe_bus()
        self._refresh_pool()
        self._refresh_rules()

        # Periodic safety-net refresh in case any update is missed.
        self._timer = QTimer(self)
        self._timer.setInterval(5000)
        self._timer.timeout.connect(self._refresh_pool)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)

        scroll_container = QWidget()
        root = QVBoxLayout(scroll_container)

        splitter = QSplitter(Qt.Vertical)

        pool_card, pool_layout = _make_card("Shared Target Pool")

        self._pool_table = QTableWidget(0, 6)
        self._pool_table.setHorizontalHeaderLabels(
            ["Type", "SSID", "MAC", "RSSI", "Ch", "Source"]
        )
        self._pool_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self._pool_table.setAlternatingRowColors(True)
        self._pool_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self._pool_table.setSelectionBehavior(QTableWidget.SelectRows)
        self._pool_table.verticalHeader().setVisible(False)
        self._pool_table.setMinimumHeight(80)
        pool_layout.addWidget(self._pool_table)

        self._pool_empty_hint = QLabel(
            "No targets in the shared pool yet — run a scan from any connected device and "
            "results collect here for every tab to use."
        )
        self._pool_empty_hint.setObjectName("muted")
        self._pool_empty_hint.setWordWrap(True)
        pool_layout.addWidget(self._pool_empty_hint)

        pool_btn_row = QHBoxLayout()
        self._pool_count_label = QLabel("0 targets")
        self._pool_count_label.setObjectName("muted")
        self._pool_count_label.setWordWrap(True)
        pool_btn_row.addWidget(self._pool_count_label)
        pool_btn_row.addStretch()
        self._refresh_pool_btn = QPushButton("Refresh")
        self._refresh_pool_btn.clicked.connect(self._refresh_pool)
        self._clear_pool_btn = QPushButton("Clear Pool")
        self._clear_pool_btn.clicked.connect(self._on_clear_pool)
        pool_btn_row.addWidget(self._refresh_pool_btn)
        pool_btn_row.addWidget(self._clear_pool_btn)
        pool_layout.addLayout(pool_btn_row)

        splitter.addWidget(pool_card)

        # Stack the stream and rules on narrow screens.
        bottom = QWidget()
        bottom_layout = QHBoxLayout(bottom)
        self._bottom_row = bottom_layout
        bottom_layout.setContentsMargins(0, 0, 0, 0)

        self._stream_card, stream_layout = _make_card("Live Event Stream")
        stream_card = self._stream_card
        self._event_log = QTextEdit()
        self._event_log.setReadOnly(True)
        self._event_log.setObjectName("terminal")
        self._event_log.setPlaceholderText("Bus events appear here in real time...")
        self._event_log.setMinimumHeight(80)
        # Let the document trim old lines without walking the cursor on every event.
        self._event_log.document().setMaximumBlockCount(_MAX_EVENT_LINES)
        stream_layout.addWidget(self._event_log)
        clear_log_btn = QPushButton("Clear Log")
        clear_log_btn.clicked.connect(self._event_log.clear)
        stream_layout.addWidget(clear_log_btn)
        bottom_layout.addWidget(stream_card, 2)

        self._rules_card, rules_layout = _make_card("Auto-Routing Rules")
        rules_card = self._rules_card
        rules_desc = QLabel("When a matching target is discovered:")
        rules_desc.setWordWrap(True)
        rules_layout.addWidget(rules_desc)
        self._rule_list = QListWidget()
        self._rule_list.setMinimumHeight(60)
        self._rule_list.currentRowChanged.connect(
            lambda row: self._remove_rule_btn.setEnabled(row >= 0)
        )
        rules_layout.addWidget(self._rule_list)

        rule_btn_row = QHBoxLayout()
        self._add_rule_btn = QPushButton("Add Rule...")
        self._add_rule_btn.clicked.connect(self._on_add_rule)
        self._remove_rule_btn = QPushButton("Remove Rule")
        self._remove_rule_btn.setEnabled(False)
        self._remove_rule_btn.clicked.connect(self._on_remove_rule)
        rule_btn_row.addWidget(self._add_rule_btn)
        rule_btn_row.addWidget(self._remove_rule_btn)
        rules_layout.addLayout(rule_btn_row)
        bottom_layout.addWidget(rules_card, 1)

        splitter.addWidget(bottom)

        self._action_card, action_layout = _make_card("Action History")
        action_card = self._action_card

        self._action_table = QTableWidget(0, 5)
        self._action_table.setHorizontalHeaderLabels(
            ["Time", "Action", "Target", "Device", "Status"]
        )
        self._action_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self._action_table.setAlternatingRowColors(True)
        self._action_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self._action_table.setSelectionBehavior(QTableWidget.SelectRows)
        self._action_table.verticalHeader().setVisible(False)
        self._action_table.setMinimumHeight(80)
        self._action_table.setMaximumHeight(220)
        action_layout.addWidget(self._action_table)

        self._action_empty_hint = QLabel(
            "No actions yet — commands fired at targets (manually or by auto-routing rules) are "
            "logged here."
        )
        self._action_empty_hint.setObjectName("muted")
        self._action_empty_hint.setWordWrap(True)
        action_layout.addWidget(self._action_empty_hint)

        action_btn_row = QHBoxLayout()
        self._action_count_label = QLabel("0 actions")
        self._action_count_label.setObjectName("muted")
        self._action_count_label.setWordWrap(True)
        action_btn_row.addWidget(self._action_count_label)
        action_btn_row.addStretch()
        clear_actions_btn = QPushButton("Clear History")
        clear_actions_btn.clicked.connect(self._on_clear_action_history)
        action_btn_row.addWidget(clear_actions_btn)
        action_layout.addLayout(action_btn_row)

        splitter.addWidget(action_card)

        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setStretchFactor(2, 1)
        splitter.setSizes([360, 240, 120])  # LAUNCH split 3:2:1 (setStretchFactor only governs resize)
        root.addWidget(splitter, stretch=1)

        scroll.setWidget(scroll_container)
        outer.addWidget(scroll)
        self._relayout_cross_comm(force=True)

    # ── responsive layout (Wave-3) ───────────────────────────────────
    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().resizeEvent(event)
        self._relayout_cross_comm()

    def _relayout_cross_comm(self, force: bool = False) -> None:
        """Flip the Event-Stream / Auto-Rules row to a vertical stack on a compact canvas (side-by-
        side cramps a narrow deck), horizontal otherwise. Debounced on the size class."""
        from src.ui.qt.layout_profile import layout_profile
        from src.ui.qt.touch_mode import touch_active
        dpi = self.logicalDpiX() or 96
        p = layout_profile(max(1, self.width()), max(1, self.height()),
                           touch=touch_active(), dpi=dpi)
        if not force and p.size == self._last_cc_size:
            return
        self._last_cc_size = p.size
        from PyQt5.QtWidgets import QBoxLayout
        self._bottom_row.setDirection(
            QBoxLayout.TopToBottom if p.is_compact else QBoxLayout.LeftToRight)

    def set_ui_mode(self, mode: str) -> None:
        """Simple mode keeps the read-only pool with Refresh and Clear. It hides the
        event stream, history and rules editor. Existing routing rules still run.
        """
        pro = str(mode).lower() != "simple"
        for card in (getattr(self, "_stream_card", None), getattr(self, "_rules_card", None),
                     getattr(self, "_action_card", None)):
            if card is not None:
                card.setVisible(pro)

    def _subscribe_bus(self) -> None:
        """Subscribe to the wildcard topic; all events flow through the bridge."""
        self._bus.subscribe("*", self._bus_callback)

    def _bus_callback(self, topic: str, payload: dict[str, Any]) -> None:
        """Forward events from the publisher's thread to the GUI thread."""
        # Emitting a queued signal is thread-safe; the slot runs on the GUI thread.
        self._bridge.event.emit(topic, dict(payload))

    def _on_bus_event(self, topic: str, payload: dict[str, Any]) -> None:
        """Handle a bus event on the Qt GUI thread."""
        self._append_event(topic, payload)
        if topic in ("target.added", "target.updated", "target.removed", "target.cleared"):
            # A scan can deliver a burst of events. Coalesce table rebuilds while logging each
            # event immediately.
            self._pool_refresh_timer.start()
        if topic == "action.executed":
            self._append_action_history(payload)

    def _debounced_refresh_pool(self) -> None:
        """Skip hidden tables during scan bursts. showEvent refreshes the pool."""
        if self.isVisible():
            self._refresh_pool()

    def _append_event(self, topic: str, payload: dict[str, Any]) -> None:
        summary = self._summarize_payload(topic, payload)
        self._event_log.append(f"<span style='color:#8b949e'>[{topic}]</span> {summary}")
        bar = self._event_log.verticalScrollBar()
        bar.setValue(bar.maximum())

    @staticmethod
    def _summarize_payload(topic: str, payload: dict[str, Any]) -> str:
        if "mac" in payload or "ssid" in payload:
            tt = payload.get("target_type", "?")
            ssid = payload.get("ssid", "")
            mac = payload.get("mac", "")
            rssi = payload.get("rssi", "")
            label = ssid or mac or "?"
            return f"{tt} {label} ({mac}) rssi={rssi}"
        if "count" in payload:
            return f"count={payload['count']}"
        return ", ".join(f"{k}={v}" for k, v in payload.items()) or "(no payload)"

    def _refresh_pool(self) -> None:
        """Rebuild the pool table from :meth:`TargetPool.all`."""
        targets = self._pool.all()
        self._pool_table.setRowCount(len(targets))
        for row, t in enumerate(targets):
            self._pool_table.setItem(row, 0, QTableWidgetItem(t.target_type.value))
            self._pool_table.setItem(row, 1, QTableWidgetItem(t.ssid or ""))
            self._pool_table.setItem(row, 2, QTableWidgetItem(t.mac or ""))
            self._pool_table.setItem(row, 3, QTableWidgetItem(str(t.rssi)))
            self._pool_table.setItem(row, 4, QTableWidgetItem(str(t.channel)))
            self._pool_table.setItem(row, 5, QTableWidgetItem(t.device_source or ""))
        self._pool_count_label.setText(f"{len(targets)} targets")
        self._pool_empty_hint.setVisible(len(targets) == 0)

    def _on_clear_pool(self) -> None:
        reply = QMessageBox.question(
            self,
            "Clear Target Pool",
            "Remove all targets from the shared pool?",
            QMessageBox.Yes | QMessageBox.No,
        )
        if reply == QMessageBox.Yes:
            self._pool.clear()
            self._refresh_pool()

    def _refresh_rules(self) -> None:
        """Rebuild the rules list from :meth:`AutoRouter.list_rules`."""
        self._rule_list.clear()
        for rule in self._router.list_rules():
            self._rule_list.addItem(self._format_rule(rule))
        if self._rule_list.count() == 0:
            hint = QListWidgetItem(
                "No rules yet — click Add Rule to auto-run a command on matching targets."
            )
            hint.setFlags(Qt.NoItemFlags)
            hint.setForeground(QColor("#8b949e"))
            self._rule_list.addItem(hint)

    @staticmethod
    def _format_rule(rule: RoutingRule) -> QListWidgetItem:
        tt = rule.target_type.value if rule.target_type else "any"
        ssid = f" ssid~'{rule.ssid_pattern}'" if rule.ssid_pattern else ""
        text = (
            f"{rule.name}: [{tt}{ssid} rssi>={rule.min_rssi}] "
            f"-> {rule.device_port}: {rule.command_template}"
        )
        item = QListWidgetItem(text)
        item.setData(Qt.UserRole, rule.name)
        if not rule.enabled:
            item.setForeground(QColor("#484f58"))
        return item

    def _device_ports(self) -> list[str]:
        try:
            return [d.port for d in self._dm.list_devices()]
        except Exception:  # noqa: BLE001 — DM should never block the dialog
            log.exception("Failed to enumerate device ports")
            return []

    def _on_add_rule(self) -> None:
        dialog = AddRuleDialog(self._device_ports(), self)
        if dialog.exec_() != QDialog.Accepted:
            return
        rule = dialog.get_rule()
        if not rule.command_template:
            QMessageBox.warning(self, "Invalid Rule", "A command template is required.")
            return
        if not rule.device_port:
            QMessageBox.warning(self, "Invalid Rule", "A destination device port is required.")
            return
        self._router.add_rule(rule)
        self._refresh_rules()

    def _on_remove_rule(self) -> None:
        item = self._rule_list.currentItem()
        if item is None:
            return
        name = item.data(Qt.UserRole)
        if name and self._router.remove_rule(name):
            self._refresh_rules()

    _STATUS_COLORS: dict[str, str] = {
        "success": "#3fb950",
        "sent": "#ffd700",
        "failed": "#f85149",
    }

    def _append_action_history(self, payload: dict[str, Any]) -> None:
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).strftime("%H:%M:%S")
        action_name = payload.get("action", "?")
        target_ssid = payload.get("target_ssid", "")
        target_mac = payload.get("target_mac", "")
        port = payload.get("port", "?")
        status = payload.get("status", "?")
        detail = payload.get("detail", "")

        target_label = target_ssid or target_mac or "?"
        device_label = port

        self._action_table.insertRow(0)

        time_item = QTableWidgetItem(now)
        self._action_table.setItem(0, 0, time_item)

        action_item = QTableWidgetItem(action_name)
        self._action_table.setItem(0, 1, action_item)

        target_item = QTableWidgetItem(target_label)
        target_item.setToolTip(f"MAC: {target_mac}\nSSID: {target_ssid}")
        self._action_table.setItem(0, 2, target_item)

        device_item = QTableWidgetItem(device_label)
        device_item.setToolTip(detail)
        self._action_table.setItem(0, 3, device_item)

        status_item = QTableWidgetItem(status.upper())
        color = self._STATUS_COLORS.get(status.lower(), "#8b949e")
        status_item.setForeground(QColor(color))
        self._action_table.setItem(0, 4, status_item)

        while self._action_table.rowCount() > _MAX_ACTION_HISTORY:
            self._action_table.removeRow(self._action_table.rowCount() - 1)

        count = self._action_table.rowCount()
        self._action_count_label.setText(
            f"{count} action{'s' if count != 1 else ''}"
        )
        self._action_empty_hint.setVisible(count == 0)

    def _on_clear_action_history(self) -> None:
        self._action_table.setRowCount(0)
        self._action_count_label.setText("0 actions")
        self._action_empty_hint.setVisible(True)

    def showEvent(self, event) -> None:  # noqa: N802 — Qt naming
        super().showEvent(event)
        self._refresh_pool()
        self._refresh_rules()
        self._timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802 — Qt naming
        super().hideEvent(event)
        self._timer.stop()
