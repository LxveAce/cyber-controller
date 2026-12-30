"""Host Bluetooth LE advertisements for the field hub."""

import asyncio
import sys
from threading import Lock, Thread, current_thread
from time import monotonic, time
from uuid import UUID

from src.core import safety
from src.core.field.files import BoundedTable
from src.core.field.observation import Observation

_QUIET_SECONDS = 25
_MAX_RESTARTS = 3
_START_SECONDS = 10
_STOP_SECONDS = 4
_BASE_UUID_SUFFIX = "-0000-1000-8000-00805f9b34fb"
_SERVICE_DATA_TYPES = {2: 0x16, 4: 0x20, 16: 0x21}
_SERVICE_LIST_TYPES = {2: 0x03, 4: 0x05, 16: 0x07}


def _platform_sections(data):
    platform = getattr(data, "platform_data", ()) or ()
    raw = getattr(data, "raw_data", None), getattr(data, "raw_payload", None)
    for item in (*raw, *platform):
        if hasattr(item, "getScanRecord"):
            record = item.getScanRecord()
            if record is not None:
                item = bytes(record.getBytes())
        if isinstance(item, (bytes, bytearray, memoryview)):
            offset = 0
            while offset < len(item) and item[offset]:
                end = offset + 1 + item[offset]
                if end > len(item):
                    break
                yield item[offset + 1], item[offset + 2:end]
                offset = end
            if offset:
                return
        event = getattr(item, "adv", None)
        if event is not None:
            for section in getattr(event.advertisement, "data_sections", ()):
                yield section.data_type, bytes(section.data)
            return


def _service_ids(values):
    ids = []
    for value in values:
        text = str(value)
        if len(text) in (4, 8):
            text = text.zfill(8) + _BASE_UUID_SUFFIX
        try:
            uuid = UUID(text)
        except ValueError:
            continue
        if str(uuid).endswith(_BASE_UUID_SUFFIX):
            raw = uuid.bytes[2:4] if uuid.time_low <= 0xFFFF else uuid.bytes[:4]
        else:
            raw = uuid.bytes
        ids.append((len(raw), raw, value))
    return sorted(ids)


def _rebuilt_sections(data):
    """Order by manufacturer ID, then service data and UUID lists by width and ID, then local name.

    A rebuilt payload is not byte-identical to what was on the air.
    """
    for company, value in sorted(getattr(data, "manufacturer_data", {}).items()):
        if 0 <= company <= 0xFFFF:
            yield 0xFF, company.to_bytes(2, "little") + value

    services = getattr(data, "service_data", {})
    for width, raw, key in _service_ids(services):
        yield _SERVICE_DATA_TYPES[width], raw[::-1] + services[key]

    ids = _service_ids(getattr(data, "service_uuids", ()))
    for width, kind in _SERVICE_LIST_TYPES.items():
        group = b"".join(raw[::-1] for size, raw, _ in ids if size == width)
        if group:
            yield kind, group

    name = getattr(data, "local_name", None)
    if name:
        yield 0x09, name.encode("utf-8")


def _advertisement_hex(data) -> str | None:
    payload = bytearray()
    for sections in (_platform_sections(data), _rebuilt_sections(data)):
        for kind, value in sections:
            if len(payload) + len(value) + 2 > 255:
                return payload.hex() or None
            payload.extend((len(value) + 1, kind))
            payload.extend(value)
        if payload:
            return payload.hex()
    return None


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
        "advertisement_hex": _advertisement_hex(data),
        "rcois": "",
        "heard_at": now,
        "received_at": now,
        "source": {"family": "host_ble", "id": "default", "via": "", "air": False},
    })


def _no_bleak() -> str:
    """What to say when bleak cannot be imported.

    Setup is named only in the copy it installed: no other copy can get the package from it.
    """
    from src.core.self_update import installed_kind

    if sys.platform == "win32" and installed_kind() == "onedir":
        return "Bluetooth LE is not installed here. Run Setup again and tick Bluetooth LE."
    return "Host Bluetooth LE needs the optional bleak package."


def _last_heard() -> BoundedTable:
    return BoundedTable(4096, retire_first=lambda entry: (entry["last"],))


