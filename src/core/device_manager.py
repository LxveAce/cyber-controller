"""Registry and shared connections for serial devices."""

from __future__ import annotations

import copy
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

import serial.tools.list_ports
from serial.tools.list_ports_common import ListPortInfo

from src.core.deadman_auth import GateWatch
from src.core.drivers import driver_for
from src.core.serial_handler import SerialConnection
from src.models.device import BoardType, Device

log = logging.getLogger(__name__)

DeviceCallback = Callable[[Device], None]

#: How long after a port opens a Dead Man's Switch prompt is given to show before the connect
#: probe may write. A board prints the prompt as it boots or as the host attaches.
GATE_SETTLE_SECONDS = 1.5


class SendRefused(Exception):
    """Nothing was written to the device. The message says why in plain words."""


class PortGated(SendRefused):
    """The board is waiting at its Dead Man's Switch prompt. Only an unlock may be written."""

    def __init__(self, port: str) -> None:
        super().__init__(
            f"{port} is waiting at its Dead Man's Switch prompt. Nothing was sent. "
            "Unlock the board first.")


@dataclass
class _Gate:
    """The gate watch for one live connection and when that connection opened."""

    conn: Any
    watch: GateWatch
    opened_at: float


def _guess_board_type(info: ListPortInfo) -> BoardType:
    """Heuristic board-type guess from USB VID/PID and description."""
    vid = info.vid or 0
    desc = (info.description or "").lower()
    # Espressif VID
    if vid == 0x303A:
        if "s3" in desc:
            return BoardType.ESP32_S3
        if "s2" in desc:
            return BoardType.ESP32_S2
        if "c3" in desc:
            return BoardType.ESP32_C3
        return BoardType.ESP32
    # Silicon Labs CP210x (classic ESP32 / ESP8266 devkits)
    if vid == 0x10C4:
        return BoardType.ESP32
    # FTDI and CH340 are common on ESP32 boards.
    if vid in (0x0403, 0x1A86):
        return BoardType.ESP32
    # Flipper Zero
    if vid == 0x0483 and "flipper" in desc:
        return BoardType.FLIPPER_ZERO
    return BoardType.UNKNOWN


