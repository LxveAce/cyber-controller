"""Poll system and device health in a background thread."""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

import psutil

log = logging.getLogger(__name__)

HealthCallback = Callable[[dict[str, Any]], None]

_DEFAULT_INTERVAL = 5.0


class AccessoryHealth:
    """Latest passive observations. A partial report renews only the fields it carries."""

    expires_s = 60

    def __init__(self, now=time.monotonic, wall=time.time):
        self._now = now
        self._wall = wall
        self._lock = threading.Lock()
        self._reports: dict[str, dict[str, tuple[Any, float, float]]] = {}

    def forget(self, port: str) -> None:
        with self._lock:
            self._reports.pop(port, None)

    def observe(self, event, port: str) -> None:
        if event.event_type not in ("device_info", "link_state", "status", "accessory"):
            return
        data = event.data
        if not isinstance(data, dict):
            return
        values = {}
        if "vbus" in data:
            values["power"] = data["vbus"] if type(data["vbus"]) is bool else None
        if "batt" in data or "battery" in data:
            level = data.get("batt", data.get("battery"))
            valid = type(level) in (int, float) and 0 <= level <= 100
            values["battery"] = level if valid else None
        if "clock" in data:
            clock = data["clock"]
            valid = isinstance(clock, str) and re.fullmatch(
                r"(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]", clock)
            values["clock"] = clock if valid else None
        with self._lock:
            if data.get("present") is False:
                self._reports[port] = {
                    key: (None, at, stamp)
                    for key, (_, at, stamp) in self._reports.get(port, {}).items()
                }
            elif values:
                at, stamp = self._now(), self._wall()
                self._reports.setdefault(port, {}).update(
                    {key: (value, at, stamp) for key, value in values.items()})

    def readings(self, port: str, *, connected: bool = True) -> dict:
        with self._lock:
            now = self._now()
            result = {}
            for key, (value, at, stamp) in self._reports.get(port, {}).items():
                age = now - at
                result[key] = {
                    "value": value if connected and 0 <= age < self.expires_s else None,
                    "age_s": age, "observed_at": stamp,
                }
            return result

    def inventory(self, manager, flash) -> dict:
        """Read the manager's owner tags under the lock that protects their lifetime."""
        with manager._lock:
            owners = {port: sorted(tags) for port, tags in manager._conn_owners.items()}
            connected = {d.port: d.connected for d in manager._devices.values()}
        labels = {"web": "Web", "terminal": "Terminal", "pterm": "Desktop terminal",
                  "wardrive": "Drive", "wardrive-multi": "Multi-board drive",
                  "devices_tab": "Devices", "nodes": "Nodes"}
        active = set(flash.active_ports())
        held = set(flash.held_ports())
        ports = []
        for port in sorted(connected.keys() | owners.keys() | active | held):
            uses = [labels.get(tag, tag) for tag in owners.get(port, [])]
            if connected.get(port) and not uses:
                uses.append("Connected · owner unknown")
            if port in active:
                uses.append("Board job")
            if port in held:
                uses.append("Board tool (release unconfirmed)")
            ports.append({"port": port, "owners": uses,
                          "readings": self.readings(port, connected=connected.get(port, False))})
        return {"ports": ports, "observed_at": self._wall(), "expires_s": self.expires_s}


# psutil measures CPU use since the calling thread's last sample. A new request thread can see
# a false zero, so one worker samples for all readers. The sampler normally runs every two seconds.
#: Restart the sampler when the cached value passes this age in seconds.
_CPU_STALE_SECONDS = 15.0

_cpu_lock = threading.Lock()
_cpu_value: float = 0.0
_cpu_ts: float = 0.0        # time.monotonic() of the last SUCCESSFUL sample (0 = never sampled)
_cpu_gen = 0               # generation: only the current-gen worker may write the cache
_cpu_launching = False     # a worker is starting and hasn't posted its first sample yet


def _cpu_sampler_loop(gen: int) -> None:
    global _cpu_value, _cpu_ts, _cpu_launching
    try:
        psutil.cpu_percent(interval=None)  # Prime this thread's baseline.
        while True:
            v = psutil.cpu_percent(interval=2.0)
            with _cpu_lock:
                if gen != _cpu_gen:
                    return  # Only the current worker may publish.
                _cpu_value = v
                _cpu_ts = time.monotonic()
                _cpu_launching = False
    except Exception:  # noqa: BLE001 — a dead sampler must not take the app down
        log.exception("CPU sampler thread stopped")
    finally:
        with _cpu_lock:
            if gen == _cpu_gen:
                _cpu_launching = False       # allow a future restart; _cpu_ts stays (reads report stale)


