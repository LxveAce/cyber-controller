"""Host Bluetooth LE advertisements for the field hub."""

import asyncio
from threading import Lock, Thread, current_thread
from time import monotonic, time

from src.core.field.files import BoundedTable
from src.core.field.observation import Observation

_QUIET_SECONDS = 25
_MAX_RESTARTS = 3
_START_SECONDS = 10
_STOP_SECONDS = 4


def _observation(device, data) -> Observation:
    details = getattr(device, "details", None)
    props = details.get("props", {}) if isinstance(details, dict) else {}
    now = time()
    return Observation.from_json({
        "kind": "ble",
        "address": device.address.replace("-", ":"),
        "address_type": props.get("AddressType", getattr(device, "address_type", "")),
        "name": (getattr(data, "local_name", None) or getattr(device, "name", None) or "")[:64],
        "auth": "",
        "band": "2.4",
        "rssi": data.rssi,
        "rssi_estimated": False,
        "mfgr_id": next(iter(getattr(data, "manufacturer_data", {})), None),
        "rcois": "",
        "heard_at": now,
        "received_at": now,
        "source": {"family": "host_ble", "id": "default", "via": "", "air": False},
    })


class BleHostScanner:
    def __init__(self, hub):
        self._hub = hub
        self._lock = Lock()
        self._thread = None
        self._task = None
        self._stopping = False
        self._reason = ""
        self._restarts = self._malformed = self._observations = 0

    def available(self) -> tuple[bool, str]:
        try:
            from bleak import BleakScanner
        except ImportError:
            return False, "Host Bluetooth LE needs the optional bleak package."
        except (OSError, RuntimeError):
            return False, "Bluetooth LE support is unavailable on this system."
        if not callable(BleakScanner):
            return False, "Bluetooth LE scanner unavailable."
        return True, ""

    def status(self) -> dict:
        available, reason = self.available()
        with self._lock:
            return {
                "available": available,
                "running": self._thread is not None and self._thread.is_alive(),
                "reason": self._reason or reason,
                "restarts": self._restarts,
                "malformed": self._malformed,
                "observations": self._observations,
            }

    def start(self) -> dict:
        available, reason = self.available()
        if not available:
            return {"ok": False, "reason": reason}
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                if self._stopping:
                    return {"ok": False, "reason": "Bluetooth LE is stopping."}
                return {"ok": True, "reason": ""}
            self._stopping = False
            self._reason = ""
            self._restarts = self._malformed = self._observations = 0
            self._thread = Thread(target=self._run, name="Bluetooth LE", daemon=True)
            self._thread.start()
        return {"ok": True, "reason": ""}

    def _run(self):
        try:
            asyncio.run(self._scan())
            return
        except asyncio.CancelledError:
            return
        except PermissionError:
            reason = "Bluetooth LE permission denied."
        except TimeoutError:
            reason = "Bluetooth LE adapter timed out."
        except Exception:
            reason = "Bluetooth LE scan failed. Check the adapter and Bluetooth service."
        with self._lock:
            self._reason = reason

    async def _scan(self):
        from bleak import BleakScanner

        seen = BoundedTable(4096, retire_first=lambda entry: (entry["last"],))
        for attempt in range(_MAX_RESTARTS + 1):
            with self._lock:
                if self._stopping:
                    return
                self._restarts = attempt
            reason = await self._listen(BleakScanner, seen)
        with self._lock:
            if not self._stopping:
                self._reason = f"{reason} after {_MAX_RESTARTS} restarts."

    async def _listen(self, scanner_type, seen: BoundedTable) -> str:
        last = monotonic()
        task = None

        def detected(device, data):
            nonlocal last
            with self._lock:
                if self._stopping or task is None or self._task is not task:
                    return
                last = monotonic()
                try:
                    row = _observation(device, data)
                except (AttributeError, TypeError, ValueError):
                    self._malformed += 1
                    return
                reading = (row.rssi, row.name, row.mfgr_id, row.address_type)
                previous = seen.get(row.address)
                seen.put(row.address, {"last": last, "reading": reading})
                if previous and previous["reading"] == reading:
                    return
                self._observations += 1
            self._hub.publish("observation", row)

        async def listen():
            nonlocal last
            try:
                await asyncio.wait_for(scanner.start(), timeout=_START_SECONDS)
            except TimeoutError:
                return "Bluetooth LE startup timed out"
            last = monotonic()
            while (remaining := last + _QUIET_SECONDS - monotonic()) > 0:
                await asyncio.sleep(remaining)
            return "No Bluetooth LE advertisements"

        scanner = scanner_type(detection_callback=detected)
        with self._lock:
            if self._stopping:
                return ""
            task = self._task = asyncio.create_task(listen())
        try:
            return await task
        finally:
            with self._lock:
                self._task = None
            await asyncio.wait_for(scanner.stop(), timeout=_STOP_SECONDS)

    def _request_stop(self):
        with self._lock:
            if not self._stopping and self._task is not None:
                self._task.get_loop().call_soon_threadsafe(self._task.cancel)
            self._stopping = True
            return self._thread

    def cancel_all(self) -> None:
        self._request_stop()

    def stop(self) -> dict:
        thread = self._request_stop()
        if thread is not None and thread is not current_thread():
            thread.join(timeout=_STOP_SECONDS + 1)
            if thread.is_alive():
                return {"ok": False, "reason": "Bluetooth LE is still stopping."}
        return {"ok": True, "reason": ""}

    def close(self) -> None:
        self.stop()


def build(ctx) -> BleHostScanner:
    return BleHostScanner(ctx.hub)
