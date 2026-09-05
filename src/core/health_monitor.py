"""Poll system and device health in a background thread."""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

import psutil

log = logging.getLogger(__name__)

HealthCallback = Callable[[dict[str, Any]], None]

_DEFAULT_INTERVAL = 5.0

# psutil measures CPU use since the calling thread's last sample. A new request thread can see
# a false zero, so one worker samples for all readers. The sampler normally runs every two seconds.
#: Restart the sampler when the cached value passes this age in seconds.
_CPU_STALE_SECONDS = 15.0

_cpu_lock = threading.Lock()
_cpu_value: float = 0.0
_cpu_ts: float = 0.0        # time.monotonic() of the last successful sample (0 = never)
_cpu_started = False


def _cpu_sampler_loop() -> None:
    global _cpu_value, _cpu_ts, _cpu_started
    try:
        psutil.cpu_percent(interval=None)  # Prime this thread's baseline.
        while True:
            v = psutil.cpu_percent(interval=2.0)
            with _cpu_lock:
                _cpu_value = v
                _cpu_ts = time.monotonic()
    except Exception:  # noqa: BLE001 — a dead sampler must not take the app down
        log.exception("CPU sampler thread stopped")
    finally:
        # Mark not-started so the next reader restarts a sampler instead of serving a frozen value forever.
        with _cpu_lock:
            _cpu_started = False


def _ensure_cpu_sampler() -> None:
    global _cpu_started, _cpu_value, _cpu_ts
    with _cpu_lock:
        if _cpu_started:
            stale = bool(_cpu_ts) and (time.monotonic() - _cpu_ts) > _CPU_STALE_SECONDS
            if not stale:
                return
            first_start = False   # sampler looks dead: relaunch, but keep the old value marked stale
        else:
            first_start = True
        _cpu_started = True        # claim the (re)start
    if first_start:
        # First start only: take one honest immediate value so the very first read isn't a placeholder.
        try:
            seed = psutil.cpu_percent(interval=0.1)
        except Exception:  # noqa: BLE001
            seed = 0.0
        with _cpu_lock:
            _cpu_value = seed
            _cpu_ts = time.monotonic()
    # A restart does NOT reseed synchronously — the old value stays (reads report it stale) until the
    # relaunched thread posts a fresh sample, so a dead sampler is surfaced honestly, not silently reset.
    threading.Thread(target=_cpu_sampler_loop, name="cpu-sampler", daemon=True).start()


def _cpu_sample() -> tuple[float, bool]:
    """Return ``(cpu_percent, stale)`` from the dedicated sampler's cache, starting/restarting it on use.
    ``stale`` is True when the last real sample is too old (sampler died) — readers never sample psutil
    themselves, so a request thread can't read a spurious 0, and a frozen value is surfaced as stale."""
    _ensure_cpu_sampler()
    with _cpu_lock:
        age = (time.monotonic() - _cpu_ts) if _cpu_ts else None
        stale = age is None or age > _CPU_STALE_SECONDS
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
        disk = psutil.disk_usage("/") if not hasattr(psutil.disk_usage, "__wrapped__") else psutil.disk_usage("C:\\")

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