class DeviceManager:
    """Manage serial devices and their shared connections. Devices can be registered
    manually. :class:`HotPlugMonitor` polls USB ports every *poll_interval* seconds and
    reports arrivals and removals.
    """

    def __init__(self) -> None:
        self._devices: dict[str, Device] = {}  # keyed by port
        self._connections: dict[str, SerialConnection] = {}
        self._conn_owners: dict[str, set[str]] = {}  # port -> UI owners sharing the connection
        self._lock = threading.Lock()
        # Serialize opens per port. Otherwise two callers can create connections and leak the
        # first one. Other ports can open independently.
        self._build_locks: dict[str, threading.Lock] = {}
        self._probe_tokens: dict[str, object] = {}
        # port -> gate watch for the serial connection this manager opened. A link injected through
        # attach_connection is not a serial port and is not watched.
        self._gates: dict[str, _Gate] = {}

        self._callback_lock = threading.Lock()
        self._on_connected: list[DeviceCallback] = []
        self._on_disconnected: list[DeviceCallback] = []
        # The hub needs (port, conn) for both serial ports and injected links so scans reach the
        # shared pool regardless of who opened the connection.
        self._on_conn_opened: list = []
        # Firmware and forced-state changes update the Broadcast panel without polling.
        self._on_changed: list[DeviceCallback] = []
        # Fired with (port, command) after send_text wrote a command.
        self._on_command_sent: list = []

        self._hotplug: HotPlugMonitor | None = None

    def on_device_connected(self, cb: DeviceCallback) -> None:
        with self._callback_lock:
            self._on_connected.append(cb)

    def remove_device_connected_callback(self, cb: DeviceCallback) -> None:
        self._remove_callback(self._on_connected, cb)

    def on_device_disconnected(self, cb: DeviceCallback) -> None:
        with self._callback_lock:
            self._on_disconnected.append(cb)

    def remove_device_disconnected_callback(self, cb: DeviceCallback) -> None:
        self._remove_callback(self._on_disconnected, cb)

    def on_connection_opened(self, cb) -> None:
        """Call ``cb(port, conn)`` for a newly opened or attached connection so the hub
        can attach its TargetIngestor to every live port.
        """
        with self._callback_lock:
            self._on_conn_opened.append(cb)

    def remove_connection_opened_callback(self, cb) -> None:
        self._remove_callback(self._on_conn_opened, cb)

    def on_device_changed(self, cb: DeviceCallback) -> None:
        """Call ``cb(device)`` when :meth:`set_firmware` changes the firmware or forced
        flag so Broadcast can refresh without polling.
        """
        with self._callback_lock:
            self._on_changed.append(cb)

    def remove_device_changed_callback(self, cb: DeviceCallback) -> None:
        self._remove_callback(self._on_changed, cb)

    def on_command_sent(self, cb) -> None:
        """Register ``cb(port, command)`` fired after :meth:`send_text` wrote a command. The
        cross-comm hub uses this to keep each port's scan state in step with what was sent."""
        with self._callback_lock:
            self._on_command_sent.append(cb)

    def remove_command_sent_callback(self, cb) -> None:
        self._remove_callback(self._on_command_sent, cb)

    def _remove_callback(self, callbacks: list, cb) -> None:
        """Remove one exact registration without disturbing another consumer."""
        with self._callback_lock:
            for index, current in enumerate(callbacks):
                if current is cb:
                    del callbacks[index]
                    break

    def _callback_snapshot(self, callbacks: list) -> tuple:
        with self._callback_lock:
            return tuple(callbacks)

    def add_device(self, device: Device) -> None:
        """Add or update a device in the registry."""
        with self._lock:
            if self._devices.get(device.port) is not device:
                self._probe_tokens.pop(device.port, None)
            self._devices[device.port] = device
        log.info("Device added: %s", device.display_name)

    def remove_device(self, port: str) -> Device | None:
        """Remove a device by port, closing its connection if open."""
        with self._lock:
            self._probe_tokens.pop(port, None)
            device = self._devices.pop(port, None)
            conn = self._connections.pop(port, None)
            self._gates.pop(port, None)
            self._conn_owners.pop(port, None)  # a physical removal drops all owners
        if conn:
            conn.disconnect()
        if device:
            log.info("Device removed: %s", device.display_name)
        return device

    def get_device(self, port: str) -> Device | None:
        with self._lock:
            return self._devices.get(port)

    def list_devices(self) -> list[Device]:
        """Return a snapshot of all registered devices."""
        with self._lock:
            return list(self._devices.values())

    def list_connected(self) -> list[Device]:
        with self._lock:
            return [d for d in self._devices.values() if d.connected]

    def set_firmware(self, port: str, firmware: str, *, forced: bool = False) -> bool:
        """The single authoritative way to set a device's firmware. Updates ``Device.firmware`` + the
        ``firmware_forced`` flag and fires :meth:`on_device_changed`. ``forced=True`` marks a manual
        user choice (Broadcast/Devices) that re-autodetect must not clobber. Returns True if a device
        exists at *port*. Centralizes what used to be set in three scattered places, so the Devices tab,
        Broadcast panel and the terminal all stay in sync from one call + one notification."""
        with self._lock:
            dev = self._devices.get(port)
            if dev is None:
                return False
            changed = dev.firmware != firmware or dev.firmware_forced != forced
            if changed:
                self._probe_tokens.pop(port, None)
            dev.firmware = firmware
            dev.firmware_forced = forced
        if changed:
            self._fire_changed(dev)
        return True

    def set_detected_chip(self, port: str, chip: str) -> Device:
        """Cache the chip id read by esptool and return the Device, registering one if
        needed. Notify :meth:`on_device_changed`. Flash and Devices prefer this id
        because a shared USB bridge can hide the ESP32 type. Pass ``chip=""`` to clear
        it.
        """
        chip = chip or ""
        with self._lock:
            dev = self._devices.get(port)
            if dev is None:
                dev = Device(port=port)
                self._devices[port] = dev
            changed = dev.detected_chip != chip
            dev.detected_chip = chip
        if changed:
            self._fire_changed(dev)
        return dev

    @staticmethod
    def _warn_baud_mismatch(port: str, existing: SerialConnection, requested_baud: int) -> None:
        """Log a baud mismatch because a shared connection keeps its speed. Unreadable
        GPS data can otherwise look like no fix and leave drive records untagged.
        """
        existing_baud = getattr(existing, "baud", None)
        if existing_baud is not None and requested_baud and existing_baud != requested_baud:
            log.warning(
                "Port %s is already open at %d baud; requested %d ignored (shared connection). Close the "
                "other user of this port first if this device needs a different baud.",
                port, existing_baud, requested_baud,
            )

    def open_connection(self, port: str, baud: int = 115200, owner: str | None = None) -> SerialConnection:
        """Open or reuse the SerialConnection on *port*. Give each panel an *owner* tag
        so only the last release via :meth:`close_connection` closes the port.
        Unplugging or shutdown forces it closed. Raise KeyError for an unregistered port
        or an unplug during connection.
        """
        with self._lock:
            if port not in self._devices:
                raise KeyError(f"No registered device on port {port}")
            existing = self._connections.get(port)
            if existing is not None and existing.is_connected:
                self._warn_baud_mismatch(port, existing, baud)
                if owner:
                    self._conn_owners.setdefault(port, set()).add(owner)
                self._devices[port].connected = True
                return existing
            build_lock = self._build_locks.setdefault(port, threading.Lock())

        with build_lock:
            # Another opener may have registered the connection while we waited.
            with self._lock:
                if port not in self._devices:
                    raise KeyError(f"No registered device on port {port}")
                existing = self._connections.get(port)
                if existing is not None and existing.is_connected:
                    self._warn_baud_mismatch(port, existing, baud)
                    if owner:
                        self._conn_owners.setdefault(port, set()).add(owner)
                    self._devices[port].connected = True
                    return existing
                stale = existing  # a dead/errored conn for this port, if any
                fw = self._devices[port].firmware or ""

            # connect() can join a thread or run a callback that needs the state lock. Hold only
            # the per-port build lock here. Close the stale handle first because COM ports are
            # exclusive.
            if stale is not None:
                try:
                    stale.disconnect()
                except Exception:
                    pass
            try:
                from src.protocols import line_ending_for
                terminator = line_ending_for(fw) if fw else "\n"
            except Exception:
                terminator = "\n"
            conn = SerialConnection(port, baud=baud, line_ending=terminator)
            # Listening before the port opens, so the very first line can be the gate prompt.
            watch = GateWatch()
            conn.on_line(watch.feed)

            def _reconcile(_state, _conn=conn, _port=port):
                # A reboot can break the link without changing the port name. HotPlug won't see
                # that, so the connection itself must update Device.connected. Ignore callbacks
                # after removal.
                with self._lock:
                    d = self._devices.get(_port)
                    if d is not None and self._connections.get(_port) is _conn:
                        # A reused connection object can represent a new link incarnation.
                        # A lifecycle event fences an earlier probe even if the live state
                        # has already advanced back to connected before this callback runs.
                        self._probe_tokens.pop(_port, None)
                        d.connected = _conn.is_connected

            conn.on_state_change(_reconcile)
            conn.connect()

            to_close: SerialConnection | None = None
            removed = False
            with self._lock:
                dev = self._devices.get(port)
                if dev is None:
                    # The device disappeared during connect(). Don't leak the new handle.
                    to_close = conn
                    removed = True
                else:
                    self._probe_tokens.pop(port, None)
                    self._connections[port] = conn
                    self._gates[port] = _Gate(conn, watch, time.monotonic())
                    dev.connected = True
                    if owner:
                        self._conn_owners.setdefault(port, set()).add(owner)
            if to_close is not None:
                to_close.disconnect()  # outside the lock (disconnect joins the reader thread)
            if removed:
                raise KeyError(f"Device on port {port} was removed during connect")
            # Notify the hub once per new connection, outside the state lock.
            self._fire_conn_opened(port, conn)
            return conn

    def close_connection(self, port: str, owner: str | None = None) -> None:
        """Only the last tagged owner closes the connection so other panels keep their
        link. An untagged release forces it closed on shutdown or unplug.
        """
        with self._lock:
            owners = self._conn_owners.get(port)
            if owner and owners is not None:
                owners.discard(owner)
                if owners:
                    return  # other owners still using it -> keep it alive
            conn = self._connections.pop(port, None)
            self._gates.pop(port, None)
            self._probe_tokens.pop(port, None)
            self._conn_owners.pop(port, None)
            dev = self._devices.get(port)
        if conn:
            conn.disconnect()
        if dev:
            dev.connected = False

    def get_connection(self, port: str) -> SerialConnection | None:
        """Return the active SerialConnection for *port*, if any."""
        with self._lock:
            return self._connections.get(port)

    def add_connection_owner(self, port: str, owner: str) -> bool:
        """Borrow a live tagged connection until :meth:`close_connection` releases the
        same tag. This keeps a gateway open for a NodeLink even after its direct owner
        disconnects.

        Return False without registering if the port is closed or untagged. Never
        release a failed borrow on detach. An untagged connection has no reference
        count, so tracking only the borrower would close the real owner's port on
        release.
        """
        with self._lock:
            if port not in self._connections:
                return False
            owners = self._conn_owners.get(port)
            if not owners:  # leave uncounted connections to their owner
                return False
            owners.add(owner)
            return True

    def attach_connection(self, device: Device, conn: Any, *, owner: str | None = None) -> Any:
        """Register and return a caller-managed connection such as a NodeLink over a
        gateway. The caller owns its lifecycle, including ``connect()``. Mirror state
        changes on *device* so the indicator stays current.

        Ingestion, routing, broadcasts and the graph treat it like a wired
        SerialConnection. It must supply port, is_connected, connect, disconnect, write,
        on_line, remove_line_callback and on_state_change.
        """
        port = device.port

        def _reconcile(_state, _conn=conn, _port=port):
            with self._lock:
                d = self._devices.get(_port)
                if d is device and self._connections.get(_port) is _conn:
                    self._probe_tokens.pop(_port, None)
                    d.connected = bool(getattr(_conn, "is_connected", False))

        on_state = getattr(conn, "on_state_change", None)
        if callable(on_state):
            on_state(_reconcile)
        with self._lock:
            self._probe_tokens.pop(port, None)
            self._devices[port] = device
            self._connections[port] = conn
            device.connected = bool(getattr(conn, "is_connected", False))
            if owner:
                self._conn_owners.setdefault(port, set()).add(owner)
        self._fire_connected(device)
        self._fire_conn_opened(port, conn)
        return conn

    def _gate_for(self, port: str) -> _Gate | None:
        """The gate record for the live connection on *port*. Call with the lock held."""
        gate = self._gates.get(port)
        if gate is None or gate.conn is not self._connections.get(port):
            return None
        return gate if gate.conn.is_connected else None

    def gate(self, port: str) -> GateWatch | None:
        """The watch for *port* while its board is waiting at a Dead Man's Switch prompt, else
        ``None``. It carries the prompt text and the attempt count the firmware reported."""
        with self._lock:
            gate = self._gate_for(port)
        return gate.watch if gate is not None and gate.watch.gated else None

    def unlock_gate(self, port: str, password: str, *, timeout: float = 5.0,
                    settle: float = GATE_SETTLE_SECONDS) -> str | None:
        """Answer the Dead Man's Switch prompt on *port* with *password*. This is the one write a
        gated port accepts. Returns what the device said (see :meth:`GateWatch.unlock`).

        Raises:
            SendRefused: The port is not waiting at a prompt, so nothing was written.
        """
        with self._lock:
            gate = self._gate_for(port)
        if gate is None or not gate.watch.gated:
            raise SendRefused(f"{port} is not waiting at a Dead Man's Switch prompt.")
        return gate.watch.unlock(password, gate.conn.write, timeout, settle)

    def send_text(self, port: str, command: str) -> None:
        """Write one command line to the device on *port*. Every surface sends through here.

        The firmware's own line terminator is stamped at send time (a firmware identified after the
        port opened still gets the right one), and listeners registered with
        :meth:`on_command_sent` are told once the write returned.

        Raises:
            PortGated: The board is waiting at its Dead Man's Switch prompt.
            SendRefused: No live connection, or the device has no text command channel.
            ValueError: *command* carries a control character (see ``SerialConnection.write``).
        """
        conn = self.get_connection(port)
        if conn is None or not conn.is_connected:
            raise SendRefused(f"No active connection on {port}")
        if self.gate(port) is not None:
            raise PortGated(port)
        dev = self.get_device(port)
        if not driver_for(dev).deliver_text(conn, dev, command):
            raise SendRefused(f"The device on {port} has no text command channel.")
        for cb in self._callback_snapshot(self._on_command_sent):
            try:
                cb(port, command)
            except Exception:
                # The command is already on the wire. A listener bug must not report it unsent
                # and invite a retry of something that may not be safe to repeat.
                log.exception("on_command_sent callback error")

    def probe(self, port: str, *, timeout: float = 0.8, settle: float = GATE_SETTLE_SECONDS):
        """Run the connect-time handshake probe on *port* and set the device's ``health``/``fw_banner``.

        The entry point for the S3-c handshake (src/core/handshake.py): it sends the firmware's probe command
        over the open link, learns liveness + banner + live vocabulary, and returns a ``HandshakeResult`` (or
        ``None`` if the port has no device / no live connection). Intentionally NOT called from
        :meth:`open_connection` — a probe writes to the port and blocks briefly, so the caller runs it when it
        makes sense (e.g. a UI connect flow, in a background thread), rather than on every open.

        The probe writes ``help`` and ``status``. At a Dead Man's Switch prompt those lines can
        count as wrong passwords, so the port gets *settle* seconds to show a prompt, counted from
        when it opened or from when its gate last lifted, and a gated port is not probed at all
        (``None``).
        """
        with self._lock:
            gate = self._gate_for(port)
        if gate is not None and gate.watch.wait_for_prompt(
                max(gate.opened_at, gate.watch.lifted_at) + settle - time.monotonic()):
            return None
        with self._lock:
            dev = self._devices.get(port)
            conn = self._connections.get(port)
            if dev is None or conn is None or not conn.is_connected:
                return None
            gate = self._gate_for(port)
            if gate is not None and gate.watch.gated:
                return None
            # The helper mutates firmware/protocol/health/banner. Keep even nested metadata
            # detached while it waits, so a stale probe cannot write into a replacement.
            candidate = copy.deepcopy(dev)
            selection = (dev.firmware, dev.firmware_forced)
            token = object()
            self._probe_tokens[port] = token
        from src.core.handshake import probe_device
        try:
            result = probe_device(conn, candidate, timeout=timeout)
            with self._lock:
                if (self._probe_tokens.get(port) is not token
                        or self._devices.get(port) is not dev
                        or self._connections.get(port) is not conn
                        or not conn.is_connected
                        or (dev.firmware, dev.firmware_forced) != selection):
                    return None  # Superseded result: neither publish it nor notify consumers.
                fields = ("firmware", "protocol", "health", "fw_banner")
                changed = any(getattr(dev, name) != getattr(candidate, name) for name in fields)
                for name in fields:
                    setattr(dev, name, getattr(candidate, name))
            if changed:
                self._fire_changed(dev)
            return result
        finally:
            with self._lock:
                if self._probe_tokens.get(port) is token:
                    self._probe_tokens.pop(port, None)

    def start_hotplug(self, poll_interval: float = 2.0) -> None:
        if self._hotplug and self._hotplug.is_alive():
            return
        self._hotplug = HotPlugMonitor(self, poll_interval)
        self._hotplug.start()
        log.info("HotPlug monitor started (%.1fs interval)", poll_interval)

    def stop_hotplug(self) -> None:
        if self._hotplug:
            self._hotplug.stop()
            self._hotplug = None
            log.info("HotPlug monitor stopped")

    @staticmethod
    def scan_ports() -> list[Device]:
        """Return unregistered Device objects for visible USB serial ports."""
        devices: list[Device] = []
        for info in serial.tools.list_ports.comports():
            dev = Device(
                port=info.device,
                name=info.description or info.name or info.device,
                serial_number=info.serial_number or "",
                board_type=_guess_board_type(info),
                vid=f"{info.vid:04X}" if info.vid else "",
                pid=f"{info.pid:04X}" if info.pid else "",
                description=info.description or "",
            )
            devices.append(dev)
        return devices

    # USB VID -> serial-bridge family; presence strongly implies a flashable board.
    _ESP_BRIDGE_VIDS = {
        0x10C4: "CP210x",
        0x1A86: "CH340/CH9102",
        0x0403: "FTDI",
        0x303A: "Espressif USB-JTAG",
    }

    @classmethod
    def autodetect_esp_port(cls) -> str | None:
        """Return the most-likely ESP / security-board serial port, or None.

        Scores ports by USB VID (known ESP/serial-bridge chips win) and refuses to
        guess a bare port (e.g. a Bluetooth COM or ``/dev/ttyS0``) — mirroring the
        proven "just plug it in" autodetect from the headless-marauder lineage.
        """
        best: str | None = None
        best_score = 0
        for info in serial.tools.list_ports.comports():
            vid = info.vid or 0
            desc = (info.description or "").lower()
            if vid in cls._ESP_BRIDGE_VIDS:
                score = 3
            elif "usb" in desc and ("serial" in desc or "uart" in desc):
                score = 1
            else:
                score = 0
            if score > best_score:
                best_score, best = score, info.device
        return best

    def _fire_connected(self, device: Device) -> None:
        for cb in self._callback_snapshot(self._on_connected):
            try:
                cb(device)
            except Exception:
                log.exception("on_connected callback error")

    def _fire_disconnected(self, device: Device) -> None:
        for cb in self._callback_snapshot(self._on_disconnected):
            try:
                cb(device)
            except Exception:
                log.exception("on_disconnected callback error")

    def _fire_conn_opened(self, port: str, conn: Any) -> None:
        for cb in self._callback_snapshot(self._on_conn_opened):
            try:
                cb(port, conn)
            except Exception:
                log.exception("on_connection_opened callback error")

    def _fire_changed(self, device: Device) -> None:
        for cb in self._callback_snapshot(self._on_changed):
            try:
                cb(device)
            except Exception:
                log.exception("on_device_changed callback error")

    def shutdown(self) -> None:
        """Stop hotplug monitor and close all connections."""
        self.stop_hotplug()
        with self._lock:
            ports = list(self._connections.keys())
        for port in ports:
            self.close_connection(port)
        log.info("DeviceManager shut down")


