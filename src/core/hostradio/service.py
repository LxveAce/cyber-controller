"""Managed Wi-Fi surveys and the host sources selected for a drive."""

from copy import deepcopy
from dataclasses import dataclass, replace
from threading import Condition, Event, Lock, RLock, Thread
from time import monotonic, time
from typing import TYPE_CHECKING

from .. import safety, stop_gate, tool_process
from ..health_monitor import UsbLoad, connection_owners
from ..sdr.owner import Busy, Claim, ReceiverOwner
from . import wifi_inventory, wifi_sweep
from .helper import LocalHelper, negotiate

if TYPE_CHECKING:
    from .deepscan import _Listener

# Deep scan selects from a snapshot. Keep that selection atomic with Wi-Fi claims.
radio_control = RLock()
_owners = ReceiverOwner()
_USB_RETRY_LIMIT = 3
_OPTIONS = {
    "wifi", "wifi_adapters", "wifi_bands", "wifi_pause", "min_rssi", "direct_scan",
    "log_hidden", "power_guard", "ble", "ble_source", "ble_random", "ble_interval",
    "deep_scan", "deep_scan_plan", "deep_scan_adapter", "tshark_path",
}


def _radio(adapter):
    return adapter.get("phy") or (adapter.get("guid") or "").casefold() or adapter["interface"]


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


def _same_usb(original, current):
    return (current.get("external") is True and current["interface"] == original["interface"]
            and bool(original.get("guid") or original.get("mac") or original.get("phy"))
            and _identity(current) == _identity(original))


def _listener_radios(adapters: list[dict], status: dict) -> set[str]:
    names = {
        listener.get("original") or listener.get("interface")
        for listener in status.get("readers", status.get("listeners", ()))
        if listener.get("restoration_uncertain")
        or listener.get("error") == "Adapter restoration uncertain"
        or (status.get("running", True) and not listener.get("error")
            and listener.get("running", True))
    }
    return {_radio(adapter) for adapter in adapters if adapter["interface"] in names}


@dataclass
class _DeepRecord:
    identity: tuple | None
    interface: str
    frames: int | None
    dropped: int | None
    reason: str
    unconfirmed: bool
    pending: "_Listener | None" = None
    managed: bool = False

    @property
    def uncertain(self):
        # A later mode check can settle only the reader that borrowed this adapter.
        if self.pending is not None:
            return self.pending.restoration != "verified"
        return self.unconfirmed

    @property
    def restored(self):
        return self.managed and not self.uncertain

    def status(self):
        uncertain = self.uncertain
        return dict(interface=self.interface, frames=self.frames, dropped=self.dropped,
                    reason=self.reason, uncertain=uncertain,
                    restored=self.managed and not uncertain)


@dataclass
class _Worker:
    adapter: dict
    claim: Claim
    sweeps: int = 0
    sweep_seconds: float = 0.0
    method: str = ""
    fallback: str = ""
    error: str = ""
    stale: int = 0
    count: int = 0
    freshness: str = ""
    power_state: str = "running"
    power_reason: str = ""
    hub: str = ""
    sweeping: bool = False
    since: float = 0
    usb_retries: int = 0
    reconnecting: bool = False
    given_up: str = ""

    @property
    def stop(self):
        return self.claim.cancel

    def check_limit(self, reason):
        if self.usb_retries >= _USB_RETRY_LIMIT and not self.given_up:
            self.given_up = (f"USB recovery stopped after {self.usb_retries} retries this recording. "
                             f"{reason} Use Sweep now to retry by hand.")

    def pause_for_power(self, load, now):
        self.hub = load.hub
        self.power_state = "pausing" if self.sweeping else "paused"
        self.power_reason = load.overload_reason()
        self.since = now
        if not self.sweeping:
            self.check_limit(self.power_reason)

    def finish_sweep(self, error):
        self.sweeping = False
        if self.power_state == "pausing":
            self.power_state = "paused"
            self.since = monotonic()
        elif self.power_state == "resuming":
            self.power_state = "paused" if error else "verifying"
            self.since = monotonic()
        if error or self.power_state == "paused":
            self.check_limit(error or self.power_reason)

    def status(self):
        return dict(
            interface=self.adapter["interface"], label=self.adapter.get("label", ""),
            bands=list(self.adapter.get("bands", [])), method=self.method,
            sweeps=self.sweeps, sweep_seconds=self.sweep_seconds, error=self.given_up or self.error,
            fallback=self.fallback, stale=self.stale, count=self.count, freshness=self.freshness,
            power_state="given_up" if self.given_up else self.power_state,
            power_reason=self.power_reason, hub=self.hub,
            usb_retries=self.usb_retries, given_up=bool(self.given_up),
        )


