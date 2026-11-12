"""Operate console — a focused operator surface for a single connected device.

This is the button-driven counterpart to the Devices tab's free-text terminal: a status-poll
header, a prominent SAFE/ARMED lamp, the LxveOS two-factor arm-token toggle, and a catalog-driven
command grid whose offensive-TX buttons stay disabled until the device is ARMED.

When the active device is a relayed target behind a LxveNode, a read-only Link strip surfaces the
link tier + quality, the poll cadence lengthens on a constrained LoRa/compact link (so the auto-
``status`` probe can't saturate the mesh), and high-bandwidth STREAM verbs are disabled on that link.
The tier decisions are pure functions in ``src.ui.qt.link_strip``; this tab only renders them.

It is a POLL-DRIVEN, READ-ONLY VIEW of shared ``Device`` state: the TargetIngestor mutates the
Device on the serial reader thread; this tab only reads it (on the Qt thread, via the timer or a
forwarded line slot) and repaints. It never opens its own serial subscription — that would
double-parse and, at a Dead-Man's-Switch prompt, risk a wrong-attempt wipe (see ``dms_seen``).

Writes go through the same guarded path the Devices tab uses (``SerialConnection.write`` rejects
embedded control chars; the safety layer LABELS/warns on dangerous verbs but never blocks). The arm
gate itself transmits nothing — it just toggles whether the firmware will honour a later TX op.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Optional

from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtWidgets import (
    QComboBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from src.config.settings import load_settings
from src.core import safety
from src.protocols import PROTOCOL_DISPLAY_NAMES, get_protocol
from src.ui.qt.arm_lamp import arm_lamp_render
from src.ui.qt.link_strip import (
    LINK_STALE_S,
    POLL_BASE_MS,
    link_strip_render,
    poll_interval_ms,
    stream_blocked,
)
from src.ui.qt.op_panel import OpPanel

log = logging.getLogger(__name__)


class OperateTab(QWidget):
    """Single-device operator console: status header + ARM/SAFE lamp + two-factor arm toggle + a
    per-firmware, TX-gated command grid. Reads shared Device state on a 2s poll; writes via the same
    guarded ``SerialConnection.write`` path as the Devices tab. Opens no serial subscription itself.
    """

    def __init__(self, dm: Any, ingestor: Any = None, recorder: Any = None, *,
                 dms_seen: Optional[set] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._dm = dm
        self._ingestor = ingestor
        self._recorder = recorder
        # Shared with the Devices tab so a port that has shown a Dead-Man's-Switch unlock prompt is
        # NEVER auto-polled here either (a stray write there can count as a failed attempt and trip
        # a wipe). main_window passes device_tab._dms_seen; tests pass their own set.
        self._dms_seen = dms_seen if dms_seen is not None else set()
        self._active_port: str = ""
        self._grid_fw: str = ""        # firmware the grid was built for (skip rebuilds)
        self._tx_buttons: list = []    # offensive-TX buttons (danger != "") — on only when ARMED
        self._safe_buttons: list = []  # non-TX buttons — enabled whenever the device is connected
        self._stream_buttons: list = []  # high-bandwidth STREAM verbs (ci.stream) — off on a LoRa relay link
        self._last_arm_state: Optional[str] = None
        self._last_link_view = None    # last Link-strip render, to repaint only on change
        self._fw_syncing = False       # guard: syncing the firmware combo must not re-fire its slot
        self._grid_cols: int = 3       # command-grid columns (was hard-coded 3)
        self._hit_edge_pt: int = 0     # touch-target min-height for grid/arm buttons (0 = none yet)
        self._last_operate_size: "Optional[str]" = None   # last size class (relayout debounce)
        self._op_panel = None          # D6b: selected command's OperationDetail atom (on _send)
        self._op_arg_edit = None       # D6b: optional arg field for a command with arguments
        self._build_ui()
        self._timer = QTimer(self)
        # The poll cadence is tier-aware (see _apply_poll_interval): base on USB/Wi-Fi, lengthened on a
        # constrained LoRa relay link so the auto-`status` probe can't saturate the mesh. Starts at base.
        self._poll_ms = POLL_BASE_MS
        self._timer.setInterval(self._poll_ms)
        self._timer.timeout.connect(self._poll_tick)
        self._reload_devices()
        self._refresh()

    # ── lifecycle: the poll runs only while the tab is visible ────────────
    def showEvent(self, ev) -> None:  # noqa: N802 (Qt override)
        super().showEvent(ev)
        self._reload_devices()
        self._refresh()
        self._timer.start()

    def hideEvent(self, ev) -> None:  # noqa: N802 (Qt override)
        super().hideEvent(ev)
        self._timer.stop()

    # ── UI ────────────────────────────────────────────────────────────────
    def _build_ui(self) -> None:
        _scroll = QScrollArea(self)
        _scroll.setWidgetResizable(True)
        _scroll.setFrameShape(QScrollArea.NoFrame)
        _content = QWidget()
        _scroll.setWidget(_content)
        _outer = QVBoxLayout(self)
        _outer.setContentsMargins(0, 0, 0, 0)
        _outer.addWidget(_scroll)
        root = QVBoxLayout(_content)

        # Header: device picker + force-firmware combo + telemetry line
        head = QHBoxLayout()
        self._head_row = head   # flips to a vertical stack on a compact canvas
        head.addWidget(QLabel("Device:"))
        self._device_combo = QComboBox()
        self._device_combo.setMinimumWidth(260)
        self._device_combo.currentIndexChanged.connect(self._on_device_changed)
        head.addWidget(self._device_combo)
        head.addSpacing(12)
        head.addWidget(QLabel("Firmware:"))
        self._fw_combo = QComboBox()
        self._fw_combo.addItem("Clear forced firmware", None)   # data None = release the force
        for key, disp in PROTOCOL_DISPLAY_NAMES.items():
            self._fw_combo.addItem(disp, key)
        self._fw_combo.setToolTip("Force this device to any firmware's command set, even if it may "
                                  "not work on the hardware (full manual control). 'Clear forced "
                                  "firmware' releases the force and keeps the current firmware (it "
                                  "does not re-probe; use the Devices tab to auto-detect).")
        self._fw_combo.currentIndexChanged.connect(self._on_fw_changed)
        head.addWidget(self._fw_combo)
        head.addStretch(1)
        root.addLayout(head)

        # LxveNode Link strip (read-only): tier badge + link quality + most-recent failover + role/peer,
        # shown only when the active device is on a relay link. Mirrors the arm-lamp one-liner idiom; the
        # state is derived by the pure link_strip_render so this stays a thin renderer. Hidden by default.
        self._link_label = QLabel("")
        self._link_label.setTextFormat(Qt.PlainText)
        self._link_label.setWordWrap(True)
        self._link_label.setStyleSheet("font-size:9pt;font-weight:bold;")
        self._link_label.setVisible(False)
        root.addWidget(self._link_label)

        self._telemetry_label = QLabel("")
        self._telemetry_label.setTextFormat(Qt.PlainText)
        self._telemetry_label.setWordWrap(True)
        self._telemetry_label.setStyleSheet("color:#8b949e;font-size:9pt;")
        root.addWidget(self._telemetry_label)

        # SAFE/ARMED lamp
        self._arm_label = QLabel("")
        self._arm_label.setTextFormat(Qt.PlainText)
        self._arm_label.setStyleSheet("color:#8b949e;font-size:10pt;font-weight:bold;")
        root.addWidget(self._arm_label)

        # Two-factor arm toggle. Only shown for firmwares that actually arm (LxveOS); hidden for firmwares
        # with no arm concept, where it would just be three dead buttons (see _refresh).
        arm_box = QGroupBox("Offensive-TX arm gate (two-factor)")
        self._arm_box = arm_box
        arm_row = QHBoxLayout(arm_box)
        self._btn_arm = QPushButton("Arm…")
        self._btn_arm.setToolTip("Request arming — the device replies with a one-time token.")
        self._btn_arm.clicked.connect(lambda: self._send("arm"))
        arm_row.addWidget(self._btn_arm)
        self._token_edit = QLineEdit()
        self._token_edit.setPlaceholderText("token from device")
        self._token_edit.setMaximumWidth(160)
        arm_row.addWidget(self._token_edit)
        self._btn_confirm = QPushButton("Confirm token")
        self._btn_confirm.setToolTip("Send the one-time token to complete arming (goes ARMED).")
        self._btn_confirm.clicked.connect(self._on_confirm_token)
        arm_row.addWidget(self._btn_confirm)
        self._btn_disarm = QPushButton("Disarm")
        self._btn_disarm.setToolTip("Hard-disarm: return the device to SAFE. Always available.")
        self._btn_disarm.clicked.connect(lambda: self._send("disarm"))
        arm_row.addWidget(self._btn_disarm)
        arm_row.addStretch(1)
        root.addWidget(arm_box)

        # Command grid (rebuilt per active-device firmware)
        self._grid_box = QGroupBox("Commands")
        self._grid_layout = QVBoxLayout(self._grid_box)
        root.addWidget(self._grid_box)

        # Selected-operation detail pane (Spade D6b): the grid is the SELECTOR; choosing a command
        # shows its OperationDetail atom here, wired to the REAL guarded self._send (never a
        # re-parented send, never a re-implemented floor). Replaces the old QInputDialog.
        self._op_detail_box = QGroupBox("Selected operation")
        self._op_detail_layout = QVBoxLayout(self._op_detail_box)
        self._op_hint = QLabel("Select a command above to configure and run it.")
        self._op_hint.setStyleSheet("color:#8b949e;")
        self._op_detail_layout.addWidget(self._op_hint)
        root.addWidget(self._op_detail_box)

        # Small activity log (sent commands / errors — this tab is button-driven, not a terminal)
        self._log = QTextEdit()
        self._log.setReadOnly(True)
        self._log.setMaximumHeight(120)
        self._log.setPlaceholderText("Sent commands and results appear here.")
        root.addWidget(self._log)
        root.addStretch(1)
        self._relayout_operate(force=True)   # seed grid cols / hit target / header pre-build

    # ── responsive layout ─────────────────────────────────
    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().resizeEvent(event)
        self._relayout_operate()

    def _relayout_operate(self, force: bool = False) -> None:
        """Re-apply the Operate layout on a size-class change (debounced). ``force`` runs it once
        at build so the grid columns + button hit-target are seeded before the first grid build."""
        from src.ui.qt.layout_profile import layout_profile, operate_layout
        dpi = self.logicalDpiX() or 96
        from src.ui.qt.touch_mode import touch_active
        profile = layout_profile(max(1, self.width()), max(1, self.height()),
                                 touch=touch_active(), dpi=dpi)
        if not force and profile.size == self._last_operate_size:   # debounce on the size class
            return
        self._last_operate_size = profile.size
        self._apply_operate_layout(operate_layout(profile))

    def _apply_operate_layout(self, ol) -> None:
        """Apply the Operate resolver: header stacks on compact, the log shrinks on dense chrome,
        arm buttons get a touch-target min-height, and the command grid re-flows its columns."""
        from PyQt5.QtWidgets import QBoxLayout
        self._head_row.setDirection(QBoxLayout.TopToBottom if ol.stack else QBoxLayout.LeftToRight)
        self._log.setMaximumHeight(72 if ol.collapse_chrome else 120)
        self._hit_edge_pt = ol.hit_edge_pt
        for btn in (self._btn_arm, self._btn_confirm, self._btn_disarm):
            btn.setMinimumHeight(ol.hit_edge_pt)
        # Command grid columns change 1:1 with the size class; re-flow a built grid when they do.
        if ol.columns != self._grid_cols:
            self._grid_cols = ol.columns
            if self._grid_fw:
                self._rebuild_grid(self._grid_fw)

    # ── device selection ──────────────────────────────────────────────────
    def _reload_devices(self) -> None:
        """Repopulate the device picker (connected first), preserving the current selection if it is
        still present. Cheap; safe to call every show/poll."""
        try:
            devices = self._dm.list_devices()
        except Exception:
            devices = []
        devices.sort(key=lambda d: (not getattr(d, "connected", False), getattr(d, "port", "")))
        want = self._active_port
        self._device_combo.blockSignals(True)
        self._device_combo.clear()
        for d in devices:
            port = getattr(d, "port", "")
            mark = "" if getattr(d, "connected", False) else "  (disconnected)"
            fw = getattr(d, "firmware", "") or "?"
            self._device_combo.addItem(f"{port} — {fw}{mark}", port)
        idx = self._device_combo.findData(want) if want else -1
        if idx < 0 and self._device_combo.count():
            idx = 0
        if idx >= 0:
            self._device_combo.setCurrentIndex(idx)
            self._active_port = self._device_combo.itemData(idx) or ""
        else:
            self._active_port = ""
        self._device_combo.blockSignals(False)

    def _on_device_changed(self, _idx: int) -> None:
        self._active_port = self._device_combo.currentData() or ""
        self._last_arm_state = None  # force a lamp repaint for the newly-selected device
        self._refresh()

    def select_device(self, port: str) -> bool:
        """Pre-select a device in the console by *port* — the receive side of a cross-surface hand-off
        (P3 FlowIntent: HUNT/Targets "Operate this device"). **NAVIGATION-ONLY:** it touches ONLY the
        picker combo, driving the normal read-only :meth:`_on_device_changed` refresh + lamp repaint.
        It never sends, never sets ``arm_state``, never touches the arm token or the TX buttons — the
        SAFE/ARMED two-factor arm stays the single arming gate, so a hand-off can never one-tap a send.
        Returns True iff *port* was found + selected."""
        if not port:
            return False
        self._reload_devices()
        idx = self._device_combo.findData(port)
        if idx < 0:
            return False
        self._device_combo.setCurrentIndex(idx)   # fires _on_device_changed -> read-only refresh only
        return True

    def _on_fw_changed(self, _idx: int) -> None:
        """Force (or clear the force on) the active device's firmware — the single-device deep
        control that used to live on Broadcast's per-device section. set_firmware fires
        on_device_changed, so _refresh rebuilds the command grid for the new firmware."""
        if self._fw_syncing:
            return
        dev = self._active_device()
        if dev is None:
            return
        from src.core.activity_log import activity_log
        data = self._fw_combo.currentData()
        if data is None:   # release the force, keep the current firmware (no re-probe)
            self._dm.set_firmware(self._active_port, dev.firmware, forced=False)
            activity_log().emit_line(
                "operate", f"[{self._active_port}] cleared forced firmware "
                f"(keeps {dev.firmware or 'unknown'})")
        else:              # force to the chosen firmware + its command set
            self._dm.set_firmware(self._active_port, str(data), forced=True)
            disp = PROTOCOL_DISPLAY_NAMES.get(str(data), str(data))
            activity_log().emit_line(
                "operate", f"[{self._active_port}] forced firmware -> {disp} "
                "(manual override; may not match the hardware)", level="warn")

    def _active_device(self):
        port = self._active_port
        if not port:
            return None
        try:
            return self._dm.get_device(port)
        except Exception:
            return None

    def _active_supports_arm(self) -> bool:
        """Whether the active device's firmware implements the two-factor ARM handshake. Only those
        firmwares gate offensive-TX behind the armed lockout; the rest are confirm-gated instead."""
        dev = self._active_device()
        fw = (getattr(dev, "firmware", "") if dev is not None else "") or ""
        if not fw:
            return False
        try:
            return bool(getattr(get_protocol(fw), "supports_arm", False))
        except Exception:
            return False

    # ── command grid ──────────────────────────────────────────────────────
    def _rebuild_grid(self, firmware: str) -> None:
        """Rebuild the command grid for *firmware*'s catalog, grouped by category. Offensive-TX verbs go
        into ``_tx_buttons``, the rest ``_safe_buttons`` — split by :func:`safety.classify` (the SAME
        check the send path enforces) so a dangerous verb with no explicit ``danger=`` field (Marauder /
        ESP32-DIV catalogs set none) is still correctly flagged, and the button state matches enforcement."""
        self._grid_fw = firmware
        self._tx_buttons = []
        self._safe_buttons = []
        self._stream_buttons = []
        # Personalize the group title with the firmware so the operator sees whose buttons these are.
        disp = PROTOCOL_DISPLAY_NAMES.get(firmware, firmware) if firmware else ""
        self._grid_box.setTitle(f"Commands — {disp}" if disp else "Commands")
        # Clear the existing grid contents.
        while self._grid_layout.count():
            item = self._grid_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        # No connected device yet — explain how to get here instead of a firmware-less "no catalog" message
        # (which reads as an error).
        dev = self._active_device()
        if dev is None or not getattr(dev, "connected", False):
            hint = QLabel("No device connected — connect one on the Devices tab, then pick it above to "
                          "control it here.")
            hint.setWordWrap(True)
            self._grid_layout.addWidget(hint)
            self._grid_box.setTitle("Commands")
            return
        proto = get_protocol(firmware)
        commands = list(proto.cached_commands())  # copy — the cached list is shared/read-only
        if not commands:
            drv = getattr(proto, "driver_type", "")
            if firmware == "esp32-div" and drv == "controlmap":
                msg = ("Stock ESP32-DIV is touch-operated — it takes no serial commands. Flash the "
                       "ESP32-DIV serial fork to control it from here.")
            elif drv == "controlmap":
                msg = "This device has no serial command CLI — control it from the device itself."
            else:
                msg = "No command catalog for this device's firmware."
            hint = QLabel(msg)
            hint.setWordWrap(True)
            self._grid_layout.addWidget(hint)
            return
        # Group by category, preserving first-seen order.
        groups: "dict[str, list]" = {}
        for ci in commands:
            groups.setdefault(getattr(ci, "category", "") or "Other", []).append(ci)
        cols = max(1, self._grid_cols)   # size-driven columns (was hard-coded 3)
        from src.core import op_spec
        for category, cmds in groups.items():
            box = QGroupBox(category)
            grid = QGridLayout(box)
            grid.setSpacing(6)
            for i, ci in enumerate(cmds):
                # Show the human description ("Scan for APs and stations"), not the raw command; the
                # exact command (ci.name) still leads the tooltip and is the only string ever sent.
                btn = QPushButton(ci.description or op_spec.pretty_label(ci))
                btn.setMinimumHeight(self._hit_edge_pt)   # real touch target (0 until first layout)
                # The authoritative danger level (same call the send path uses), not the raw catalog field.
                danger = safety.classify(ci.name, ci)
                tip = ci.name + (f"\n{ci.description}" if ci.description else "")
                if getattr(ci, "args", ""):
                    tip += f"\nargs: {ci.args}"
                if danger:
                    tip += f"\n[{danger}]"
                    # Visual danger cue so a deauth/jam verb reads differently from a scan at a glance.
                    color = "#f85149" if danger == "illegal-tx" else "#d29922"
                    btn.setStyleSheet(f"QPushButton {{ border: 1px solid {color}; color: {color}; }}")
                btn.setToolTip(tip)
                btn.setProperty("base_tip", tip)   # so _refresh can append the "disabled until ARMED" hint
                btn.clicked.connect(lambda _checked=False, c=ci: self._on_command_selected(c))
                grid.addWidget(btn, i // cols, i % cols)
                if danger:
                    self._tx_buttons.append(btn)
                else:
                    self._safe_buttons.append(btn)
                # A high-bandwidth stream verb (ci.stream) is additionally gated by the link tier in
                # _refresh — a verb can be both a stream AND a TX verb, so this is a separate list that
                # layers on top of the tx/safe enable, never instead of it.
                if getattr(ci, "stream", False):
                    self._stream_buttons.append(btn)
            grid.setColumnStretch(cols, 1)   # slack column: buttons take natural width, not full-span
            self._grid_layout.addWidget(box)

    def _on_command_selected(self, ci) -> None:
        """A grid command was chosen: show its OperationDetail atom in the detail pane, wired to the
        REAL guarded send (``self._send``) + an arm-derived readiness gate. Grid = the selector;
        the atom is where the op runs. Start routes safety.classify + tx_hard_block (two-factor arm)
        + confirm, so an offensive op is never one-tap and the floor is never re-implemented."""
        self._op_hint.setVisible(False)
        if self._op_panel is not None:
            self._op_panel.setParent(None)
            self._op_panel.deleteLater()
            self._op_panel = None
        if self._op_arg_edit is not None:
            self._op_arg_edit.setParent(None)
            self._op_arg_edit.deleteLater()
            self._op_arg_edit = None
        panel = OpPanel(ci, self._send, ready_fn=self._op_ready_fn(ci))
        # A command with args gets a seed field (placeholder = the firmware's arg spec) above the
        # atom; its text feeds the panel's arg. No args -> the bare verb is sent.
        if getattr(ci, "args", ""):
            edit = QLineEdit()
            edit.setPlaceholderText(f"args: {ci.args}")
            edit.textChanged.connect(panel.set_arg)
            self._op_detail_layout.addWidget(edit)
            self._op_arg_edit = edit
        self._op_detail_layout.addWidget(panel)
        self._op_panel = panel

    def _op_ready_fn(self, ci):
        """A zero-arg readiness provider for the selected command's OpPanel Start: an offensive verb
        is not ready ('arm to transmit') until the device is ARMED; a safe verb is ready
        when connected. Mirrors the grid's tx-enable gate — the UX layer that pairs with the real
        floor (``_send``'s tx_hard_block still hard-refuses at write time regardless of this)."""
        def ready():
            dev = self._active_device()
            if dev is None or not getattr(dev, "connected", False):
                return (False, "connect the device first")
            if (safety.classify(ci.name, ci) and self._active_supports_arm()
                    and getattr(dev, "arm_state", "") != "armed"):
                return (False, "arm to transmit")
            return (True, "")
        return ready

    # Operate-Home delegation: thin wrappers so Home never re-implements the guarded core
    def run_curated(self, ci: Any, arg: str = "") -> None:
        """Fire a curated Operate-Home tile's command through the EXISTING guarded send. Same as an
        OpPanel Start: op_command builds the string, then ``_send`` (classify -> tx_hard_block ->
        confirm -> write). No new send path; ``safety.py`` untouched."""
        from src.core import op_spec
        self._send(op_spec.op_command(ci, arg), ci)

    def ready_for(self, ci: Any):
        """The zero-arg readiness callable for *ci* (see :meth:`_op_ready_fn`). Home calls
        ``ready_for(ci)()`` -> ``(ok, reason)`` to render a tile enabled or disabled-with-reason."""
        return self._op_ready_fn(ci)

    def safe_state(self) -> None:
        """STOP / return-to-SAFE for an arming firmware: ``disarm`` via the arm-flow send (same
        as the Disarm button), so Home's STOP never duplicates the arm UI. Non-dangerous -> never
        ``tx_hard_block``-gated."""
        self._send("disarm")

    # ── arm toggle ────────────────────────────────────────────────────────
    def _on_confirm_token(self) -> None:
        token = self._token_edit.text().strip()
        if not token:
            self._append_log("[enter the token the device printed after Arm…]")
            return
        self._send(f"arm {token}")

    # ── send path (mirrors DeviceTab._on_send's guarded core) ─────────────
    def _send(self, cmd: str, ci: Any = None) -> None:
        """Write *cmd* to the active device's connection through the guarded path: safety LABEL/warn
        on a dangerous verb (never blocks), then ``SerialConnection.write`` (rejects control chars /
        raises if disconnected). Mirrors the Devices tab's ingestor scan-ordinal + macro-recorder
        parity so a second write door can't desync either. Best-effort: never raises to caller."""
        cmd = (cmd or "").strip()
        if not cmd:
            return
        conn = None
        try:
            conn = self._dm.get_connection(self._active_port)
        except Exception:
            conn = None
        if conn is None:
            self._append_log("[no connection — connect the device on the Devices tab first]")
            return
        # Safety gate: LABEL + warn on dangerous commands; never block. Reloaded each send so a
        # settings change takes effect immediately (same posture as DeviceTab._on_send).
        settings = load_settings()
        danger = safety.classify(cmd, ci)
        # Defense-in-depth TX lockout: on a firmware that implements arming (LxveOS), an offensive-TX verb
        # is REFUSED unless the device is explicitly armed at send time — not just because a button was left
        # enabled during the <=2s between an armed -> safe change and the next poll repaint. On firmware with
        # NO arm concept (Marauder/DIV/GhostESP/Bruce), there is nothing to arm, so it is confirm-gated below
        # instead of dead-ended — every button is usable for authorized lab work (owner directive).
        if danger and safety.tx_hard_block(
            danger, self._active_supports_arm(), getattr(self._active_device(), "arm_state", "")
        ):
            state = getattr(self._active_device(), "arm_state", "")
            self._append_log(f"[blocked: '{cmd}' needs the device ARMED "
                             f"(currently {state or 'unknown'}) — Arm first]")
            return
        if safety.should_confirm(danger, settings):
            reply = QMessageBox.warning(
                self, "Confirm dangerous command", safety.lab_only_warning_text(cmd, danger),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                self._append_log(f"[cancelled: {cmd}]")
                return
        take_back = None
        if self._ingestor is not None:
            try:        # before the write: the board's echo can be read before it returns
                take_back = self._ingestor.note_command_writing(self._active_port, cmd)
            except Exception:
                pass
        try:
            conn.write(cmd)
        except Exception as exc:
            if take_back is not None:
                take_back()
            self._append_log(f"[send error: {exc}]")
            return
        # Scan-ordinal parity + macro capture (both guarded — bookkeeping must never fail a send).
        if self._ingestor is not None:
            try:
                self._ingestor.note_command_sent(self._active_port, cmd)
            except Exception:
                pass
        if self._recorder is not None:
            try:
                self._recorder.record_command(cmd)
            except Exception:
                pass
        self._append_log(f"> {cmd}")
        # Mirror the sent command into the app-wide activity bus so the always-visible bottom terminal
        # echoes Operate-console sends too (this console keeps its own focused log). Guarded — never
        # break a send. Matches DeviceTab._on_send's "cmd" tap so every send door is reflected.
        try:
            from src.core.activity_log import activity_log
            activity_log().emit_line("operate", f"[{self._active_port}] > {cmd}")
        except Exception:  # noqa: BLE001
            pass

    def _append_log(self, text: str) -> None:
        self._log.append(text)

    # ── poll + refresh ────────────────────────────────────────────────────
    def _poll_tick(self) -> None:
        """Timer body: optionally auto-send a poll-safe ``status`` to refresh the header, then
        repaint from the (ingestor-updated) Device. The auto-send is GATED like the connect-time
        probe — skip a DMS-gated or disconnected port — and only fires for a firmware whose catalog
        defines ``status``, so a firmware that wouldn't understand it never gets a stray write."""
        dev = self._active_device()
        connected = dev is not None and getattr(dev, "connected", False)
        if connected and self._active_port not in self._dms_seen:
            if self._firmware_has_status(getattr(dev, "firmware", "")):
                try:
                    conn = self._dm.get_connection(self._active_port)
                    if conn is not None:
                        conn.write("status")
                except Exception:
                    pass  # a poll write is best-effort; never surface an error from the timer
        self._refresh()

    @staticmethod
    def _firmware_has_status(firmware: str) -> bool:
        """True when *firmware*'s command catalog defines a ``status`` verb (so an auto-poll
        ``status`` is a real command, not a stray write). LxveOS documents it as poll-safe."""
        if not firmware:
            return False
        try:
            return any(c.name == "status" for c in get_protocol(firmware).cached_commands())
        except Exception:
            return False

    def _refresh(self) -> None:
        """Repaint header + lamp + button-enable from the shared Device. Read-only, no writes."""
        dev = self._active_device()
        connected = bool(dev is not None and getattr(dev, "connected", False))
        # Grid: rebuild only when the active firmware changed (buttons are otherwise stable).
        firmware = (getattr(dev, "firmware", "") if dev is not None else "") or ""
        if firmware != self._grid_fw:
            self._rebuild_grid(firmware)
        # Sync the force-firmware combo to the device's state WITHOUT re-firing its handler: index 0
        # ("Clear forced firmware") unless the firmware is currently forced.
        self._fw_syncing = True
        forced = bool(getattr(dev, "firmware_forced", False)) if dev is not None else False
        idx = self._fw_combo.findData(firmware) if forced else 0
        self._fw_combo.setCurrentIndex(max(0, idx))
        self._fw_syncing = False
        # Telemetry header.
        telemetry = getattr(dev, "telemetry", {}) if dev is not None else {}
        self._telemetry_label.setText(self._telemetry_line(telemetry))
        # Lamp (display only). A coarse tx= fallback can light the lamp before any arm event, but it
        # NEVER gates the TX buttons below — see tx_armed. `(telemetry or {})` guards a None value.
        state = getattr(dev, "arm_state", "") if dev is not None else ""
        if not state and dev is not None:
            tx = (getattr(dev, "telemetry", {}) or {}).get("tx")
            if tx is True:
                state = "armed"
            elif tx is False:
                state = "safe"
        if state != self._last_arm_state:
            self._last_arm_state = state
            text, color = arm_lamp_render(state)
            self._arm_label.setText(text or "○ (no arm state reported)")
            css = f"color:{color or '#8b949e'};font-size:10pt;font-weight:bold;"
            self._arm_label.setStyleSheet(css)
        # Arm box only applies to firmware that arms; hide the three dead buttons otherwise.
        arm_fw = self._active_supports_arm()
        self._arm_box.setVisible(arm_fw)
        # TX-button enable. On arming firmware: offensive-TX enables only when ARMED (arm_state directly,
        # not the tx=-derived display `state`, so a merely TX-capable SAFE board can't enable one). On
        # firmware with no arm concept: enabled whenever connected, and each send is confirm-gated in
        # _send (owner directive: authorized lab use, total functionality). _send re-checks both.
        tx_armed = connected and getattr(dev, "arm_state", "") == "armed"
        tx_enabled = tx_armed if arm_fw else connected
        # When an offensive-TX button is greyed out because the arming firmware is still SAFE, its
        # tooltip should say WHY (and how to enable it) rather than looking inexplicably dead.
        arm_hint = "\nDisabled until ARMED — use the arm gate above (Arm… → Confirm token)."
        for b in self._tx_buttons:
            b.setEnabled(tx_enabled)
            base = b.property("base_tip") or b.toolTip()
            b.setToolTip(base + (arm_hint if (arm_fw and not tx_armed) else ""))
        for b in self._safe_buttons:
            b.setEnabled(connected)
        self._btn_arm.setEnabled(connected and state != "armed")
        self._btn_confirm.setEnabled(connected and state == "pending")
        self._btn_disarm.setEnabled(connected)
        # D6b: keep the selected-op atom's Start in sync with arm/connection state (the same poll
        # repaint that syncs the grid buttons). The real floor (tx_hard_block) is enforced at send
        # regardless — this is only the honest UX gate.
        if self._op_panel is not None:
            self._op_panel.refresh_ready()
        # Tier-aware stream gate (LxveNode): high-bandwidth STREAM verbs (live pcap / packet monitor /
        # sniff / wardrive tail) are disabled on a constrained LoRa/compact relay link, so the operator
        # can't fire something the link can't carry — the target's compact console text still streams
        # back regardless. Layered AFTER the tx/safe enable pass: a stream verb keeps its normal
        # connected/armed logic AND is additionally gated by the link tier. Tooltips are rebuilt from
        # base_tip each pass (never appended in place) so a hint can't accumulate across refreshes.
        link = getattr(dev, "link", {}) if dev is not None else {}
        # A relay that has gone silent (no frame within LINK_STALE_S) — its tier/quality are now old, so
        # treat the link as stale: the strip shows it muted, the poll throttles, and streams are gated.
        link_ts = getattr(dev, "link_ts", 0.0) if dev is not None else 0.0
        stale_link = bool(link_ts) and (time.monotonic() - link_ts) > LINK_STALE_S
        stream_off = stream_blocked(link, stale_link)
        stream_hint = "\nLoRa link: compact commands only — move to Wi-Fi range to stream."
        for b in self._stream_buttons:
            suffix = ""
            if b in self._tx_buttons and arm_fw and not tx_armed:
                suffix += arm_hint
            if stream_off:
                b.setEnabled(False)
                suffix += stream_hint
            b.setToolTip((b.property("base_tip") or "") + suffix)
        # Link strip + tier-aware poll cadence, both derived from the same read-only Device.link.
        self._update_link_strip(link, stale_link)
        self._apply_poll_interval(link, stale_link)

    def _update_link_strip(self, link: dict, stale: bool = False) -> None:
        """Repaint the LxveNode Link strip from the active Device's (read-only) link state. Hidden when
        the device reports no link; otherwise a compact tier/quality/failover/role one-liner (muted +
        "stale" when the relay has gone silent). Re-renders only when the derived view changes (cheap on
        the Qt thread), mirroring the arm-lamp idiom. The strip is display-only telemetry — it drives nothing."""
        view = link_strip_render(link if isinstance(link, dict) else {}, stale)
        if view == self._last_link_view:
            return
        self._last_link_view = view
        self._link_label.setVisible(view.visible)
        if view.visible:
            self._link_label.setText(view.text)
            self._link_label.setStyleSheet(f"color:{view.color};font-size:9pt;font-weight:bold;")

    def _apply_poll_interval(self, link: dict, stale: bool = False) -> None:
        """Lengthen the status-poll cadence on a constrained LoRa/compact relay link (or a stale one) so
        the auto-``status`` probe doesn't saturate the mesh / hammer a dead relay (base 2 s on USB/Wi-Fi,
        ~15 s on LoRa/stale). The decision is the pure :func:`poll_interval_ms`; this only applies the
        result to the timer when it changes."""
        want = poll_interval_ms(link if isinstance(link, dict) else {}, stale=stale)
        if want != self._poll_ms:
            self._poll_ms = want
            self._timer.setInterval(want)

    # Public slot so main_window can push a live serial line for an immediate repaint (no second
    # subscription — the Device is already mutated by the ingestor; this just repaints if shown).
    def on_line_received(self, port: str, line: str) -> None:  # noqa: ARG002
        if port and port == self._active_port:
            self._refresh()

    @staticmethod
    def _telemetry_line(t: dict) -> str:
        """One compact identity/telemetry line from a device_info dict (present keys only). Mirrors
        the Devices tab's formatter so both surfaces read identically."""
        if not t:
            return ""
        parts = []
        ident = "/".join(str(t[k]) for k in ("board", "chip") if t.get(k))
        if ident:
            parts.append(ident)
        if t.get("fw"):
            parts.append(f"fw {t['fw']}")
        if t.get("ui"):
            parts.append(f"ui {t['ui']}")
        ops = t.get("ops")
        if isinstance(ops, dict):
            parts.append(f"ops {ops.get('ready', 0)}/{ops.get('planned', 0)}/"
                         f"{ops.get('attachable_unavailable', 0)}")
        heap = t.get("heap")
        if isinstance(heap, int):
            parts.append(f"heap {heap // 1024} KB")
        return "  ·  ".join(parts)
