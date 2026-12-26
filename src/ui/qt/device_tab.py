"""Device list, serial terminal and command palette."""

from __future__ import annotations

import html
import logging
import os
import threading
from collections import deque

from PyQt5.QtCore import QObject, Qt, QThread, QTimer, pyqtSignal
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from src.config.settings import load_settings, save_settings
from src.core import safety
from src.core.bluejammer_control import (
    BlueJammerController,
    ControlMap,
    ControlUnavailable,
    HttpTransport,
    Mode,
)
from src.core.device_manager import DeviceManager, Origin
from src.core.placeholders import placeholder_tokens, sanitize_arg, substitute_tokens
from src.core.serial_handler import SerialConnection, WithheldLine
from src.protocols import (
    PROTOCOL_DISPLAY_NAMES,
    get_protocol,
    get_protocol_by_display,
    resolve_protocol_name,
)
from src.ui.qt.arm_lamp import arm_lamp_render
from src.ui.qt.layout_profile import device_layout, layout_profile
from src.ui.qt.meshtastic_panel import MeshtasticPanel
from src.ui.qtshell.plain_text import escaped
from src.ui.qtshell.theme import colors as C

log = logging.getLogger(__name__)

# Firmware options for the per-device protocol selector: "Auto-detect" plus every
# registered protocol's display name (de-duplicated, generic/raw last).
_AUTO_DETECT = "Auto-detect"


def _firmware_choices() -> list[str]:
    seen: list[str] = []
    for name, disp in PROTOCOL_DISPLAY_NAMES.items():
        if disp not in seen and name not in ("generic", "raw"):
            seen.append(disp)
    seen.append("Generic / Raw")
    return [_AUTO_DETECT] + seen


# Every protocol instance, for the aggregated command palette (built once).
_ALL_PROTOCOLS = [
    get_protocol_by_display(d) for d in PROTOCOL_DISPLAY_NAMES.values()
]


class _LineSignal(QObject):
    """Helper to bridge threaded serial callbacks to Qt signals."""
    line_received = pyqtSignal(str, str)
    notice_received = pyqtSignal(str, str)


class _ProbeSignal(QObject):
    """Bridge the background connect-time probe result back onto the Qt thread."""
    probe_done = pyqtSignal(str)  # port whose probe just finished


# Destroying a running QThread aborts the process. DNS resolution can outlast both the HTTP
# timeout and the shutdown wait, so keep the worker alive until it finishes.
_BJ_KEEPALIVE_WORKERS: set = set()


class _BjCommandQueue(QThread):
    """One FIFO worker keeps blocking HTTP calls (urlopen timeout=4) off the GUI thread
    without letting concurrent requests reorder button presses.

    STOP is never dropped by an in-flight guard. It purges any queued not-yet-started
    Arm (a later STOP supersedes a pending Arm) and enqueues itself, so the device
    deterministically ends Idle. STOP stays dispatchable at all times.

    Monotonic IDs let the GUI ignore stale results. Each action catches
    ControlUnavailable and PermissionError and returns a status string. Queued signals
    carry results and busy changes to the GUI thread. On close, request_stop discards
    pending work and a bounded wait joins the active request.
    """

    done = pyqtSignal(int, str)
    busy_changed = pyqtSignal(bool)    # True while an op is queued/running (Arm buttons disabled)

    def __init__(self) -> None:
        super().__init__()
        self._cond = threading.Condition()
        self._deque: "deque" = deque()   # (op_id, kind, action); kind in {"arm", "stop"}
        self._processing = False
        self._stopping = False

    def _busy_locked(self) -> bool:
        return self._processing or bool(self._deque)

    def enqueue(self, op_id: int, kind: str, action) -> None:
        """Append an op. A STOP first drops any queued not-yet-started Arm (it supersedes them) so the
        device can't be left armed by an Arm sitting behind the STOP; STOP itself is always kept."""
        with self._cond:
            if kind == "stop":
                self._deque = deque(op for op in self._deque if op[1] == "stop")
            self._deque.append((op_id, kind, action))
            busy = self._busy_locked()
            self._cond.notify_all()
        self.busy_changed.emit(busy)

    def request_stop(self) -> None:
        """Ask the worker to exit after the in-flight op (if any); abandons queued not-yet-started ops."""
        with self._cond:
            self._stopping = True
            self._cond.notify_all()

    def run(self) -> None:
        while True:
            with self._cond:
                while not self._deque and not self._stopping:
                    self._cond.wait()
                if self._stopping:
                    return
                op_id, _kind, action = self._deque.popleft()
                self._processing = True
            try:
                result = action()
            except Exception as exc:  # noqa: BLE001 — a worker exception must never abort the app
                result = f"BlueJammer action failed: {exc}"
            with self._cond:
                self._processing = False
                busy = self._busy_locked()
            self.done.emit(op_id, result)
            self.busy_changed.emit(busy)