class HotPlugMonitor(threading.Thread):
    """Background thread that polls for USB serial device changes.

    Fires :meth:`DeviceManager.on_device_connected` and
    :meth:`DeviceManager.on_device_disconnected` callbacks.
    """

    def __init__(self, manager: DeviceManager, interval: float = 2.0) -> None:
        super().__init__(name="hotplug-monitor", daemon=True)
        self._manager = manager
        self._interval = interval
        self._stop_event = threading.Event()
        self._known_ports: set[str] = set()

    def stop(self) -> None:
        self._stop_event.set()
        self.join(timeout=self._interval + 1)

    def run(self) -> None:
        # Qt relies on the monitor for its initial device list. Ports present at startup need
        # registration too, unless another caller already registered them.
        initial = self._manager.scan_ports()
        for dev in initial:
            if self._manager.get_device(dev.port) is None:
                self._manager.add_device(dev)
                self._manager._fire_connected(dev)
                log.info("HotPlug: device present at start — %s", dev.display_name)
        self._known_ports = {d.port for d in initial}
        while not self._stop_event.is_set():
            try:
                current = self._manager.scan_ports()
                current_ports = {d.port for d in current}
                current_map = {d.port: d for d in current}

                for port in current_ports - self._known_ports:
                    dev = current_map[port]
                    self._manager.add_device(dev)
                    self._manager._fire_connected(dev)
                    log.info("HotPlug: device connected — %s", dev.display_name)

                for port in self._known_ports - current_ports:
                    dev = self._manager.remove_device(port)
                    if dev:
                        self._manager._fire_disconnected(dev)
                        log.info("HotPlug: device disconnected — %s", port)

                self._known_ports = current_ports
            except Exception:
                log.exception("HotPlug monitor error")

            self._stop_event.wait(self._interval)
