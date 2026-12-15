"""Managed Wi-Fi surveys and the host sources selected for a drive."""

from dataclasses import dataclass, field, replace
from threading import Event, RLock, Thread
from time import monotonic

from .. import tool_process
from . import wifi_inventory, wifi_sweep


def _radio(adapter):
    return adapter.get("phy") or adapter["interface"]


def _select(adapters, preference, reserved=()):
    if not adapters:
        return [], wifi_inventory.missing_reason()
    adapters = [a for a in adapters if _radio(a) not in reserved]
    usable = [a for a in adapters if not a.get("reason") and (not a.get("phy") or a.get("bands"))]
    if preference == "external":
        external = [a for a in usable if a.get("external")]
        if usable and not external:
            return usable, "No external Wi-Fi adapter available. Using all usable adapters."
        usable = external
    elif preference == "internal":
        usable = [a for a in usable if not a.get("external")]
    elif preference != "all":
        names = preference if isinstance(preference, list) else [preference]
        usable = [a for a in usable if a["interface"] in names]
        adapters = [a for a in adapters if a["interface"] in names]
    if usable:
        return usable, ""
    reason = next((a["reason"] for a in adapters if a.get("reason")), "")
    return [], reason or "No usable Wi-Fi adapter matches the selection."


def _identity(adapter):
    return tuple(adapter.get(key) for key in ("guid", "phy", "mac", "driver", "usb_id"))


def _listener_radios(adapters: list[dict], status: dict) -> set[str]:
    if status.get("running") is False:
        return set()
    names = {
        listener.get("original") or listener.get("interface")
        for listener in status.get("listeners", ())
        if not listener.get("error") and listener.get("running", True)
    }
    return {_radio(adapter) for adapter in adapters if adapter["interface"] in names}


@dataclass
class _Worker:
    adapter: dict
    stop: Event = field(default_factory=Event)
    sweeps: int = 0
    sweep_seconds: float = 0.0
    method: str = ""
    fallback: str = ""
    error: str = ""
    stale: int = 0
    count: int = 0
    freshness: str = ""

    def status(self):
        return dict(
            interface=self.adapter["interface"], label=self.adapter.get("label", ""),
            bands=list(self.adapter.get("bands", [])), method=self.method,
            sweeps=self.sweeps, sweep_seconds=self.sweep_seconds, error=self.error,
            fallback=self.fallback, stale=self.stale, count=self.count, freshness=self.freshness,
        )