def _ensure_cpu_sampler() -> None:
    global _cpu_gen, _cpu_launching, _cpu_value, _cpu_ts
    with _cpu_lock:
        if _cpu_launching:
            return  # A replacement is already starting.
        fresh = _cpu_ts != 0.0 and (time.monotonic() - _cpu_ts) <= _CPU_STALE_SECONDS
        if fresh:
            return
        _cpu_launching = True
        _cpu_gen += 1
        gen = _cpu_gen
        first_ever = _cpu_ts == 0.0
    if first_ever:
        # Seed the first read without waiting for a full interval. On failure leave _cpu_ts at
        # zero so readers see a stale sample.
        try:
            seed = psutil.cpu_percent(interval=0.1)
        except Exception:  # noqa: BLE001
            seed = None
        if seed is not None:
            with _cpu_lock:
                _cpu_value = seed
                _cpu_ts = time.monotonic()
                _cpu_launching = False
    threading.Thread(target=_cpu_sampler_loop, name="cpu-sampler", args=(gen,), daemon=True).start()


def _cpu_sample() -> tuple[float, bool]:
    """Start or restart the sampler as needed and return cached ``(cpu_percent, stale)``.
    Missing or old samples are stale, so sampler failure cannot pass off a frozen value or
    zero as fresh. Readers avoid psutil's false zero on a cold thread.
    """
    _ensure_cpu_sampler()
    with _cpu_lock:
        stale = _cpu_ts == 0.0 or (time.monotonic() - _cpu_ts) > _CPU_STALE_SECONDS
        return _cpu_value, stale


def _cpu_percent_nonblocking() -> float:
    return _cpu_sample()[0]