class DeviceTab(QWidget):
    # The BlueJammer controller reports from its worker thread.
    _bj_said = pyqtSignal(str)

    def __init__(self, dm: DeviceManager, pool=None, ingestor=None, recorder=None) -> None:
        super().__init__()
        self._dm = dm
        # The shared pool makes sightings available to other devices through AutoRouter.
        self._pool = pool
        self._ingestor = ingestor
        # The shared recorder ignores commands outside a recording.
        self._recorder = recorder
        if self._pool is not None and self._ingestor is None:
            from src.core.target_ingest import TargetIngestor
            # Pass the DeviceManager so a device_info line (LxveOS status/info) updates the
            # connected Device's runtime caps even on the standalone Devices-tab ingestor (no hub).
            self._ingestor = TargetIngestor(self._pool, devices=self._dm)
        self._active_conn: SerialConnection | None = None
        self._active_port: str = ""
        self._dms_auth = None  # Optional DeadManAuth instance, set by main window
        self._line_signal = _LineSignal()
        self._line_signal.line_received.connect(self._on_line_received)
        self._bj_said.connect(self._bj_show)
        self._line_signal.notice_received.connect(self._on_notice_received)
        self._devtab_line_cbs: dict = {}  # port -> our on_line cb, so disconnect removes exactly it
        self._ingest_proto: dict[str, str] = {}  # port -> protocol_name the ingestor is parsing with
        # Probe results arrive off the GUI thread.
        self._probe_signal = _ProbeSignal()
        self._probe_signal.probe_done.connect(self._on_probe_done)
        # Never probe a port that showed an unlock prompt. An unsolicited command can cost an
        # attempt and trigger a wipe or brick the board.
        self._dms_seen: set[str] = set()
        # Predicate: does the always-visible bottom terminal already own this port's connection? The
        # main window overrides this after both are built (it renders that RX itself, so we must not
        # double-echo). Defaults to "no" so a standalone Devices tab still echoes its returns to the bus.
        self._pterm_owns_port = lambda port: False
        self._last_device_size: str | None = None  # last layout_profile().size, for resize debounce

        self._build_ui()
        self._refresh_devices()

        # Auto-refresh device list every 3 seconds
        self._timer = QTimer(self)
        self._timer.setInterval(3000)
        self._timer.timeout.connect(self._refresh_devices)
        # Pause list polling while hidden. Serial I/O continues independently.

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().resizeEvent(event)
        self._relayout_for_size()

    def _relayout_for_size(self) -> None:
        dpi = self.logicalDpiX() or 96
        from src.ui.qt.touch_mode import touch_active
        profile = layout_profile(max(1, self.width()), max(1, self.height()),
                                 touch=touch_active(), dpi=dpi)
        if profile.size == self._last_device_size:  # debounce: reflow only on a size-class change
            return
        self._last_device_size = profile.size
        self._apply_device_layout(device_layout(profile))

    def _apply_device_layout(self, layout) -> None:
        self._splitter.setOrientation(Qt.Vertical if layout.stack_panels else Qt.Horizontal)
        # Compact layouts must keep the arm indicator, detector alerts and connection health
        # visible. Interface mode controls a separate set of widgets.
        for lbl in (self._caps_label, self._telemetry_label, self._snapshot_label):
            lbl.setVisible(not layout.collapse_chrome)

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        splitter = QSplitter(Qt.Horizontal)
        self._splitter = splitter  # kept for the adaptive relayout (orientation flip)

        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QFrame.NoFrame)
        left_scroll.setMinimumWidth(200)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)

        lbl = QLabel("Devices")
        lbl.setObjectName("card_title")
        left_layout.addWidget(lbl)

        self._device_list = QListWidget()
        self._device_list.setMinimumHeight(80)
        self._device_list.currentItemChanged.connect(self._on_device_selected)
        left_layout.addWidget(self._device_list, stretch=1)

        # The firmware selection controls both the parser and the command palette.
        fw_row = QHBoxLayout()
        self._firmware_label = QLabel("Firmware:")
        fw_row.addWidget(self._firmware_label)
        self._firmware_combo = QComboBox()
        self._firmware_combo.setToolTip(
            "Tell Cyber Controller which firmware this board runs, so it parses the "
            "device's replies and offers the matching command set (defaults to Marauder)."
        )
        self._firmware_combo.addItems(_firmware_choices())
        self._firmware_combo.currentIndexChanged.connect(
            lambda _i: (self._update_bj_panel(), self._persist_firmware())
        )
        fw_row.addWidget(self._firmware_combo, stretch=1)
        left_layout.addLayout(fw_row)

        # Prefer reported capabilities to the profile's static list.
        self._caps_label = QLabel("")
        self._caps_label.setObjectName("caps_label")
        self._caps_label.setWordWrap(True)
        self._caps_label.setTextFormat(Qt.RichText)  # capN tokens render muted/distinct
        self._caps_label.setStyleSheet(f"color:{C.TEXT_MUTED};font-size:9pt;")
        left_layout.addWidget(self._caps_label)
        self._update_capabilities()

        # Some firmware reports live telemetry only after a status reply.
        self._telemetry_label = QLabel("")
        self._telemetry_label.setObjectName("telemetry_label")
        self._telemetry_label.setWordWrap(True)
        self._telemetry_label.setStyleSheet(f"color:{C.TEXT_DIM};font-size:9pt;")
        left_layout.addWidget(self._telemetry_label)
        self._update_telemetry()

        # An open connection alone does not show that firmware answered.
        self._health_label = QLabel("")
        self._health_label.setObjectName("health_label")
        self._health_label.setTextFormat(Qt.RichText)
        self._health_label.setWordWrap(True)
        self._health_label.setStyleSheet("font-size:9pt;")
        left_layout.addWidget(self._health_label)

        # Leave the lamp blank until firmware reports its state. Refresh it on selection and
        # incoming lines.
        self._arm_label = QLabel("")
        self._arm_label.setObjectName("arm_label")
        self._arm_label.setTextFormat(Qt.PlainText)
        self._arm_label.setStyleSheet("font-size:9pt;font-weight:bold;")
        left_layout.addWidget(self._arm_label)
        self._update_arm_lamp()

        # Keep the latest detector alert visible between reports.
        self._alert_label = QLabel("")
        self._alert_label.setObjectName("alert_label")
        self._alert_label.setTextFormat(Qt.PlainText)
        self._alert_label.setWordWrap(True)
        self._alert_label.setStyleSheet(f"color:{C.ALERT};font-size:9pt;")
        left_layout.addWidget(self._alert_label)
        self._update_alert_line()

        # The snapshot is a point-in-time count of nearby devices and alerts.
        self._snapshot_label = QLabel("")
        self._snapshot_label.setObjectName("snapshot_label")
        self._snapshot_label.setTextFormat(Qt.PlainText)
        self._snapshot_label.setWordWrap(True)
        self._snapshot_label.setStyleSheet(f"color:{C.INFO};font-size:9pt;")
        left_layout.addWidget(self._snapshot_label)
        self._update_snapshot_line()

        btn_row = QHBoxLayout()
        self._btn_connect = QPushButton("Connect")
        self._btn_connect.setToolTip("Open a serial link to the selected device.")
        self._btn_connect.clicked.connect(self._on_connect)
        btn_row.addWidget(self._btn_connect)

        self._btn_disconnect = QPushButton("Disconnect")
        self._btn_disconnect.setEnabled(False)
        self._btn_disconnect.setToolTip("Close the serial link to the selected device.")
        self._btn_disconnect.clicked.connect(self._on_disconnect)
        btn_row.addWidget(self._btn_disconnect)

        left_layout.addLayout(btn_row)

        btn_refresh = QPushButton("Scan Ports")
        btn_refresh.setToolTip("Scan serial ports for connected boards and add any new ones.")
        btn_refresh.clicked.connect(self._scan_and_add)
        left_layout.addWidget(btn_refresh)

        left_scroll.setWidget(left)
        splitter.addWidget(left_scroll)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)

        # Remote STOP must stay available without approaching a live transmitter. Never send
        # guessed frames. The app ships no control frames and requires a validated map from the
        # user's own device. Arming requires RF shielding and confirmation on every press. STOP
        # and Idle remain ungated. Operating a jammer outside an authorized, shielded, lawful
        # context is illegal (47 U.S.C. §333).
        self._bj_map: ControlMap = ControlMap()
        self._bj_controller: "BlueJammerController | None" = None
        # One worker keeps requests in button order. Disable Arm while busy and ignore stale
        # results. Join the worker on close.
        self._bj_queue: "_BjCommandQueue | None" = None
        self._bj_op_seq: int = 0
        self._bj_queue_busy: bool = False
        self._bj_panel = QFrame()
        self._bj_panel.setObjectName("card")
        self._bj_panel.setStyleSheet(
            f"QFrame#card{{border:1px solid {C.WARNING};background:rgba(240,136,62,0.09);}}")
        _bj_lay = QVBoxLayout(self._bj_panel)
        _bj_lay.setContentsMargins(12, 10, 12, 10)
        _bj_lbl = QLabel(
            f"<b style='color:{C.WARNING};'>&#9888; BlueJammer-V2 &mdash; remote control</b><br>"
            "Operating an RF jammer is <b>illegal</b> outside an authorized RF-shielded enclosure "
            "(47&nbsp;U.S.C. &sect;333) &mdash; use only on hardware you own, in a lawful, shielded lab. "
            "<b>Remote control is a safety feature:</b> arm and, critically, <b>STOP</b> the device without "
            "standing next to an active transmitter.<br>"
            "The control frames are closed-source, so the app <b>never sends guessed frames</b>: live arming "
            "activates once you <b>load a validated control map captured from your own device</b>, or drive it "
            "via its web UI. <b>STOP/Idle is always available; arming needs the shielded-enclosure confirmation "
            "below.</b> Web UI: <code>http://192.168.1.1</code> (Wi-Fi <code>BlueJ-V2_by_@emensta</code> / "
            "<code>NoConn1337</code>, 5&nbsp;GHz)."
        )
        _bj_lbl.setWordWrap(True)
        _bj_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        _bj_lay.addWidget(_bj_lbl)

        # STOP must always remain available.
        self._bj_stop_btn = QPushButton("■  STOP  (set Idle)")
        self._bj_stop_btn.setStyleSheet(
            f"QPushButton{{background:{C.ERROR};color:#fff;font-weight:700;padding:7px;"
            f"border-radius:4px;}}QPushButton:hover{{background:{C.ERROR_BRIGHT};}}"
        )
        self._bj_stop_btn.clicked.connect(self._bj_stop)
        _bj_lay.addWidget(self._bj_stop_btn)

        # Arming requires confirmation of RF shielding.
        self._bj_attest = QCheckBox(
            "I confirm an authorized, RF-shielded enclosure on hardware I own (enables arming)"
        )
        self._bj_attest.setStyleSheet(f"color:{C.WARNING};")
        self._bj_attest.toggled.connect(self._bj_attest_changed)
        _bj_lay.addWidget(self._bj_attest)

        # Arm-mode buttons (gated by attestation + a per-press confirm + a validated control map)
        _bj_arm_row = QHBoxLayout()
        self._bj_arm_btns: "list[QPushButton]" = []
        for _m in (Mode.BLUETOOTH, Mode.BLE, Mode.WIFI, Mode.RC_DRONE):
            _ab = QPushButton("Arm " + _m.value)
            _ab.setEnabled(False)
            _ab.setToolTip(
                "Scaffolding — inert until you load a control map captured from your own device. "
                "Cyber Controller ships no jammer frames; the controller refuses to send without a validated map."
            )
            _ab.clicked.connect(lambda _checked=False, m=_m: self._bj_set_mode(m))
            self._bj_arm_btns.append(_ab)
            _bj_arm_row.addWidget(_ab)
        _bj_lay.addLayout(_bj_arm_row)

        # Status + map/web controls
        self._bj_status = QLabel(
            "No validated control map loaded — STOP/arm will guide you; the web UI / button / power work meanwhile."
        )
        self._bj_status.setWordWrap(True)
        self._bj_status.setStyleSheet(f"color:{C.TEXT_MUTED};font-size:9pt;")
        _bj_lay.addWidget(self._bj_status)

        _bj_btn_row = QHBoxLayout()
        self._bj_loadmap_btn = QPushButton("Load control map…")
        self._bj_loadmap_btn.clicked.connect(self._bj_load_map)
        _bj_btn_row.addWidget(self._bj_loadmap_btn)
        self._bj_webui_btn = QPushButton("Open control web UI (set Idle to STOP)")
        self._bj_webui_btn.clicked.connect(self._open_bj_webui)
        _bj_btn_row.addWidget(self._bj_webui_btn)
        _bj_lay.addLayout(_bj_btn_row)

        self._bj_panel.setVisible(False)
        right_layout.addWidget(self._bj_panel)
        self._bj_load_map_from_settings()

        # Meshtastic uses a framed stream and cannot accept typed commands.
        _mesh_bus = getattr(self._pool, "bus", None) if self._pool is not None else None
        self._mesh_panel = MeshtasticPanel(self._dm, bus=_mesh_bus)
        self._mesh_panel.setVisible(False)
        right_layout.addWidget(self._mesh_panel)

        self._term_label = QLabel("Serial Terminal")
        self._term_label.setObjectName("card_title")
        self._term_label.setWordWrap(True)
        right_layout.addWidget(self._term_label)

        self._terminal = QTextEdit()
        self._terminal.setReadOnly(True)
        self._terminal.setObjectName("terminal")
        self._terminal.setMinimumHeight(100)
        # Limit scrollback so long sessions cannot exhaust memory.
        self._terminal.document().setMaximumBlockCount(5000)
        right_layout.addWidget(self._terminal, stretch=1)

        # Command input row
        cmd_row = QHBoxLayout()

        self._cmd_palette = QComboBox()
        self._cmd_palette.setEditable(False)
        self._cmd_palette.setMinimumWidth(140)
        self._populate_palette()
        self._cmd_palette.currentIndexChanged.connect(self._on_palette_select)
        cmd_row.addWidget(self._cmd_palette, stretch=1)

        self._cmd_input = QLineEdit()
        self._cmd_input.setPlaceholderText("Type command or select from palette...")
        self._cmd_input.returnPressed.connect(self._on_send)
        cmd_row.addWidget(self._cmd_input, stretch=3)

        self._btn_send = QPushButton("Send")
        self._btn_send.setToolTip("Send the typed command to the selected connected device.")
        self._btn_send.clicked.connect(self._on_send)
        self._btn_send.setEnabled(False)
        cmd_row.addWidget(self._btn_send)

        right_layout.addLayout(cmd_row)
        splitter.addWidget(right)

        # Stretch factors affect resizing only. setSizes controls the initial split.
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([240, 720])
        root.addWidget(splitter)

    def set_ui_mode(self, mode: str) -> None:
        """Simple mode keeps the device list, connection buttons and terminal with
        manual input. Hide the firmware selector and palette. The parser defaults to
        Auto-detect with Marauder as fallback.
        """
        pro = str(mode).lower() != "simple"
        for w in (getattr(self, "_firmware_label", None), getattr(self, "_firmware_combo", None),
                  getattr(self, "_cmd_palette", None)):
            if w is not None:
                w.setVisible(pro)

    def showEvent(self, ev) -> None:  # noqa: N802 (Qt override)
        super().showEvent(ev)
        self._refresh_devices()
        self._timer.start()

    def hideEvent(self, ev) -> None:  # noqa: N802 (Qt override)
        super().hideEvent(ev)
        self._timer.stop()

    def _refresh_devices(self) -> None:
        """Update the list widget from the device manager."""
        selected_port = self._active_port
        self._device_list.clear()
        for dev in self._dm.list_devices():
            item = QListWidgetItem(dev.display_name)
            item.setData(Qt.UserRole, dev.port)
            if dev.connected:
                item.setForeground(QColor(C.SUCCESS))
            else:
                item.setForeground(QColor(C.TEXT_MUTED))
            self._device_list.addItem(item)
            if dev.port == selected_port:
                self._device_list.setCurrentItem(item)
        # QListWidget leaves new items unselected. Connect and Disconnect need an active port,
        # but a refresh must preserve the user's selection.
        if not self._active_port and self._device_list.count():
            first = self._device_list.item(0)
            if first is not None and bool(first.flags() & Qt.ItemIsSelectable):
                self._device_list.setCurrentItem(first)
        # Empty-state guidance (same shape as software_tab's empty-combo entry): a single
        # non-selectable hint row telling the user the next step.
        if self._device_list.count() == 0:
            hint = QListWidgetItem("No devices yet — plug one in and press Scan Ports.")
            hint.setFlags(Qt.NoItemFlags)
            hint.setForeground(QColor(C.TEXT_MUTED))
            self._device_list.addItem(hint)

    def _scan_and_add(self) -> None:
        """Scan ports and register any new devices."""
        for dev in self._dm.scan_ports():
            if not self._dm.get_device(dev.port):
                self._dm.add_device(dev)
        self._refresh_devices()

    def select_port(self, port: str) -> bool:
        """Refresh first to include newly added devices. Selecting a matching row
        triggers _on_device_selected to sync the port, connection, terminal label and
        buttons. Return True on selection.
        """
        if not port:
            return False
        self._refresh_devices()
        for i in range(self._device_list.count()):
            item = self._device_list.item(i)
            if item is not None and item.data(Qt.UserRole) == port:
                self._device_list.setCurrentItem(item)
                return True
        return False

    def _on_device_selected(self, current: QListWidgetItem | None, _prev: QListWidgetItem | None) -> None:
        if current is None:
            return
        port = current.data(Qt.UserRole)
        self._active_port = port
        # Keep _active_conn in lock-step with the selected port so Send + the per-firmware line ending
        # act on the SELECTED device, not whichever was connected last (multi-connect safety).
        self._active_conn = self._dm.get_connection(port)
        dev = self._dm.get_device(port)
        if dev:
            self._term_label.setText(f"Serial Terminal — {dev.display_name}")
            connected = dev.connected
            self._btn_connect.setEnabled(not connected)
            self._btn_disconnect.setEnabled(connected)
            self._btn_send.setEnabled(connected)
            self._sync_firmware_combo_to(dev)  # re-point the global combo at THIS device before judging it
        self._update_health_label()
        self._update_bj_panel()  # also refreshes the caps chips off the newly-selected device
        self._update_telemetry()  # telemetry is device-specific -> refresh on selection too
        self._update_arm_lamp()   # arm state is device-specific too
        self._update_alert_line()
        self._update_snapshot_line()  # airspace snapshot is device-specific too

    def _is_auto_selected(self) -> bool:
        """Auto-detect is always index 0. Check the index because its label changes with
        the detected firmware.
        """
        return self._firmware_combo.currentIndex() == 0

    def _set_auto_detect_label(self, dev) -> None:
        """Name the firmware only when fw_banner confirms it. Otherwise show plain
        Auto-detect because the connection default is a guess. Change only the label at
        index 0 with signals blocked, preserving selection and item data.
        """
        fw = (getattr(dev, "firmware", "") if dev is not None else "") or ""
        banner = (getattr(dev, "fw_banner", "") if dev is not None else "") or ""
        # The banner can contain an unidentified reply. Claim a match only if it names the
        # firmware.
        disp = ""
        if fw and banner.strip():
            from src.core.device_detect import match_firmware
            matched = resolve_protocol_name((match_firmware(banner)[0] or "").strip())
            if matched == fw:
                disp = PROTOCOL_DISPLAY_NAMES.get(fw, "")
        text = f"{_AUTO_DETECT} (detected: {disp})" if disp else _AUTO_DETECT
        if self._firmware_combo.itemText(0) == text:
            return
        blocked = self._firmware_combo.blockSignals(True)
        try:
            self._firmware_combo.setItemText(0, text)
        finally:
            self._firmware_combo.blockSignals(blocked)

    def _sync_firmware_combo_to(self, dev) -> None:
        """Keep the shared firmware selector, device panel and Send button in sync with
        the selected port. Otherwise another port's choice can disable Send or show the
        wrong controls.

        Only firmware_forced pins a choice. Keep Auto-detect for all other devices so a
        probe can replace the connection default. Block signals to avoid saving the
        selection or updating the panel twice. The caller refreshes the panel.
        """
        forced = bool(getattr(dev, "firmware_forced", False))
        fw = getattr(dev, "firmware", "") or ""
        display = PROTOCOL_DISPLAY_NAMES.get(fw) if (forced and fw) else None
        # Target by INDEX (not text): a forced firmware's item if present, else the Auto-detect item (0).
        target_index = self._firmware_combo.findText(display) if (display and self._firmware_combo.findText(display) >= 0) else 0
        if target_index == 0:
            # Landing on Auto-detect: refresh its label to this device's detected firmware (or plain).
            self._set_auto_detect_label(dev)
        if self._firmware_combo.currentIndex() == target_index:
            return
        blocked = self._firmware_combo.blockSignals(True)
        try:
            self._firmware_combo.setCurrentIndex(target_index)
        finally:
            self._firmware_combo.blockSignals(blocked)

    def _on_connect(self) -> None:
        port = self._active_port
        if not port:
            return
        try:
            # Honor the user-configured Default Baud Rate (Settings ▸ Serial). Without this the connect
            # falls back to open_connection's hardcoded 115200, so a device whose serial monitor runs at a
            # non-default baud (e.g. 9600 or 230400) connects at the wrong speed and produces garbled TX/RX.
            baud = load_settings().get("serial", {}).get("default_baud", 115200)
            # The connection hook reads Device.firmware when the port opens. Set it first so
            # stream devices get their backend immediately and routing agrees with the parser.
            dev = self._dm.get_device(port)
            if dev is not None:
                try:
                    self._dm.set_firmware(port, self._selected_protocol().protocol_name)
                except Exception:
                    pass
            conn = self._dm.open_connection(port, baud=baud, owner="devices_tab")
            self._active_conn = conn
            # Preserve the source port for unlock replies. Keep the callback so it can be
            # removed on disconnect even if another tab keeps the connection open.
            def cb(event: str | WithheldLine, p: str = port) -> None:
                if isinstance(event, WithheldLine):
                    self._line_signal.notice_received.emit(p, event.message)
                else:
                    self._line_signal.line_received.emit(p, event)
            getattr(conn, "on_terminal_line", conn.on_line)(cb)
            self._devtab_line_cbs[port] = cb
            # Cross-comm ingestion: parse this device's serial output into the shared target pool so a
            # scan here can auto-route a command to another connected device (AutoRouter). Defaults to
            # the Marauder parser; a per-device firmware selector can refine this later.
            if self._ingestor is not None:
                try:
                    proto = self._selected_protocol()
                    self._ingestor.attach(conn, proto)
                    # Only swap the parser if the handshake identifies a different firmware.
                    self._ingest_proto[port] = proto.protocol_name
                except Exception as exc:
                    self._terminal.append(f"[cross-comm ingest attach failed: {exc}]")
            self._terminal.clear()
            self._terminal.append(f"[Connected to {port}]")
            self._btn_connect.setEnabled(False)
            self._btn_disconnect.setEnabled(True)
            self._btn_send.setEnabled(True)
            self._refresh_devices()
            self._update_bj_panel()
            # Give a boot gate time to appear before probing. Writing at an unlock prompt can
            # consume an attempt or brick the device. Stream and controlmap devices get no probe
            # write.
            if port == self._active_port:
                self._set_probing_label()
            QTimer.singleShot(1500, lambda p=port: self._start_probe(p))
        except Exception as exc:
            self._terminal.append(f"[Error: {exc}]")

    def _on_disconnect(self) -> None:
        port = self._active_port
        if not port:
            return
        # Remove OUR callbacks before releasing the connection. A co-owned connection (e.g. the
        # persistent terminal still holds it) survives close_connection, so a left-behind on_line /
        # ingestor callback would stack a duplicate on the next reconnect and parse every line twice.
        conn = self._dm.get_connection(port)
        if conn is not None:
            cb = self._devtab_line_cbs.pop(port, None)
            if cb is not None:
                remover = getattr(conn, "remove_line_callback", None)
                if callable(remover):
                    try:
                        remover(cb)
                    except Exception:
                        pass
            if self._ingestor is not None:
                self._ingestor.detach(conn)
        self._ingest_proto.pop(port, None)
        self._dm.close_connection(port, owner="devices_tab", clear_gate=True)
        self._active_conn = None
        self._terminal.append(f"[Disconnected from {port}]")
        self._btn_connect.setEnabled(True)
        self._btn_disconnect.setEnabled(False)
        self._btn_send.setEnabled(False)
        if hasattr(self, "_health_label"):
            self._health_label.setText("")
        self._set_auto_detect_label(None)
        self._dms_seen.discard(port)  # re-evaluate afresh if something else is later connected on this port
        self._refresh_devices()
        self._update_bj_panel()

    def _should_probe(self, port: str) -> bool:
        """Guard the connect-time probe. Skip a device that has shown a Dead-Man's-Switch auth gate: the probe
        writes an unsolicited command (handshake.DEFAULT_PROBE_COMMANDS = "help") which, at a DMS unlock
        prompt, could count as a failed attempt and trip the firmware's wipe/brick. Also skip if the link
        closed before the (deferred) probe fired."""
        if port in self._dms_seen:
            return False
        dev = self._dm.get_device(port)
        return bool(dev is not None and dev.connected)

    def _start_probe(self, port: str) -> None:
        """Run the connect-time handshake on a background daemon thread so the UI never blocks on the serial
        round-trip. DeviceManager.probe (src/core/handshake) writes a probe command, reads the reply, and sets
        Device.health / Device.fw_banner in place; the result is then shown on the Qt thread via a signal.
        Best-effort: probe() never raises, and stream/controlmap nodes are marked "no-cli" with no write."""
        if not self._should_probe(port):
            if port == getattr(self, "_active_port", ""):
                self._update_health_label()  # clear the transient "probing…" (e.g. DMS-gated → no probe)
            return
        threading.Thread(target=self._probe_worker, args=(port,), daemon=True).start()

    def _probe_worker(self, port: str) -> None:
        """Background body of the connect-time probe: side-effect-only (populates Device.health/fw_banner via
        DeviceManager.probe), then marshals back to the Qt thread. Kept separate from _start_probe so tests can
        drive it synchronously without a thread."""
        try:
            # The probe straight after a connect. The device manager refuses it unless the person
            # turned on "Identify boards as soon as they connect".
            self._dm.identify(port, origin=Origin.IDENTIFY_ON_CONNECT)
        except Exception:  # noqa: BLE001 - probe is best-effort; a failure just leaves health "unknown"
            pass
        finally:
            self._probe_signal.probe_done.emit(port)

    def _on_probe_done(self, port: str) -> None:
        """On the Qt thread, update the Auto-detect parser after a probe and refresh
        health if this port is visible.
        """
        self._reautodetect_after_probe(port)
        if port == getattr(self, "_active_port", ""):
            self._update_health_label()

    def _reautodetect_after_probe(self, port: str) -> None:
        """In Auto-detect only, route ingest using fw_banner after the handshake. Even
        an unprobed board can have the provisional Marauder value in dev.firmware. Honor
        explicit choices and keep detection failures from disrupting the completion slot
        or connection.
        """
        try:
            if not self._is_auto_selected():
                return
            dev = self._dm.get_device(port)
            if dev is None or not dev.connected:
                return
            if getattr(dev, "firmware_forced", False):
                return  # a manual force (Broadcast/Devices) must not be clobbered by re-autodetect
            banner = (getattr(dev, "fw_banner", "") or "").strip()
            if not banner:
                return
            from src.core.device_detect import match_firmware
            name = resolve_protocol_name((match_firmware(banner)[0] or "").strip())
            if name is None:
                return
            proto = get_protocol(name)
            if proto.protocol_name == self._ingest_proto.get(port):
                return
            # Keep the resolver / broadcast / palette / capabilities in sync (all key off Device.firmware,
            # which _selected_protocol() re-resolves); route through the central setter so the Broadcast
            # panel repopulates too. Not forced (this is auto-detect), then swap the live ingest parser.
            self._dm.set_firmware(port, proto.protocol_name, forced=False)
            if not self._reattach_ingest(port, proto):
                return
            if port == getattr(self, "_active_port", ""):
                self._update_bj_panel()  # -> _apply_line_ending + _update_capabilities off the new firmware
                self._set_auto_detect_label(dev)
                try:
                    self._terminal.append(
                        f"[auto-detected {proto.protocol_name} — cross-comm parser switched]"
                    )
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001 - purely a UX refinement; never disturb the probe-done slot
            log.debug("re-autodetect after probe failed on %s", port, exc_info=True)

    def _reattach_ingest(self, port: str, proto) -> bool:
        """Swap the cross-comm ingest parser for *port* to *proto*. Returns True if the swap happened.

        :meth:`TargetIngestor.attach` is idempotent (it drops the port's prior on_line before adding), so a
        re-attach cleanly replaces the parser without double-parsing.
        """
        if self._ingestor is None:
            return False
        conn = self._dm.get_connection(port)
        if conn is None:
            return False
        try:
            self._ingestor.attach(conn, proto)
        except Exception:  # noqa: BLE001
            log.debug("re-attach ingest failed on %s", port, exc_info=True)
            return False
        self._ingest_proto[port] = proto.protocol_name
        return True

    def _set_probing_label(self) -> None:
        if hasattr(self, "_health_label"):
            self._health_label.setText(
                f"Health: <span style='color:{C.TEXT_MUTED};'>&#9679; probing&hellip;</span>")

    def _update_health_label(self) -> None:
        """Show probe health and the identifying banner only while the selected link is live."""
        if not hasattr(self, "_health_label"):
            return
        port = getattr(self, "_active_port", "")
        dev = self._dm.get_device(port) if port else None
        if dev is None or not dev.connected:
            self._health_label.setText("")
            return
        self._health_label.setText(self._format_health(dev))

    @staticmethod
    def _format_health(dev) -> str:
        """Escape the device's banner for the health label. Alive means a reply,
        no-reply an open but silent link, and unknown an unprobed device. No-cli is
        normal for streams and control maps without a text channel.
        """
        import html
        health = getattr(dev, "health", "unknown") or "unknown"
        # "unknown" = not (yet) probed → show nothing. The transient "probing…" is set explicitly by
        # _set_probing_label while a probe is in flight, so a settled unknown must not linger as "probing…".
        if health == "unknown":
            return ""
        banner = html.escape((getattr(dev, "fw_banner", "") or "").strip())
        styles = {
            "alive": (C.SUCCESS, "alive"),
            "no-reply": (C.ALERT, "no reply"),
            "no-cli": (C.TEXT_MUTED, "no CLI (stream device)"),
        }
        color, text = styles.get(health, (C.TEXT_MUTED, html.escape(health)))
        chip = f"Health: <span style='color:{color};'>&#9679; {text}</span>"
        if banner:
            chip += f" &mdash; <span style='color:{C.TEXT_MUTED};'>{banner}</span>"
        return chip

    def _selected_protocol(self):
        """Honor explicit choices. Seed Auto-detect from USB board type so Flipper uses
        its own parser and CR terminator. ESP32 and unknown boards default to Marauder.
        USB VID alone cannot distinguish Marauder, GhostESP and Bruce.
        """
        if self._is_auto_selected():
            return self._autodetect_protocol()
        return get_protocol_by_display(self._firmware_combo.currentText())

    def _autodetect_protocol(self):
        from src.models.device import BoardType
        port = getattr(self, "_active_port", None)
        dev = self._dm.get_device(port) if port else None
        # A detected firmware takes precedence over the default ESP32 guess.
        name = self._detected_protocol_name(dev)
        if name is not None:
            return get_protocol(name)
        if getattr(dev, "board_type", None) == BoardType.FLIPPER_ZERO:
            return get_protocol("flipper")
        return get_protocol("marauder")

    @staticmethod
    def _detected_protocol_name(dev) -> "str | None":
        """Return the firmware identified by the device ID or banner. Unknown and
        generic matches return None to preserve the Flipper or Marauder default.
        """
        if dev is None:
            return None
        # 1) An explicit detected firmware identifier (match_firmware from scan_ports / handshake).
        name = resolve_protocol_name(getattr(dev, "firmware", "") or "")
        if name is not None:
            return name
        # 2) Otherwise mine an identifying banner captured on probe through the same signature matcher.
        banner = (getattr(dev, "fw_banner", "") or "").strip()
        if banner:
            try:
                from src.core.device_detect import match_firmware
                fw = (match_firmware(banner)[0] or "").strip()
            except Exception:  # noqa: BLE001
                fw = ""
            return resolve_protocol_name(fw)
        return None

    def _persist_firmware(self) -> None:
        """Re-persist the firmware selection onto the active Device when it's connected, so a post-connect
        firmware change keeps the resolver + broadcast (which key off Device.firmware) in sync."""
        port = getattr(self, "_active_port", None)
        if not port:
            return
        dev = self._dm.get_device(port)
        if dev is not None and dev.connected:
            try:
                fw = self._selected_protocol().protocol_name
            except Exception:
                return
            # Route through the central setter so the Broadcast panel (and anything on on_device_changed)
            # stays in sync. An explicit (non-Auto) pick is a manual FORCE that re-autodetect must honour.
            forced = not self._is_auto_selected()
            self._dm.set_firmware(port, fw, forced=forced)

    def _open_bj_webui(self) -> None:
        import webbrowser
        webbrowser.open("http://192.168.1.1")

    def _update_bj_panel(self) -> None:
        """Show the BlueJammer control/STOP panel only when a BlueJammer is the active firmware, and
        disable the inert serial-send affordances (the stock firmware has no serial command channel)."""
        try:
            is_bj = self._selected_protocol().protocol_name == "bluejammer"
        except Exception:  # noqa: BLE001
            is_bj = False
        self._bj_panel.setVisible(is_bj)
        self._cmd_input.setEnabled(not is_bj)
        self._cmd_palette.setEnabled(not is_bj)
        # No serial command channel for BlueJammer -> Send can't do anything; otherwise governed by the
        # connection state (mirror the Disconnect button).
        self._btn_send.setEnabled(False if is_bj else self._btn_disconnect.isEnabled())
        self._apply_line_ending()
        self._update_capabilities()
        self._update_mesh_panel()

    def _update_mesh_panel(self) -> None:
        """Show the panel only for an active Meshtastic device. Its stream has no text
        command channel, so disable terminal Send and use the panel's text box.
        """
        try:
            is_mesh = self._selected_protocol().protocol_name == "meshtastic"
        except Exception:  # noqa: BLE001
            is_mesh = False
        self._mesh_panel.setVisible(is_mesh)
        if is_mesh:
            self._mesh_panel.set_port(getattr(self, "_active_port", "") or "")
            self._cmd_input.setEnabled(False)
            self._cmd_palette.setEnabled(False)
            self._btn_send.setEnabled(False)

    def _update_capabilities(self) -> None:
        """Show the active node's capability tokens (its 'node' role) as a chip line. Prefers a
        connected device's RUNTIME-reported caps (a LxveOS status/info line updates them live) over
        the firmware's static map. Cheap per line: re-renders only when the caps set changes."""
        if not hasattr(self, "_caps_label"):
            return
        caps = self._current_capabilities()
        key = tuple(caps)
        if key == getattr(self, "_last_caps_key", None):
            return
        self._last_caps_key = key
        self._caps_label.setText(self._caps_chip_html(caps))

    def _current_capabilities(self) -> list:
        """Sorted capability tokens for the active node: the connected device's runtime capabilities
        when it reported any (device_info), else the selected firmware's static capability map."""
        port = getattr(self, "_active_port", "")
        dev = self._dm.get_device(port) if port else None
        runtime = getattr(dev, "runtime_capabilities", None) if dev is not None else None
        if runtime:
            return sorted(runtime)
        try:
            return sorted(getattr(self._selected_protocol(), "capabilities", frozenset()))
        except Exception:  # noqa: BLE001
            return []

    @staticmethod
    def _caps_chip_html(caps: list) -> str:
        """Show named capabilities in uppercase. Display unfamiliar capN bits as muted
        'unknown cap N' so new firmware capabilities remain visible.
        """
        if not caps:
            return ""
        chips = []
        for c in caps:
            if c.startswith("cap") and c[3:].isdigit():
                chips.append(f'<span style="color:{C.TEXT_DIM};font-style:italic;">'
                             f'unknown cap {html.escape(c[3:])}</span>')
            else:
                chips.append(html.escape(c.upper()))
        return "Capabilities: " + "  ·  ".join(chips)

    def _update_telemetry(self) -> None:
        """Connected device's live telemetry (LxveOS ops/heap/identity from a device_info) as a
        read-only line under the caps chips. Blank if it reported none. Cheap per line: re-renders
        only when the rendered line changes."""
        if not hasattr(self, "_telemetry_label"):
            return
        port = getattr(self, "_active_port", "")
        dev = self._dm.get_device(port) if port else None
        telem = getattr(dev, "telemetry", None) if dev is not None else None
        line = self._telemetry_line(telem or {})
        if line == getattr(self, "_last_telemetry_text", None):
            return
        self._last_telemetry_text = line
        self._telemetry_label.setText(line)

    @staticmethod
    def _telemetry_line(t: dict) -> str:
        """One compact line from a device_info telemetry dict. Only the present keys render, so both
        the rich status line and the smaller info block render cleanly."""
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
                         f"{ops.get('attachable_unavailable', 0)} (ready/planned/attachable+unavailable)")
        heap = t.get("heap")
        if isinstance(heap, int):
            parts.append(f"heap {heap // 1024} KB")
        return "  ·  ".join(parts)

    def _update_arm_lamp(self) -> None:
        """Connected device's offensive-TX arm state as a prominent ARM/SAFE lamp. Prefers an explicit
        ``arm_state`` (LxveOS ``arm``/``disarm``); falls back to a ``status`` line's ``tx=`` field so the
        lamp lights up on a plain status even before any arm transition. Blank until a firmware reports
        either. Cheap per line: re-renders only when the shown state changes."""
        if not hasattr(self, "_arm_label"):
            return
        port = getattr(self, "_active_port", "")
        dev = self._dm.get_device(port) if port else None
        state = getattr(dev, "arm_state", "") if dev is not None else ""
        if not state and dev is not None:
            # Use the status field only until an explicit arm event arrives.
            tx = getattr(dev, "telemetry", {}).get("tx")
            if tx is True:
                state = "armed"
            elif tx is False:
                state = "safe"
        if state == getattr(self, "_last_arm_state", None):
            return
        self._last_arm_state = state
        text, color = self._arm_lamp_render(state)
        self._arm_label.setText(text)
        self._arm_label.setStyleSheet(f"color:{color};font-size:9pt;font-weight:bold;")

    @staticmethod
    def _arm_lamp_render(state: str) -> "tuple[str, str]":
        """Return (label, color) from arm_lamp. Sharing the table keeps Operate
        independent of this module. Tests call this static method directly.
        """
        return arm_lamp_render(state)

    def _update_alert_line(self) -> None:
        """Connected device's most-recent detector/watchlist alert as a one-line warning under the arm
        lamp, with a session count. Blank until a detector fires. Cheap per line: re-renders only when
        the shown text changes (the count bumps on every alert, so a repeat still refreshes)."""
        if not hasattr(self, "_alert_label"):
            return
        port = getattr(self, "_active_port", "")
        dev = self._dm.get_device(port) if port else None
        count = getattr(dev, "alert_count", 0) if dev is not None else 0
        alert = getattr(dev, "last_alert", {}) if dev is not None else {}
        line = self._alert_line(count, alert)
        if line == getattr(self, "_last_alert_line", None):
            return
        self._last_alert_line = line
        self._alert_label.setText(line)

    _ALERT_FIELDS = ("ssid", "name", "bssid", "mac", "addr", "vendor", "band", "grade", "count", "rssi")

    @classmethod
    def _alert_line(cls, count: int, alert: dict) -> str:
        """One warning line from an alert's data: '⚠ alert #N: <kind> — k=v k=v'. Blank when nothing has
        fired. Only fields the alert actually carried render, so every detector kind formats cleanly."""
        if not count or not isinstance(alert, dict) or not alert:
            return ""
        kind = alert.get("kind", "?")
        extras = [f"{k}={alert[k]}" for k in cls._ALERT_FIELDS if alert.get(k) not in (None, "")]
        detail = "  ".join(extras[:4])
        return f"⚠ alert #{count}: {kind}" + (f" — {detail}" if detail else "")

    def _update_snapshot_line(self) -> None:
        """Connected device's latest airspace snapshot as a tile below the alert line. Blank until
        an `airspace` summary lands. Re-renders only when the shown text changes."""
        if not hasattr(self, "_snapshot_label"):
            return
        port = getattr(self, "_active_port", "")
        dev = self._dm.get_device(port) if port else None
        snap = getattr(dev, "last_snapshot", {}) if dev is not None else {}
        line = self._snapshot_line(snap)
        if line == getattr(self, "_last_snapshot_line", None):
            return
        self._last_snapshot_line = line
        self._snapshot_label.setText(line)

    _SNAPSHOT_FIELDS = (("aps", "APs"), ("open", "open"), ("wps", "WPS"), ("bles", "BLE"),
                        ("trackers", "trackers"), ("stas", "clients"), ("alerts", "alerts"))

    @classmethod
    def _snapshot_line(cls, snap: dict) -> str:
        """One line from a snapshot: 'airspace: APs 14 · open 3 · ...'. Blank when empty; only
        fields the snapshot carried render, so a partial summary still formats."""
        if not isinstance(snap, dict) or not snap:
            return ""
        parts = [f"{label} {snap[key]}" for key, label in cls._SNAPSHOT_FIELDS
                 if snap.get(key) not in (None, "")]
        return "airspace: " + "  ·  ".join(parts) if parts else ""

    def _apply_line_ending(self) -> None:
        """Apply the selected firmware's command terminator to the live connection (Flipper needs CR; most
        firmwares use LF). Called whenever the firmware selection or connection changes."""
        conn = getattr(self, "_active_conn", None)
        if conn is None:
            return
        try:
            conn.line_ending = getattr(self._selected_protocol(), "line_ending", "\n")
        except Exception:  # noqa: BLE001
            conn.line_ending = "\n"

    def _bj_build_controller(self) -> None:
        """(Re)build the controller from the current control map over the web-UI (HTTP) transport — the
        control surface reachable over the device's AP. Fail-safe: with an empty/unvalidated map the
        controller refuses to send (ControlUnavailable). The inter-board UART path is supported by the
        framework for advanced wired setups but is not auto-bound here (it is a separate physical wire)."""
        transport = HttpTransport(self._bj_http_request)
        self._bj_controller = BlueJammerController(transport, self._bj_map, on_event=self._bj_on_event)

    @staticmethod
    def _bj_http_request(method: str, url: str, body) -> int:
        """Generic HTTP delivery to the device's own web UI (endpoints come from the user's control map;
        nothing jammer-specific is shipped). Returns the HTTP status.

        Fail-safe: a transport failure (device unreachable / joined the wrong network / timeout) is
        translated to ``ControlUnavailable`` — the same contract ``HttpTransport.send`` uses for a
        non-2xx status. Letting a raw ``URLError``/``OSError`` escape here would propagate out of the
        Qt clicked-slot (``_bj_stop`` / ``_bj_set_mode``); with no ``sys.excepthook`` installed PyQt
        aborts the whole app, so the safety STOP button would crash instead of showing the
        'cut power / press the device button / set Idle in the web UI' guidance."""
        import urllib.error
        import urllib.request

        data = body.encode() if isinstance(body, str) else body
        req = urllib.request.Request(url, data=data, method=method)  # noqa: S310 - user-supplied LAN endpoint
        try:
            with urllib.request.urlopen(req, timeout=4) as resp:  # noqa: S310
                return int(getattr(resp, "status", 200) or 200)
        except urllib.error.HTTPError as exc:
            # Preserve HTTP errors so the transport distinguishes a rejected request from an
            # unreachable device.
            return int(getattr(exc, "code", 0) or 0)
        except OSError as exc:  # URLError (unreachable/DNS), socket.timeout (TimeoutError), ConnectionError, ...
            raise ControlUnavailable(f"device web UI unreachable at {url} ({exc})") from exc

    def _bj_on_event(self, kind: str, mode: "Mode", transport: str) -> None:
        self._bj_said.emit(f"[BlueJammer {kind}: {mode.value} via {transport}]")

    def _bj_show(self, text: str) -> None:
        self._terminal.append(text)

    def _bj_ensure_queue(self) -> "_BjCommandQueue":
        """Lazily create + start the single serializing worker (see :class:`_BjCommandQueue`)."""
        q = self._bj_queue
        if q is None:
            q = _BjCommandQueue()
            q.done.connect(self._bj_on_result)            # queued (cross-thread) -> GUI thread
            q.busy_changed.connect(self._bj_on_queue_busy)
            self._bj_queue = q
            q.start()
        return q

    def _bj_enqueue(self, kind: str, action, pending_text: str) -> None:
        """Enqueue an arm/STOP op onto the serializing worker. Shows *pending_text* immediately (the
        blocking HTTP call runs off the GUI thread); the op is tagged with a monotonic id so only the
        newest op's result may later overwrite the label."""
        self._bj_ensure_queue()
        self._bj_op_seq += 1
        self._bj_status.setText(pending_text)
        assert self._bj_queue is not None  # just ensured
        self._bj_queue.enqueue(self._bj_op_seq, kind, action)

    def _bj_on_result(self, op_id: int, text: str) -> None:
        """Show an op's result ONLY if it is still the newest enqueued op — a superseded op (e.g. an
        Arm that a later STOP overtook and purged) must not overwrite the label with a stale status."""
        if op_id == self._bj_op_seq:
            self._bj_status.setText(text)

    def _bj_on_queue_busy(self, busy: bool) -> None:
        """Disable Arm while any op is queued/running (STOP stays dispatchable); re-enable on drain."""
        self._bj_queue_busy = busy
        self._bj_refresh_arm_enabled()

    def _bj_stop(self) -> None:
        """STOP (set Idle) — the always-available safety action; never gated."""
        if self._bj_controller is None:
            self._bj_build_controller()
        controller = self._bj_controller
        if controller is None:  # _bj_build_controller always assigns; defensive narrowing
            return

        def act() -> str:
            try:
                controller.stop()
                return "STOP sent — Idle (emission halted)."
            except ControlUnavailable as exc:
                return (f"In-app STOP unavailable ({exc})  →  cut power / press the device button / "
                        "set Idle in the web UI.")

        self._bj_enqueue("stop", act, "STOP…  (sending to the device web UI)")

    def _bj_set_mode(self, mode: "Mode") -> None:
        """Arm a jamming mode — gated by the RF-shielded attestation + a per-press confirm + a validated map."""
        if not self._bj_attest.isChecked():
            self._bj_status.setText("Arming requires the RF-shielded-enclosure confirmation above.")
            return
        reply = QMessageBox.warning(
            self,
            "Confirm arm — illegal outside an authorized RF-shielded lab",
            f"Arm BlueJammer in {mode.value} mode?\n\nOperating an RF jammer is illegal outside an authorized, "
            f"RF-shielded enclosure (47 U.S.C. §333), on hardware you own. STOP is always available.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        if self._bj_controller is None:
            self._bj_build_controller()
        controller = self._bj_controller
        if controller is None:  # _bj_build_controller always assigns; defensive narrowing
            return

        def act() -> str:
            try:
                controller.set_mode(mode, confirm_unsafe=True)
                return f"Armed: {mode.value}."
            except ControlUnavailable as exc:
                return (f"Arm unavailable ({exc})  Load a validated control map captured from your device, "
                        "or use the web UI.")
            except PermissionError as exc:
                return str(exc)

        self._bj_enqueue("arm", act, f"Arming {mode.value}…")

    def shutdown(self, wait_ms: int = 5000) -> None:
        """MainWindow.closeEvent discards queued work and waits up to wait_ms for the
        active worker. A DNS lookup can outlast urlopen's four-second socket timeout.
        Keep a running worker in the module set because destroying its unparented
        QThread aborts the app. Allow for the C++ object already being gone.
        """
        q = self._bj_queue
        if q is None:
            return
        q.request_stop()
        try:
            if q.isRunning() and not q.wait(wait_ms) and q.isRunning():
                _BJ_KEEPALIVE_WORKERS.add(q)  # Keep the blocked worker alive.
        except RuntimeError:  # C++ side already gone
            pass

    def _bj_attest_changed(self, on: bool) -> None:  # noqa: ARG002 — state read in _bj_refresh_arm_enabled
        self._bj_refresh_arm_enabled()

    def _bj_refresh_arm_enabled(self) -> None:
        """Arm is enabled only when the RF-shielded attestation is checked AND no control op is pending
        (a queued/running arm or STOP). STOP is never gated here — it must stay dispatchable."""
        on = self._bj_attest.isChecked() and not self._bj_queue_busy
        for b in self._bj_arm_btns:
            b.setEnabled(on)

    def _bj_load_map(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Load BlueJammer control map (JSON)", "", "JSON (*.json);;All files (*)"
        )
        if not path:
            return
        try:
            self._bj_map = self._bj_parse_map_file(path)
        except Exception as exc:  # noqa: BLE001
            self._bj_status.setText(f"Could not load control map: {exc}")
            return
        self._bj_build_controller()
        self._bj_status.setText(self._bj_map_summary())
        try:
            s = load_settings()
            s.setdefault("bluejammer", {})["control_map_path"] = path
            save_settings(s)
        except Exception:  # noqa: BLE001
            pass

    def _bj_load_map_from_settings(self) -> None:
        try:
            path = (load_settings().get("bluejammer") or {}).get("control_map_path")
        except Exception:  # noqa: BLE001
            path = None
        if not path or not os.path.exists(path):
            return
        try:
            self._bj_map = self._bj_parse_map_file(path)
            self._bj_build_controller()
            self._bj_status.setText(self._bj_map_summary())
        except Exception:  # noqa: BLE001
            pass

    def _bj_map_summary(self) -> str:
        kinds = []
        if self._bj_map.uart_frames:
            kinds.append(f"{len(self._bj_map.uart_frames)} UART")
        if self._bj_map.http_calls:
            kinds.append(f"{len(self._bj_map.http_calls)} web-UI")
        if not self._bj_map.validated:
            return "Control map loaded but not marked validated — it will not send."
        return "Control map loaded (" + (", ".join(kinds) or "empty") + ") — full remote control active."

    @staticmethod
    def _bj_parse_map_file(path: str) -> ControlMap:
        """Parse a USER-SUPPLIED control map JSON (frames/endpoints captured from their own device; none are
        shipped with the app). Schema::

            {"validated": true,
             "uart_frames": {"Idle": "<hex>", "WiFi": "<hex>"},
             "http_calls":  {"Idle": ["POST", "/mode", "idle"]}}
        """
        import json

        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)

        def _mode(key: str) -> "Mode":
            try:
                return Mode(key)
            except ValueError:
                return Mode[key]

        uart = {
            _mode(k): (bytes.fromhex(v) if isinstance(v, str) else bytes(v))
            for k, v in (data.get("uart_frames") or {}).items()
        }
        http = {
            _mode(k): (v[0], v[1], v[2] if len(v) > 2 else None)
            for k, v in (data.get("http_calls") or {}).items()
        }
        # An unmarked map is untrusted. Guessed frames can leave STOP ineffective, so require
        # explicit validation.
        return ControlMap(uart_frames=uart, http_calls=http, validated=bool(data.get("validated", False)))

    def _command_info(self, cmd: str):
        """Return the CommandInfo for *cmd* from the selected protocol, if any."""
        for ci in self._selected_protocol().cached_commands():
            if ci.name == cmd:
                return ci
        return None

    # The <...> placeholder primitives live in src.core.placeholders so the Operate console
    # (op_spec.op_command) resolves a templated verb to the byte-identical string this terminal
    # sends. These stay as thin delegators to keep the call sites (and their tests) unchanged.
    _placeholder_tokens = staticmethod(placeholder_tokens)
    _sanitize_arg = staticmethod(sanitize_arg)
    _substitute_tokens = staticmethod(substitute_tokens)

    def _resolve_placeholders(self, cmd: str, ci) -> "str | None":
        """If *cmd* has <...> placeholders, prompt a small form (one field per occurrence) and return the
        filled command. Returns *cmd* unchanged when there are no placeholders, or None if the user cancels
        or leaves a field blank. Labels come from ci.args when its count matches; else the token name."""
        tokens = self._placeholder_tokens(cmd)
        if not tokens:
            return cmd
        labels = [a.strip() for a in (ci.args.split(",") if ci and getattr(ci, "args", "") else [])]
        use_labels = labels if len(labels) == len(tokens) else None
        from PyQt5.QtWidgets import (
            QDialog,
            QDialogButtonBox,
            QFormLayout,
            QLabel,
            QLineEdit,
            QVBoxLayout,
        )
        dlg = QDialog(self)
        dlg.setWindowTitle("Command parameters")
        outer = QVBoxLayout(dlg)
        head = QLabel(((ci.description + "\n\n") if ci and getattr(ci, "description", "") else "") + cmd)
        head.setWordWrap(True)
        outer.addWidget(head)
        form = QFormLayout()
        edits: "list[QLineEdit]" = []
        for i, tok in enumerate(tokens):
            edit = QLineEdit()
            edit.setPlaceholderText("<" + tok + ">")
            form.addRow((use_labels[i] if use_labels else tok) + ":", edit)
            edits.append(edit)
        outer.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        outer.addWidget(buttons)
        if edits:
            edits[0].setFocus()
        if dlg.exec_() != QDialog.Accepted:
            self._terminal.append(f"[cancelled: {cmd}]")
            return None
        values = [self._sanitize_arg(e.text()) for e in edits]
        if any(v == "" for v in values):
            self._terminal.append("[cancelled: a parameter was left blank]")
            return None
        return self._substitute_tokens(cmd, values)

    def _on_send(self) -> None:
        cmd = self._cmd_input.text().strip()
        if not cmd or not self._active_conn:
            return
        # Capture the CommandInfo BEFORE substitution (its match is on the templated name with <...> tokens),
        # then prompt for any placeholder args so we never send a literal "<ch>"/"<idx>" over the wire.
        ci = self._command_info(cmd)
        resolved = self._resolve_placeholders(cmd, ci)
        if resolved is None:
            return
        cmd = resolved
        # Read the warning settings on every send. Use the stricter classification from the
        # device and the firmware selector because the device record may lack a firmware.
        # Warnings allow confirmation and can be suppressed.
        settings = load_settings()
        danger = safety.worst_of(
            safety.device_danger(cmd, self._dm.get_device(self._active_port)),
            safety.command_danger(cmd, self._selected_protocol().protocol_name),
        )
        if safety.should_confirm(danger, settings):
            from PyQt5.QtWidgets import QMessageBox
            reply = QMessageBox.warning(
                self,
                "Confirm dangerous command",
                safety.lab_only_warning_text(cmd, danger),
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                self._terminal.append(f"[cancelled: {cmd}]")
                return
        try:
            # The selector may still show another port's firmware after switching devices. Use
            # the selected device's stored terminator for this write.
            try:
                from src.protocols import line_ending_for
                _dev = self._dm.get_device(self._active_port)
                _fw = (getattr(_dev, "firmware", "") or "").strip()
                if _fw:
                    self._active_conn.line_ending = line_ending_for(_fw)
            except Exception:
                pass
            # The port's parser is told before the write: the board's echo can be read before
            # the write returns. A write that fails takes the note back.
            take_back = None
            if self._ingestor is not None:
                try:
                    take_back = self._ingestor.note_command_writing(self._active_port, cmd)
                except Exception:  # noqa: BLE001 — scan-state bookkeeping must never fail a send
                    pass
            try:
                self._active_conn.write(cmd)
            except Exception:
                if take_back is not None:
                    take_back()
                raise
            # Terminal writes bypass the hub. Apply the same scan reset here so a clear or
            # reboot cannot leave stale row numbers pointing to a different network.
            if self._ingestor is not None:
                try:
                    self._ingestor.note_command_sent(self._active_port, cmd)
                except Exception:  # noqa: BLE001 — scan-state bookkeeping must never fail a send
                    pass
            if self._recorder is not None:
                self._recorder.record_command(cmd)
            self._terminal.append(f"> {cmd}")
            # The persistent terminal receives commands through the activity bus. Logging
            # failures must not break a send.
            try:
                from src.core.activity_log import activity_log
                activity_log().emit_line("cmd", f"[{self._active_port}] > {cmd}")
            except Exception:  # noqa: BLE001
                pass
            self._cmd_input.clear()
        except Exception as exc:
            self._terminal.append(f"[Send error: {exc}]")

    def _on_notice_received(self, port: str, message: str) -> None:
        self._terminal.append(f'<span style="color:#d29922;">{escaped(message)}</span>')

    def _on_line_received(self, port: str, line: str) -> None:
        # Only the port that issued the unlock prompt may receive the password. Replying on the
        # selected port can leak it to another device and exhaust the original board's attempts,
        # risking a wipe.
        if self._dms_auth is not None:
            conn = self._dm.get_connection(port)
            if conn is not None:
                # Guard the auth write: this runs inside a modal event loop, so a board unplugged
                # mid-dialog would otherwise raise RuntimeError/ValueError uncaught out of this queued
                # slot (PyQt aborts the app with no excepthook). A failed auth write is non-fatal.
                def _guarded_write(pw: str, c=conn) -> None:
                    try:
                        c.write(pw)
                    except Exception:  # noqa: BLE001 — an auth write must never abort the serial slot
                        log.exception("DMS auth serial write failed")
                if self._dms_auth.check_line(line, _guarded_write):
                    # Suppress further probes on this port to protect the unlock attempts.
                    self._dms_seen.add(port)
        # Untrusted device bytes: QTextEdit.append() renders rich text when the line begins with markup
        # (mightBeRichText), so escape it -- otherwise a board emitting <b>/<img>/<span> spoofs the
        # terminal (command-echo/output injection on a security tool).
        self._terminal.append(html.escape(line))
        # The persistent terminal already renders ports it owns. Forward only other ports to
        # avoid duplicate lines. The subscriber escapes device text and logging must not
        # interrupt reception.
        try:
            if not self._pterm_owns_port(port):
                from src.core.activity_log import activity_log
                activity_log().emit_line(port, line)
        except Exception:  # noqa: BLE001 — echoing must never break serial ingestion
            pass
        # The ingestor updates the device before this slot runs. Refresh its indicators on each
        # line so alerts and arm changes appear between polls.
        if port == getattr(self, "_active_port", ""):
            self._update_capabilities()
            self._update_telemetry()
            self._update_arm_lamp()
            self._update_alert_line()
            self._update_snapshot_line()

    def _populate_palette(self) -> None:
        self._cmd_palette.addItem("-- Command Palette --")
        for proto in _ALL_PROTOCOLS:
            for ci in proto.cached_commands():
                label = f"[{proto.protocol_name}] {ci.category}: {ci.name}"
                self._cmd_palette.addItem(label, ci.name)

    def _on_palette_select(self, idx: int) -> None:
        if idx <= 0:
            return
        cmd = self._cmd_palette.itemData(idx)
        if cmd:
            self._cmd_input.setText(cmd)
        self._cmd_palette.setCurrentIndex(0)