class HostRadioService:
    def __init__(self, ctx):
        self._ctx = ctx
        self._control = RLock()
        self._lock = RLock()
        self._closed = False
        self._stop = None
        self._session_id = None
        self._workers = {}
        self._manual = {}
        self._owned = []
        self._reserved = set()
        self._reason = ""
        self._fallback = ""

    def adapters(self) -> list[dict]:
        return wifi_inventory.wifi_adapters()

    def status(self) -> dict:
        with self._lock:
            return dict(
                ok=not self._reason, reason=self._reason, running=self._stop is not None,
                active=True, session_id=self._session_id, selected=list(self._workers),
                fallback=self._fallback, workers=[w.status() for w in self._workers.values()],
            )

    def start(self, session_id: str | None, request: dict) -> dict:
        with self._control:
            if self._closed:
                return {"ok": False, "reason": "Host radio service is closed."}
            if self._stop is not None:
                return self.status()
            options = request.get("hostradio", request) if isinstance(request, dict) else None
            if not isinstance(options, dict):
                return {"ok": False, "reason": "Expected host radio options."}
            options = dict(options)
            wifi = options.get("wifi", True) is True
            deep = options.get("deep_scan") is True
            if wifi and (
                options.get("wifi_pause", 0) not in (0, 1, 3, 10)
                or options.get("min_rssi", -100) not in (-100, -90, -85, -80, -70)
                or options.get("wifi_bands", "all") not in ("all", "2.4", "5", "6", "5+6")
            ):
                return {"ok": False, "reason": "Invalid Wi-Fi pause, signal threshold or bands."}
            if self._manual:
                return {"ok": False, "reason": "A Wi-Fi sweep is in progress."}
            services = {}
            for key, requested in (("host_ble", options.get("ble") is True), ("deepscan", deep)):
                if requested:
                    services[key] = self._ctx.service(key)
                    if services[key] is None:
                        return {"ok": False, "reason": f"{key} not built"}
            if not wifi and not services:
                return {"ok": False, "reason": "No host radio source selected."}
            adapters = self.adapters() if wifi or deep else []
            preference = options.get("wifi_adapters", "all")
            if wifi:
                selected, reason = _select(adapters, preference)
                if not selected:
                    return {"ok": False, "reason": reason}
            inventory = adapters
            name = options.get("deep_scan_adapter", "auto")
            if deep and name != "auto":
                if not any(a["interface"] == name for a in adapters):
                    return {"ok": False, "reason": "Deep scan adapter not found."}
                # DeepScan accepts only a plan and an inventory. Keep every band visible
                # while excluding other external radios from a named request.
                inventory = [
                    dict(a, reason="Another adapter was selected for deep scan.")
                    if a.get("external") and a["interface"] != name and not a.get("reason") else a
                    for a in adapters
                ]
            reserved = set()
            for key, service in services.items():
                result = service.status()
                if result.get("running"):
                    if key == "deepscan":
                        reserved = _listener_radios(adapters, result)
                    continue
                args = () if key == "host_ble" else (options.get("deep_scan_plan", "balanced"), inventory)
                try:
                    result = service.start(*args)
                except (OSError, RuntimeError, ValueError):
                    result = {"ok": False, "reason": f"Could not start {key}."}
                if result is False or isinstance(result, dict) and not result.get("ok", True):
                    self.stop()
                    return result or {"ok": False, "reason": f"Could not start {key}."}
                self._owned.append(service)
                if key == "deepscan":
                    if not isinstance(result, dict) or "listeners" not in result:
                        result = service.status()
                    reserved = _listener_radios(adapters, result)
            if wifi and reserved:
                selected, reason = _select(adapters, preference, reserved)
                if not selected:
                    self.stop()
                    return {"ok": False, "reason": reason}
            with self._lock:
                self._stop = Event()
                self._session_id = session_id
                self._reserved = reserved
                if wifi:
                    self._sync(selected, reason, options)
                    Thread(target=self._refresh, args=(self._stop, options, reserved), daemon=True).start()
                return self.status()

    def _refresh(self, stop, options, reserved):
        while not stop.wait(5):
            with tool_process.for_work(stop):
                selected, reason = _select(self.adapters(), options.get("wifi_adapters", "all"), reserved)
            with self._lock:
                if not stop.is_set():
                    self._sync(selected, reason, options)

    def _sync(self, selected, reason, options):
        self._reason = "" if selected else reason
        self._fallback = reason if selected else ""
        current = {a["interface"]: a for a in selected}
        for name, worker in list(self._workers.items()):
            if name not in current or _identity(current[name]) != _identity(worker.adapter):
                worker.stop.set()
                self._workers.pop(name)
            else:
                worker.adapter = current[name]
        for index, (name, adapter) in enumerate(current.items()):
            if name in self._workers or name in self._manual:
                continue
            worker = self._workers[name] = _Worker(adapter)
            delay = 0.25 * index if adapter.get("external") and options.get("power_guard", True) else 0
            Thread(target=self._run, args=(worker, options, delay), daemon=True).start()

    def _publish(self, stop, rows):
        count = 0
        for row in rows:
            with self._lock:
                if stop.is_set():
                    break
                self._ctx.hub.publish("observation", replace(row, session_id=self._session_id))
                count += 1
        return count

    def _run(self, worker, options, delay):
        scanner = wifi_sweep.Scanner(worker.adapter, worker.stop, direct=options.get("direct_scan") is True)
        minimum = options.get("min_rssi", -100)
        bands = options.get("wifi_bands", "all").split("+")
        hidden = options.get("log_hidden", True)
        pause = options.get("wifi_pause", 0)
        backoff = 0
        while not worker.stop.wait(delay):
            started = monotonic()
            try:
                rows = scanner.sweep()
                count = self._publish(worker.stop, (
                    row for row in rows if row.rssi is not None and row.rssi >= minimum
                    and (hidden or row.name) and ("all" in bands or row.band in bands)
                ))
                error = ""
                backoff = 0
            except wifi_sweep.ScanError as exc:
                count = 0
                error = str(exc)
                backoff = min(10, backoff + 0.5)
            elapsed = monotonic() - started
            with self._lock:
                worker.sweeps += 1
                worker.sweep_seconds = round(elapsed, 3)
                worker.error = error
                worker.count = count
                worker.method = scanner.method
                worker.fallback = scanner.fallback
                worker.stale = scanner.stale
                worker.freshness = scanner.freshness
            delay = max(1.6 - elapsed, pause, backoff)

    def sweep_now(self, adapter) -> dict:
        name = adapter.get("interface") if isinstance(adapter, dict) else adapter
        if not isinstance(name, str) or not name:
            return {"ok": False, "reason": "Choose a Wi-Fi adapter."}
        with self._control, self._lock:
            if self._closed:
                return {"ok": False, "reason": "Host radio service is closed."}
            if name in self._workers or name in self._manual:
                return {"ok": False, "reason": "Wi-Fi adapter is busy."}
            stop = self._manual[name] = Event()
        try:
            with tool_process.for_work(stop):
                selected, reason = _select(self.adapters(), [name], self._reserved)
            if not selected:
                return {"ok": False, "reason": reason}
            if stop.is_set():
                return {"ok": False, "reason": "Wi-Fi sweep cancelled."}
            scanner = wifi_sweep.Scanner(selected[0], stop)
            rows = scanner.sweep()
            count = self._publish(stop, rows)
            if stop.is_set():
                return {"ok": False, "reason": "Wi-Fi sweep cancelled."}
            return dict(ok=True, reason="", count=count, method=scanner.method,
                        fallback=scanner.fallback, stale=scanner.stale, freshness=scanner.freshness,
                        observations=[row.to_json() for row in rows])
        except wifi_sweep.ScanError as exc:
            return {"ok": False, "reason": str(exc)}
        finally:
            with self._lock:
                self._manual.pop(name)

    def stop(self) -> dict:
        with self._control:
            with self._lock:
                if self._stop is not None:
                    self._stop.set()
                    self._stop = None
                for worker in self._workers.values():
                    worker.stop.set()
                for stop in self._manual.values():
                    stop.set()
                self._workers = {}
                self._reserved = set()
                self._session_id = None
                self._reason = self._fallback = ""
            for service in reversed(self._owned):
                service.stop()
            self._owned = []
            return self.status()

    def cancel_all(self) -> None:
        self.stop()

    def close(self) -> None:
        with self._control:
            self._closed = True
            self.stop()


def build(ctx):
    return HostRadioService(ctx)