class HostRadioService:
    def __init__(self, ctx, *, helper: LocalHelper | None = None):
        self._ctx = ctx
        self._backend = negotiate(helper)
        self._lock = RLock()
        self._ready = Condition(self._lock)
        self._lookup = Lock()
        self._adapters: list[dict] | None = None
        self._adapters_at: float | None = None
        self._closed = False
        self._options = None
        self._session_id = None
        self._workers = {}
        # A refresh can replace the worker, but only ending the recording resets its budget.
        self._usb: dict[str, _Worker] = {}
        self._manual = {}
        self._owned = []
        self._reserved = set()
        self._reason = ""
        self._fallback = ""
        self._loads: dict[str, UsbLoad] = {}
        self._earlier: dict[str, UsbLoad] = {}  # the reading each hub's latest one replaced
        self._deep_records: dict[str, _DeepRecord] = {}
        self._drive_listeners = {}
        self._listener_stops = {}
        self._unsubscribe = None
        if hasattr(getattr(ctx, "hub", None), "subscribe"):
            self._unsubscribe = ctx.hub.subscribe("status", self._power_report)

    def _primary(self):
        return next(iter(self._workers), None) or next(iter(self._drive_listeners), None)

    def _shed_listeners(self, load, primary):
        for name, listener in self._drive_listeners.items():
            if (name == primary or name not in load.optional or listener.stop.is_set()
                    or listener.adapter.get("external") is not True):
                continue
            self._listener_stops[name] = load.overload_reason()
            listener.stop.set()

    def _power_report(self, report):
        if report.get("service") != "usb_power":
            return
        with self._ready:
            now = monotonic()
            load = UsbLoad.read(report, now)
            if self._closed or not load:
                return
            previous = self._loads.get(load.hub)
            if previous and previous.observed >= load.observed:
                return
            self._loads[load.hub] = load
            if previous:
                self._earlier[load.hub] = previous
            if self._options is None or not self._options["power_guard"]:
                return
            room = load.headroom(now)
            primary = self._primary()
            if room is not None and room < 0:
                self._shed_listeners(load, primary)
            checking = self._trial_pending(load.hub)
            for name, worker in self._workers.items():
                if (worker.hub == load.hub and worker.power_state in ("resuming", "manual")
                        and not worker.sweeping and not load.confirms(previous, name, now)):
                    worker.power_state = "paused"
                if (worker.adapter.get("external") is not True or (worker.stop.is_set() and not worker.given_up)
                        or load.observed < worker.since or name not in load.optional
                        or room is None):
                    continue
                if room < 0:
                    if name != primary:
                        worker.pause_for_power(load, now)
                        if worker.given_up:
                            self._ready.notify_all()
                    continue
                if worker.hub != load.hub:
                    continue
                if worker.power_state == "verifying":
                    worker.power_state = "restored"
                    self._ready.notify_all()
                elif worker.power_state == "paused" and not checking and load.fits(name, now):
                    # One trial at a time. Its draw must be in the next measured total.
                    checking = not worker.given_up
                    if load.confirms(previous, name, now) and previous.observed >= worker.since:
                        worker.power_state = "manual" if worker.given_up else "resuming"
                        self._ready.notify_all()

    def _confirmed(self, worker, now) -> bool:
        """Whether both readings that allow a retry still hold. The first can expire between the
        scheduling of the retry and its run."""
        return self._loads[worker.hub].confirms(
            self._earlier.get(worker.hub), worker.adapter["interface"], now)

    def _trial_pending(self, hub):
        return any(w.hub == hub and w.power_state in ("resuming", "verifying")
                   for w in self._workers.values())

    def _power_status(self):
        now = monotonic()
        hubs = []
        for load in self._loads.values():
            row = load.status(now)
            row["resume_ma"] = {name: load.optional.get(name) for name, w in self._workers.items()
                                if w.hub == load.hub}
            hubs.append(row)
        listeners = {}
        for name, reason in self._listener_stops.items():
            thread = self._drive_listeners[name].thread
            stopped = thread is not None and not thread.is_alive()
            listeners[name] = dict(state="stopped" if stopped else "stopping", reason=reason)
        return dict(enabled=(self._options or {}).get("power_guard", True),
                    primary=self._primary(), hubs=hubs, listeners=listeners)

    def cached_adapters(self) -> tuple[float | None, list[dict]]:
        with self._lock:
            adapters = deepcopy(self._adapters or [])
            for adapter in adapters:
                if self._pending_restoration(adapter) and not adapter.get("reason"):
                    adapter["reason"] = "Adapter restoration unconfirmed"
            return self._adapters_at, adapters

    def _remember_adapters(self, adapters):
        self._adapters = deepcopy(adapters)
        self._adapters_at = time()
        self._check_restoration(adapters)

    def adapters(self, *, refresh: bool = False) -> list[dict]:
        if refresh is not True:
            return self.cached_adapters()[1]
        with radio_control:
            with self._lookup:
                adapters = wifi_inventory.wifi_adapters()
            with self._lock:
                self._remember_adapters(adapters)
                self._sync()
        return adapters

    def _check_restoration(self, adapters):
        inventory = {a["interface"]: a for a in adapters}
        for name, record in self._deep_records.items():
            adapter = inventory.get(name, {})
            record.managed = bool(
                (adapter.get("guid") or adapter.get("mac"))
                and record.identity == _identity(adapter)
                and adapter.get("type") == "managed" and not adapter.get("reason"))

    def _pending_restoration(self, adapter):
        record = self._deep_records.get(adapter["interface"])
        return (record is not None and not record.restored
                and record.identity == _identity(adapter))

    def _stop_deep(self, service, inventory):
        try:
            before = service.status()
        finally:
            after = service.stop() or {}
        with self._lock:
            # Finished readers leave the live list as soon as their claims are released.
            listeners = after.get("readers", before.get("listeners", []))
            for index, row in enumerate(listeners):
                name = row.get("original") or row["interface"]
                listener = self._drive_listeners.get(name)
                reason = (self._listener_stops.get(name) or row.get("pause_reason")
                          or row.get("error"))
                if "restoration_uncertain" in row:
                    uncertain = row["restoration_uncertain"]
                else:
                    limited = (index == len(listeners) - 1
                               and before.get("cap", len(listeners)) < len(listeners))
                    reason = reason or before.get("error") or ("CPU load limit" if limited else "")
                    uncertain = (after.get("running") is not False
                                 or after.get("error") == "Adapter restoration uncertain"
                                 or row.get("error") == "Adapter restoration uncertain")
                self._deep_records[name] = _DeepRecord(
                    identity=inventory.get(name), interface=name,
                    frames=row.get("frames"), dropped=row.get("dropped"),
                    reason=reason or "Drive stopped", unconfirmed=uncertain,
                    pending=listener if uncertain else None)
            self._drive_listeners = {}
            self._listener_stops = {}

    def _listeners(self, adapters):
        lookup = getattr(self._ctx, "service", None)
        deep = lookup("deepscan") if lookup else None
        reserved = _listener_radios(adapters, deep.status()) if deep else set()
        reserved.update(_radio(a) for a in adapters if self._pending_restoration(a))
        return reserved

    def status(self) -> dict:
        manager = getattr(self._ctx, "device_manager", None)
        ports = None
        if manager is not None and hasattr(manager, "_conn_owners"):
            from ...config.settings import saved_serial_port

            connected, uses = connection_owners(manager)
            saved = saved_serial_port()
            if saved and (not saved.isprintable() or len(saved) > 64):
                saved = None
            ports = dict(next_start=saved, connections=[
                dict(port=name, owners=names, connected=connected.get(name, False))
                for name, names in uses.items()])
        with self._lock:
            owners = {}
            for adapter in self._adapters or ():
                owner = _owners.owner_of(_radio(adapter))
                if owner:
                    owners[adapter["interface"]] = owner
            return dict(
                ok=not self._reason, reason=self._reason, running=self._options is not None,
                service=self._backend.status(), owners=owners,
                adapters_checked=self._adapters is not None,
                active=True, session_id=self._session_id, selected=list(self._workers),
                fallback=self._fallback, workers=[w.status() for w in self._workers.values()],
                power=self._power_status(), ports=ports,
                deep_records=[row.status() for row in self._deep_records.values()],
            )

    def _overtaken(self, stopped):
        """The refusal of a start that STOP ALL came after, or None."""
        if stopped is None or not stopped():
            return None
        if not self._owned:
            return {"ok": False, "reason": safety.STOPPED_FIRST.format("radio scan")}
        self.stop()
        return {"ok": False, "reason": ("STOP ALL was pressed while the radios started. "
                                        "They were told to stop.")}

    def start(self, session_id: str | None, request: dict, *, stopped=None) -> dict:
        with radio_control:
            if self._closed:
                return {"ok": False, "reason": "Host radio service is closed."}
            options = request.get("hostradio", request) if isinstance(request, dict) else None
            if (not isinstance(options, dict) or options.keys() - _OPTIONS
                    or "hostradio" in request and len(request) != 1):
                return {"ok": False, "reason": "Expected host radio options."}
            flags = ("wifi", "ble", "deep_scan", "direct_scan", "log_hidden", "power_guard")
            if any(type(options[k]) is not bool for k in flags if k in options):
                return {"ok": False, "reason": "Choose which host radios to use."}
            options = dict(options)
            options.setdefault("power_guard", True)
            wifi = options.get("wifi", True) is True
            deep = options.get("deep_scan") is True
            if deep and options.get("deep_scan_plan", "balanced") not in ("balanced", "flock"):
                return {"ok": False, "reason": "Invalid deep scan plan."}
            if wifi and (
                options.get("wifi_pause", 0) not in (0, 1, 3, 10)
                or options.get("min_rssi", -100) not in (-100, -90, -85, -80, -70)
                or options.get("wifi_bands", "all") not in ("all", "2.4", "5", "6", "5+6")
            ):
                return {"ok": False, "reason": "Invalid Wi-Fi pause, signal threshold or bands."}
            if self._options is not None:
                if session_id != self._session_id:
                    return dict(ok=False, reason="Host radio is in use.", session_id=self._session_id)
                return self.status()
            if self._manual:
                return {"ok": False, "reason": "A Wi-Fi sweep is in progress."}
            # The radios are free, so what is on when this raises is of this start alone.
            try:
                services = {}
                for key, requested in (("host_ble", options.get("ble") is True), ("deepscan", deep)):
                    if requested:
                        services[key] = self._ctx.service(key)
                        if services[key] is None:
                            return {"ok": False, "reason": f"{key} not built"}
                if not wifi and not services:
                    return {"ok": False, "reason": "No host radio source selected."}
                adapters = self.adapters(refresh=True) if wifi or deep else []
                preference = options.get("wifi_adapters", "all")
                busy = {_radio(a) for a in adapters
                        if _owners.owner_of(_radio(a)) or self._pending_restoration(a)}
                if wifi:
                    selected, reason = _select(adapters, preference, busy | self._listeners(adapters))
                    if not selected:
                        return {"ok": False, "reason": reason}
                inventory = [a for a in adapters if _radio(a) not in busy]
                if deep and busy and not inventory:
                    return {"ok": False, "reason": "Wi-Fi adapter is busy."}
                name = options.get("deep_scan_adapter", "auto")
                if deep and name != "auto":
                    if not any(a["interface"] == name for a in inventory):
                        return {"ok": False, "reason": "Deep scan adapter not found."}
                    # DeepScan accepts only a plan and an inventory. Keep every band visible
                    # while excluding other external radios from a named request.
                    inventory = [
                        dict(a, reason="Another adapter was selected for deep scan.")
                        if a.get("external") and a["interface"] != name and not a.get("reason") else a
                        for a in inventory
                    ]
                reserved = set()
                for key, service in services.items():
                    result = service.status()
                    if result.get("running"):
                        if key == "deepscan":
                            reserved = _listener_radios(adapters, result)
                        continue
                    # The list of adapters and each start can take seconds, while STOP ALL waits
                    # for this lock.
                    if refusal := self._overtaken(stopped):
                        return refusal
                    late = False
                    try:
                        if key == "host_ble":
                            with stop_gate.beginning(stopped) as late:
                                result = late or service.start()
                        else:
                            asks = {} if stopped is None else {"stopped": stopped}
                            result = service.start(options.get("deep_scan_plan", "balanced"), inventory, **asks)
                    except (OSError, RuntimeError, ValueError):
                        result = {"ok": False, "reason": f"Could not start {key}."}
                    if late:
                        return self._overtaken(stopped)
                    if result is False or isinstance(result, dict) and not result.get("ok", True):
                        refusal = self._overtaken(stopped) if self._owned else None
                        self.stop()
                        return refusal or result or {"ok": False, "reason": f"Could not start {key}."}
                    identities = None
                    if key == "deepscan":
                        identities = {a["interface"]: _identity(a) for a in inventory}
                    self._owned.append((service, identities))
                    if key == "deepscan":
                        with self._lock:
                            self._deep_records = {name: row for name, row in self._deep_records.items()
                                                  if not row.restored}
                            # Keep the exact cancellation handles from this drive, never a later
                            # listener that reused an interface name.
                            self._drive_listeners = {
                                w.adapter["interface"]: w for w in getattr(service, "_listeners", ())
                            }
                        if not isinstance(result, dict) or "listeners" not in result:
                            result = service.status()
                        reserved = _listener_radios(adapters, result)
                with stop_gate.beginning(stopped) as late:
                    if not late:
                        with self._lock:
                            self._options = options
                            self._session_id = session_id
                            self._reserved = reserved
                            self._sync()
                            if options["power_guard"] and self._drive_listeners:
                                now = monotonic()
                                for load in self._loads.values():
                                    if (load.headroom(now) or 0) < 0:
                                        self._shed_listeners(load, self._primary())
                            reason = self._reason
                if late:
                    return self._overtaken(stopped)
                if not reason:
                    return self.status()
                self.stop()
                return {"ok": False, "reason": reason}
            except BaseException:
                self._stop()
                raise

    def _other_usb_name(self, adapter):
        for name, old in self._usb.items():
            if name == adapter["interface"]:
                continue
            if (_radio(old.adapter) == _radio(adapter)
                    or adapter.get("mac") and old.adapter.get("mac") == adapter["mac"]):
                return True
        return False

    def _sync(self, retried=None) -> None:
        options = self._options
        if options is None or options.get("wifi", True) is not True:
            return
        reserved = self._reserved | self._listeners(self._adapters)
        selected, reason = _select(self._adapters, options.get("wifi_adapters", "all"), reserved)
        self._reason = "" if selected else reason
        self._fallback = reason if selected else ""
        current = {a["interface"]: a for a in selected}
        for name, worker in list(self._workers.items()):
            if (name not in current or _identity(current[name]) != _identity(worker.adapter)
                    or (name in self._usb and current[name].get("external") is not True)):
                worker.stop.set()
                self._ready.notify_all()
                self._workers.pop(name)
            else:
                worker.adapter = current[name]
        for index, (name, adapter) in enumerate(current.items()):
            if name in self._workers or name in self._manual:
                continue
            if self._other_usb_name(adapter):
                continue
            previous = self._usb.get(name)
            if previous:
                if not _same_usb(previous.adapter, adapter):
                    self._reason = "USB adapter changed. Check the original adapter."
                    continue
                if previous is not retried:
                    previous.check_limit("Adapter disconnected.")
                if previous.given_up:
                    if previous.power_state == "manual":
                        previous.power_state = "paused"
                        previous.since = monotonic()
                    self._workers[name] = previous
                    continue
            try:
                claim = _owners.claim(_radio(adapter), "drive")
            except Busy:
                continue
            worker = self._workers[name] = _Worker(adapter, claim, since=monotonic())
            if adapter.get("external") is True:
                if previous:
                    worker.usb_retries = previous.usb_retries
                    worker.reconnecting = previous is not retried
                    if previous.power_state in ("paused", "pausing", "resuming", "verifying"):
                        worker.hub = previous.hub
                        worker.power_reason = previous.power_reason
                        worker.power_state = "verifying" if previous is retried else "paused"
                self._usb[name] = worker
            guarded = adapter.get("external") is True and options["power_guard"]
            if guarded and name != next(iter(self._workers)):
                load = max((item for item in self._loads.values() if name in item.optional),
                           key=lambda item: item.observed, default=None)
                if load and (load.headroom(worker.since) or 0) < 0:
                    worker.pause_for_power(load, worker.since)
            delay = 0.25 * index if guarded else 0
            try:
                Thread(target=self._run, args=(worker, options, delay), daemon=True).start()
            except RuntimeError:
                self._workers.pop(name)
                _owners.release(claim)
                self._reason = "Could not start the Wi-Fi worker."
                return
        if selected and not self._workers and not self._reason:
            self._reason = "Wi-Fi adapter is busy."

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
        try:
            self._scan(worker, options, delay)
        finally:
            _owners.release(worker.claim)
            if worker.stop.is_set():
                with radio_control, self._lock:
                    self._sync()

    def _scan(self, worker, options, delay):
        scanner = self._backend.scanner(worker.adapter, worker.stop, direct=options.get("direct_scan") is True)
        minimum = options.get("min_rssi", -100)
        bands = options.get("wifi_bands", "all").split("+")
        hidden = options.get("log_hidden", True)
        pause = options.get("wifi_pause", 0)
        backoff = 0
        while not worker.stop.wait(delay):
            with self._ready:
                self._ready.wait_for(lambda: worker.stop.is_set() or worker.given_up
                                    or worker.power_state not in ("paused", "verifying"))
                if worker.stop.is_set() or worker.given_up:
                    break
                if worker.power_state == "resuming" and not self._confirmed(worker, monotonic()):
                    worker.power_state = "paused"
                    delay = 0
                    continue
                retry = worker.adapter.get("external") is True and (
                    worker.reconnecting or bool(worker.error) or worker.power_state == "resuming")
                if retry:
                    worker.usb_retries += 1
                    worker.reconnecting = False
                worker.sweeping = True
            started = monotonic()
            attempted = False
            try:
                if retry:
                    with tool_process.for_work(worker.stop), self._lookup:
                        inventory = wifi_inventory.wifi_adapters()
                    with self._lock:
                        if worker.stop.is_set():
                            return
                        if worker.power_state == "pausing" or (
                                worker.power_state == "resuming"
                                and not self._confirmed(worker, monotonic())):
                            raise wifi_sweep.ScanError("USB headroom no longer confirmed.")
                    if not any(_same_usb(worker.adapter, a) and not a.get("reason") for a in inventory):
                        raise wifi_sweep.ScanError("USB adapter unavailable or changed.")
                attempted = True
                rows = scanner.sweep()
                count = self._publish(worker.stop, (
                    row for row in rows if row.rssi is not None and row.rssi >= minimum
                    and (hidden or row.name) and ("all" in bands or row.band in bands)
                ))
                error = ""
                backoff = 0
            except wifi_sweep.ScanError as exc:
                count = 0
                error = str(exc) or "Wi-Fi sweep failed."
                backoff = min(10, backoff + 0.5)
            elapsed = monotonic() - started
            with self._lock:
                worker.finish_sweep(error)
                if attempted:
                    worker.sweeps += 1
                    worker.sweep_seconds = round(elapsed, 3)
                worker.error = error
                worker.count = count
                worker.method = scanner.method
                worker.fallback = scanner.fallback
                worker.stale = scanner.stale
                worker.freshness = scanner.freshness
                if worker.given_up:
                    return
            delay = max(1.6 - elapsed, pause, backoff)

    def sweep_now(self, adapter, *, stopped=None) -> dict:
        name = adapter.get("interface") if isinstance(adapter, dict) else adapter
        if not isinstance(name, str) or not name.strip():
            return {"ok": False, "reason": "Choose a Wi-Fi adapter."}
        with radio_control, self._lock:
            if self._closed:
                return {"ok": False, "reason": "Host radio service is closed."}
            retry = self._workers.get(name)
            if name in self._manual or (retry and not retry.given_up):
                return {"ok": False, "reason": "Wi-Fi adapter is busy."}
            stop = self._manual[name] = Event()
        claim = None
        resumed = None
        try:
            if stopped is not None and stopped():
                return {"ok": False, "reason": safety.STOPPED_FIRST.format("sweep")}
            # A rejected one-off request must not reconfigure an active drive.
            with tool_process.for_work(stop), self._lookup:
                adapters = wifi_inventory.wifi_adapters()
            with radio_control, self._lock:
                if stop.is_set():
                    return {"ok": False, "reason": "Wi-Fi sweep cancelled."}
                if self._options is None:
                    self._remember_adapters(adapters)
                selected, reason = _select(adapters, [name], self._reserved | self._listeners(adapters))
                if not selected:
                    return {"ok": False, "reason": reason}
                if isinstance(adapter, dict) and not adapter.items() <= selected[0].items():
                    return {"ok": False, "reason": "Choose an adapter from this computer."}
                if self._other_usb_name(selected[0]) or (name in self._usb and not retry):
                    return {"ok": False, "reason": "USB adapter changed or busy."}
                if retry:
                    if self._workers.get(name) is not retry or not _same_usb(retry.adapter, selected[0]):
                        return {"ok": False, "reason": "USB adapter changed or busy."}
                    if retry.power_state not in ("running", "restored") and (
                            retry.power_state != "manual" or not self._confirmed(retry, monotonic())
                            or self._trial_pending(retry.hub)):
                        return {"ok": False, "reason": "Wait for confirmed USB headroom."}
                try:
                    claim = _owners.claim(_radio(selected[0]), "sweep")
                except Busy:
                    return {"ok": False, "reason": "Wi-Fi adapter is busy."}
                if retry:
                    retry.sweeping = True
                    if retry.power_state == "manual":
                        retry.power_state = "resuming"
            if stop.is_set():
                return {"ok": False, "reason": "Wi-Fi sweep cancelled."}
            scanner = self._backend.scanner(selected[0], stop)
            rows = scanner.sweep()
            count = self._publish(stop, rows)
            if stop.is_set():
                return {"ok": False, "reason": "Wi-Fi sweep cancelled."}
            resumed = retry
            return dict(ok=True, reason="", count=count, method=scanner.method,
                        fallback=scanner.fallback, stale=scanner.stale, freshness=scanner.freshness,
                        observations=[row.to_json() for row in rows])
        except wifi_sweep.ScanError as exc:
            return {"ok": False, "reason": str(exc)}
        finally:
            with radio_control, self._lock:
                if claim is not None:
                    _owners.release(claim)
                    if retry:
                        if resumed and not stop.is_set():
                            retry.given_up = ""
                        retry.finish_sweep(retry.given_up)
                        if not retry.given_up and self._workers.get(name) is retry:
                            self._workers.pop(name)
                self._manual.pop(name)
                self._sync(resumed)

    def _stop(self) -> list[str]:
        """Stop what is owned and give the reasons of the inputs that have not stopped."""
        with radio_control:
            with self._lock:
                self._options = None
                for worker in self._workers.values():
                    worker.stop.set()
                self._ready.notify_all()
                for stop in self._manual.values():
                    stop.set()
                self._workers = {}
                self._usb = {}
                self._reserved = set()
                self._session_id = None
                self._reason = self._fallback = ""
            reasons = []
            for service, inventory in reversed(self._owned):
                if inventory is not None:
                    # A deep scan also answers `ok` false for an older error after a clean stop.
                    self._stop_deep(service, inventory)
                    continue
                answer = service.stop()
                if isinstance(answer, dict) and answer.get("ok") is False:
                    reasons.append(answer.get("reason") or "A host radio input did not stop.")
            self._owned = []
            return reasons

    def _answer(self, reasons):
        # Only this answer says so: a stored status reason would refuse the next drive.
        return dict(self.status(), ok=not reasons, reason=" ".join(reasons))

    def stop(self) -> dict:
        with radio_control:
            return self._answer(self._stop())

    def stop_session(self, session_id: str | None, *, ble: bool) -> dict:
        """The stop asked by a run, which leaves the radios of another run alone. With `ble` it
        also tells of a scan that someone else asked to stop and that has not stopped."""
        with radio_control:
            live = self._options is not None and self._session_id == session_id
            reasons = self._stop() if live else []
            scanner = self._ctx.service("host_ble") if ble else None
            still = scanner.unstopped() if scanner is not None else ""
            if still and still not in reasons:
                reasons.append(still)
            return self._answer(reasons)

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        return self._options is not None or bool(self._manual)

    def cancel_all(self) -> None:
        self.stop()

    def close(self) -> None:
        with radio_control:
            self._closed = True
            if self._unsubscribe:
                self._unsubscribe()
                self._unsubscribe = None
            self.stop()


def build(ctx, *, helper: LocalHelper | None = None):
    if helper is None:
        helper = getattr(ctx, "hostradio_helper", None)
    return HostRadioService(ctx, helper=helper)