class BleHostScanner:
    def __init__(self, hub):
        self._hub = hub
        self._lock = Lock()
        self._thread = None
        self._task = None
        self._stopping = False
        self._reason = ""
        self._recovery = "idle"
        self._restarts = self._malformed = self._observations = 0
        self._seen = _last_heard()

    def available(self) -> tuple[bool, str]:
        try:
            from bleak import BleakScanner
        except ImportError:
            return False, _no_bleak()
        except (OSError, RuntimeError):
            return False, "Bluetooth LE support is unavailable on this system."
        if not callable(BleakScanner):
            return False, "Bluetooth LE scanner unavailable."
        return True, ""

    def status(self) -> dict:
        available, reason = self.available()
        with self._lock:
            return {
                "available": available and self._recovery != "release_unconfirmed",
                "running": self._thread is not None and self._thread.is_alive(),
                "reason": self._reason or reason,
                "recovery": self._recovery,
                "restart_limit": _MAX_RESTARTS,
                "restarts": self._restarts,
                "malformed": self._malformed,
                "observations": self._observations,
            }

    def start(self, *, stopped=None) -> dict:
        available, reason = self.available()
        if not available:
            return {"ok": False, "reason": reason}
        with self._lock:
            if self._recovery == "release_unconfirmed":
                return {"ok": False, "reason": self._reason}
            if self._thread is not None and self._thread.is_alive():
                if self._stopping:
                    return {"ok": False, "reason": "Bluetooth LE is stopping."}
                return {"ok": True, "reason": ""}
            self._stopping = False
            self._reason = ""
            self._recovery = "idle"
            self._restarts = self._malformed = self._observations = 0
            self._seen = _last_heard()
            self._thread = Thread(target=self._run, name="Bluetooth LE", daemon=True)
            self._thread.start()
            # STOP ALL counts only a live thread. The scan needs this lock before it can listen.
            if stopped is not None and stopped():
                self._stopping = True
                return {"ok": False, "stopped": True,
                        "reason": safety.STOPPED_FIRST.format("Bluetooth scan")}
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
            if self._recovery != "release_unconfirmed":
                self._recovery = "manual"
                self._reason = reason

    async def _scan(self):
        from bleak import BleakScanner

        reason = ""
        for attempt in range(_MAX_RESTARTS + 1):
            with self._lock:
                if self._stopping:
                    return
                self._restarts = attempt
                if attempt:
                    self._recovery = "retrying"
                    self._reason = f"{reason}. Restarting Bluetooth LE ({attempt}/{_MAX_RESTARTS})."
            reason = await self._listen(BleakScanner)
            with self._lock:
                if self._recovery == "release_unconfirmed":
                    return
        with self._lock:
            if not self._stopping:
                self._recovery = "manual"
                self._reason = (f"{reason} after {_MAX_RESTARTS} restarts. "
                                "Check the adapter and Bluetooth service, then try again.")

    async def _listen(self, scanner_type) -> str:
        last = monotonic()
        task = None

        def detected(device, data):
            nonlocal last
            with self._lock:
                if self._stopping or task is None or self._task is not task:
                    return
                try:
                    row = _observation(device, data)
                except (AttributeError, TypeError, ValueError):
                    self._malformed += 1
                    return
                last = monotonic()
                if self._recovery == "retrying":
                    self._recovery = "recovered"
                    self._reason = ""
                reading = (row.rssi, row.name, row.mfgr_id, row.address_type, row.advertisement_hex)
                previous = self._seen.get(row.address)
                repeat = previous is not None and previous["reading"] == reading
                self._seen.put(row.address, {
                    "last": last, "reading": reading, "heard_at": row.heard_at,
                    "published_at": previous["published_at"] if repeat else row.heard_at})
                if repeat:
                    return
                self._observations += 1
            self._hub.publish("observation", row)

        async def listen():
            nonlocal last
            try:
                await asyncio.wait_for(scanner.start(), timeout=_START_SECONDS)
            except TimeoutError:
                return "Bluetooth LE startup timed out"
            except PermissionError:
                raise
            except (OSError, RuntimeError):
                return "Bluetooth LE adapter did not start"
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
            try:
                await asyncio.wait_for(scanner.stop(), timeout=_STOP_SECONDS)
            except Exception:
                with self._lock:
                    self._recovery = "release_unconfirmed"
                    self._reason = ("Bluetooth LE release was not confirmed. "
                                    "Check the adapter and restart the app.")

    def repeat_age(self, address: str, heard_at: float) -> float | None:
        """How long ago an advertisement equal to the one published at *heard_at* was last heard,
        itself included. None when the last reading of *address* since the last scan began is
        another."""
        with self._lock:
            entry = self._seen.get(address)
            if entry is None or entry["published_at"] != heard_at:
                return None
            return max(0.0, time() - entry["heard_at"])

    def _request_stop(self):
        with self._lock:
            if not self._stopping and self._task is not None:
                self._task.get_loop().call_soon_threadsafe(self._task.cancel)
            self._stopping = True
            if self._recovery == "retrying":
                self._recovery = "idle"
                self._reason = ""
            return self._thread

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        thread = self._thread
        return thread is not None and thread.is_alive() and not self._stopping

    def cancel_all(self) -> None:
        self._request_stop()

    def stop(self) -> dict:
        thread = self._request_stop()
        if thread is not None and thread is not current_thread():
            thread.join(timeout=_STOP_SECONDS + 1)
            if thread.is_alive():
                return {"ok": False, "reason": "Bluetooth LE is still stopping."}
        with self._lock:
            if self._recovery == "release_unconfirmed":
                return {"ok": False, "reason": self._reason}
        return {"ok": True, "reason": ""}

    def unstopped(self) -> str:
        """Why the last scan has not ended, for as long as that is so. Changes nothing."""
        with self._lock:
            if self._recovery == "release_unconfirmed":
                return self._reason
            if self._stopping and self._thread is not None and self._thread.is_alive():
                return "Bluetooth LE is still stopping."
            return ""

    def close(self) -> None:
        self.stop()


def build(ctx) -> BleHostScanner:
    return BleHostScanner(ctx.hub)