class HealthMonitor:
    """Send system and device metrics to callbacks every ``interval`` seconds on the polling
    thread. Device connections supply status and last_seen. The handshake can supply
    firmware_version. Uptime and signal strength keep their registered defaults.
    """

    def __init__(self, interval: float = _DEFAULT_INTERVAL) -> None:
        self._interval = interval
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._system_health: dict[str, Any] = {}
        self._device_health: dict[str, dict[str, Any]] = {}  # port -> metrics

        self._callbacks: list[HealthCallback] = []

        self._device_connections: dict[str, Any] = {}

        self._dm: Any = None

    def on_update(self, callback: HealthCallback) -> None:
        """Register a callback fired on each polling cycle.

        The callback receives a dict with keys ``system`` and ``devices``.
        """
        with self._lock:
            self._callbacks.append(callback)

    def remove_callback(self, callback: HealthCallback) -> None:
        with self._lock:
            if callback in self._callbacks:
                self._callbacks.remove(callback)

    def register_device(self, port: str, connection: Any = None) -> None:
        """Track a serial port, optionally with its SerialConnection for firmware queries."""
        with self._lock:
            self._device_connections[port] = connection
            self._device_health[port] = {
                "port": port,
                "firmware_version": "unknown",
                "uptime": None,
                "signal_strength": None,
                "last_seen": datetime.now(timezone.utc).isoformat(),
                "status": "registered",
            }
        log.debug("HealthMonitor: registered device %s", port)

    def unregister_device(self, port: str) -> None:
        with self._lock:
            self._device_connections.pop(port, None)
            self._device_health.pop(port, None)
        log.debug("HealthMonitor: unregistered device %s", port)

    def attach_device_manager(self, device_manager: Any) -> None:
        """Register known devices and follow the manager's connect and disconnect events.
        Detection precedes opening the serial port, so each poll asks the manager for the
        live connection again.
        """
        self._dm = device_manager
        for dev in device_manager.list_devices():
            self.register_device(dev.port, device_manager.get_connection(dev.port))
        device_manager.on_device_connected(
            lambda d: self.register_device(d.port, device_manager.get_connection(d.port))
        )
        device_manager.on_device_disconnected(lambda d: self.unregister_device(d.port))

    @staticmethod
    def get_system_health() -> dict[str, Any]:
        """Return a dict with cpu_percent, memory_percent, disk_percent, battery_percent (None
        without a battery) and gps_fix (False unless gpsd is available).
        """
        cpu, cpu_stale = _cpu_sample()
        mem = psutil.virtual_memory()

        try:
            disk = psutil.disk_usage("C:\\")
        except Exception:
            try:
                disk = psutil.disk_usage("/")
            except Exception:
                disk = None

        battery_pct = None
        battery = psutil.sensors_battery()
        if battery is not None:
            battery_pct = battery.percent

        # GPS: would require gpsd integration, always False for now
        gps_fix = False

        return {
            "cpu_percent": cpu,
            "cpu_stale": cpu_stale,   # True if the sampler died and this value is old (don't trust it)
            "memory_percent": mem.percent,
            "memory_used_mb": round(mem.used / (1024 * 1024)),
            "memory_total_mb": round(mem.total / (1024 * 1024)),
            "disk_percent": disk.percent if disk else 0.0,
            "disk_used_gb": round(disk.used / (1024 ** 3), 1) if disk else 0.0,
            "disk_total_gb": round(disk.total / (1024 ** 3), 1) if disk else 0.0,
            "battery_percent": battery_pct,
            "gps_fix": gps_fix,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    def get_device_health(self, port: str) -> dict[str, Any]:
        """Return cached health for the port, refreshing last_seen and status from the serial
        connection and firmware_version from the handshake when available. Uptime and
        signal_strength keep their registered defaults because neither is queried over
        serial.
        """
        with self._lock:
            # Build the snapshot outside the lock, then swap it in whole so readers never see
            # a partial update.
            cached = dict(self._device_health.get(port, {}))
            conn = self._device_connections.get(port)
            dm = self._dm

        if not cached:
            return {
                "port": port,
                "firmware_version": "unknown",
                "uptime": None,
                "signal_strength": None,
                "last_seen": None,
                "status": "not_registered",
            }

        # Some device managers lack get_device and cannot supply the handshake result.
        dev = None
        get_device = getattr(dm, "get_device", None)
        if callable(get_device):
            try:
                dev = get_device(port)
            except Exception:
                dev = None
        if dev is not None:
            fw = getattr(dev, "firmware", "") or getattr(dev, "fw_banner", "")
            if fw:
                cached["firmware_version"] = fw
        dev_health = getattr(dev, "health", "unknown") if dev is not None else "unknown"

        # A hung board can hold its CDC link open. Freeze last_seen on no-reply. A live link
        # without a CLI or probe result still counts as connected.
        if conn is not None:
            try:
                if hasattr(conn, "is_connected") and conn.is_connected:
                    if dev_health == "no-reply":
                        cached["status"] = "no-reply"
                    else:
                        cached["status"] = "connected"
                        cached["last_seen"] = datetime.now(timezone.utc).isoformat()
                else:
                    cached["status"] = "disconnected"
            except Exception:
                cached["status"] = "error"
        elif cached.get("status") in ("connected", "no-reply"):
            # Disconnect can release the port while the board stays plugged in. Keep last_seen
            # and leave ports that never connected at their registered status.
            cached["status"] = "disconnected"

        with self._lock:
            if port in self._device_health:
                self._device_health[port] = cached
        return dict(cached)

    def get_all_device_health(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {port: dict(info) for port, info in self._device_health.items()}

    def _refresh_device_health(self) -> None:
        """Refresh each registered device's cache once per poll. Ask the manager for each
        connection again because the serial link can open after detection.
        """
        with self._lock:
            ports = list(self._device_connections.keys())
            dm = self._dm
        for port in ports:
            if dm is not None:
                conn = dm.get_connection(port)
                with self._lock:
                    if port in self._device_connections:
                        self._device_connections[port] = conn
            health = self.get_device_health(port)
            with self._lock:
                self._device_health[port] = health

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._poll_loop,
            name="health-monitor",
            daemon=True,
        )
        self._thread.start()
        log.info("HealthMonitor started (%.1fs interval)", self._interval)

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=self._interval + 2)
        self._thread = None
        log.info("HealthMonitor stopped")

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                system = self.get_system_health()
                with self._lock:
                    self._system_health = system

                self._refresh_device_health()

                payload = {
                    "system": system,
                    "devices": self.get_all_device_health(),
                }
                with self._lock:
                    callbacks = list(self._callbacks)
                for cb in callbacks:
                    try:
                        cb(payload)
                    except Exception:
                        log.exception("HealthMonitor callback error")

            except Exception:
                log.exception("HealthMonitor poll error")

            self._stop_event.wait(self._interval)

    @property
    def latest_system_health(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._system_health)
