"""Passive Wi-Fi capture on spare adapters."""

import json
import math
import os
import shutil
import socket
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from threading import Event, RLock, Thread, current_thread

import psutil

from src.config.settings_schema import rejected_in

from .. import local_paths, safety, stop_gate, tool_process
from ..field.observation import Observation
from ..field.radio_units import band_of, channel_to_mhz, mhz_to_channel
from ..field.security import SecurityLabel
from ..field.source import SourceRef
from ..resources import resource_path
from ..sdr.owner import Busy, Claim, Overtaken
from . import recovery, service
from .frame_rules import FrameRules
from .wifi_sweep import security_from_elements

_DRIVERS = frozenset({"mt7921u", "mt7925u", "mt76x2u", "mt76x0u",
                      "rtw88_8822bu", "rtw88_8821cu", "ath9k_htc"})
_FIELDS = ("frame.time_epoch", "wlan.fc.type_subtype", "wlan.da", "wlan.sa",
           "wlan.bssid", "wlan_radio.frequency", "radiotap.dbm_antsignal",
           "wlan.ssid", "wlan.fc.protected", "frame")
_PRIORITY = (11, 6, 1)
_MAX_READERS = 3
_CPU_LIMIT = 25
_RECOVERY_CPU = 15
_RECOVERY_SAMPLES = 3
_SAMPLE_SECONDS = 10
_FIVE = (36, 40, 44, 48, 52, 56, 60, 64, 100, 104, 108, 112, 116,
         120, 124, 128, 132, 136, 140, 144, 149, 153, 157, 161, 165)
_SUBTYPES = {0x04: 0x40, 0x05: 0x50, 0x08: 0x80, 0x0A: 0xA0,
             0x0C: 0xC0, 0x0D: 0xD0, 0x20: 0x08, 0x28: 0x88}


def _tshark(ctx) -> tuple[str | None, str]:
    loaded = ctx.load_settings()
    if rejected_in(loaded, "hostradio.tshark_path"):
        return None, "Configured TShark path is invalid"
    hostradio = loaded.get("hostradio", {}) if isinstance(loaded, dict) else {}
    configured = hostradio.get("tshark_path", "") if isinstance(hostradio, dict) else ""
    if configured != "":
        if not isinstance(configured, str) or len(configured) > 4096:
            return None, "Configured TShark path is invalid"
        path = local_paths.program_path(configured, "tshark")
        if path is None or not path.is_file():
            return None, "Configured TShark path is invalid"
        probe = tool_process.capture(
            tool_process.Command([configured, "--version"], tool_process.Touch.COMPUTER), whole=3)
        if probe.code or not probe.seen_gone or not probe.stdout.startswith("TShark "):
            return None, "Configured TShark did not answer"
        return configured, ""
    found = shutil.which("tshark")
    if found and (not local_paths.is_local_path(found, on_windows=sys.platform == "win32")
                  or Path(found).name.lower() not in ("tshark", "tshark.exe")):
        return None, "TShark path is invalid"
    return (found, "") if found else (None, "tshark is unavailable")


def _watch_makers(ctx) -> tuple[str, ...]:
    loaded = ctx.load_settings()
    alerts = loaded.get("alerts", {}) if isinstance(loaded, dict) else {}
    watch = alerts.get("watch", ()) if isinstance(alerts, dict) else ()
    if not isinstance(watch, (list, tuple)):
        watch = ()
    with open(resource_path("src", "config", "alerts", "categories.json"), encoding="utf-8") as stream:
        families = json.load(stream)["maker_families"]
    names = [row["contains"] for row in families if isinstance(row.get("contains"), str)]
    return tuple(names + [name for name in watch if isinstance(name, str)])


def _default_route() -> set[str]:
    try:
        lines = Path("/proc/net/route").read_text(encoding="ascii").splitlines()[1:]
    except OSError:
        return set()
    return {parts[0] for line in lines if len(parts := line.split()) > 3
            and parts[1] == "00000000" and int(parts[3], 16) & 1}


def _capability(path: str, bit: int) -> bool:
    if not hasattr(os, "getxattr"):
        return False
    try:
        value = os.getxattr(path, "security.capability")
    except OSError:
        return False
    return len(value) >= 12 and bool(int.from_bytes(value[4:8], "little") & (1 << bit))


def _privilege(iw: str, tshark: str) -> str:
    dumpcap = str(Path(tshark).with_name("dumpcap"))
    missing = []
    if not _capability(iw, 12):
        missing.append("CAP_NET_ADMIN on iw")
    if not _capability(dumpcap, 13):
        missing.append("CAP_NET_RAW on dumpcap")
    return "needs privilege: " + ", ".join(missing) if missing else ""


def _eligible(adapter: dict, routes: set[str], windows: bool) -> str:
    if not adapter.get("external"):
        return "Built-in: always scans normally"
    if adapter.get("reason") or adapter.get("type") != "managed":
        return adapter.get("reason") or "Adapter is not managed"
    if adapter.get("connected") or adapter.get("interface") in routes:
        return "Connected to a network: left alone"
    if adapter.get("busy") or service._owners.owner_of(service._radio(adapter)):
        return "Wi-Fi adapter is busy."
    if not windows and adapter.get("driver") not in _DRIVERS:
        return "No monitor mode in this driver"
    if not windows and not adapter.get("monitor"):
        return "No monitor mode in this driver"
    return ""


def _allocate(adapters: list[dict], preference: str, cap: int, routes: set[str],
              windows: bool) -> tuple[list[dict], dict[str, str]]:
    reasons = {a["interface"]: _eligible(a, routes, windows) for a in adapters}
    bands = set().union(*(set(a.get("bands", ())) for a in adapters)) if adapters else set()
    usable = [a for a in adapters if not reasons[a["interface"]]]
    if preference != "auto":
        usable = [a for a in usable if a["interface"] == preference]
        if not usable and preference not in reasons:
            reasons[preference] = "Adapter not found"
    def safe(managed):
        remaining = set().union(*(set(a.get("bands", ())) for a in managed
                                  if not a.get("reason") and a.get("type") == "managed"
                                  and not a.get("connected"))) if managed else set()
        return bands <= remaining
    order = {a["interface"]: n for n, a in enumerate(adapters)}
    usable.sort(key=lambda a: ("6" in a.get("bands", ()),
                               "alfa" in a.get("label", "").lower(), order[a["interface"]]))
    selected = []
    for adapter in usable:
        managed = [a for a in adapters if a not in selected and a is not adapter]
        if safe(managed) and len(selected) < cap:
            selected.append(adapter)
        else:
            reasons[adapter["interface"]] = "Needed to keep its bands scanned"
    return selected, reasons


def _steps(plan: str, bands: set[str], *, split=False, rotation=0) -> list[tuple[int, int]]:
    steps = [(channel_to_mhz(ch, "2.4"), 250) for ch in _PRIORITY] if "2.4" in bands else []
    if plan == "flock":
        steps *= 4
    if "2.4" in bands:
        steps += [(channel_to_mhz(ch, "2.4"), 110) for ch in range(1, 12) if ch not in _PRIORITY]
    if plan == "balanced" and "5" in bands:
        channels = _FIVE if split else (_FIVE[rotation % len(_FIVE)],
                                        _FIVE[(rotation + 1) % len(_FIVE)])
        steps += [(channel_to_mhz(ch, "5"), 150) for ch in channels]
    if split and "6" in bands:
        steps += [(channel_to_mhz(ch, "6"), 150) for ch in range(5, 230, 16)]
    return [(mhz, dwell) for mhz, dwell in steps if mhz is not None][:64]


def _split_steps(adapters: list[dict], plan: str) -> dict[str, list[tuple[int, int]]]:
    assigned = {adapter["interface"]: [] for adapter in adapters}
    load = {name: 0 for name in assigned}
    bands = set().union(*(set(a.get("bands", ())) for a in adapters))
    priority = min((a for a in adapters if "2.4" in a.get("bands", ())),
                   key=lambda a: (len(a.get("bands", ())), adapters.index(a)), default=None)
    priority_frequencies = {channel_to_mhz(ch, "2.4") for ch in _PRIORITY}
    for frequency, dwell in _steps(plan, bands, split=True):
        candidates = [a for a in adapters if band_of(frequency) in a.get("bands", ())]
        chosen = priority if frequency in priority_frequencies else min(
            candidates, key=lambda a: (load[a["interface"]], len(a.get("bands", ())), adapters.index(a)))
        assigned[chosen["interface"]].append((frequency, dwell))
        load[chosen["interface"]] += dwell + 30
    return assigned


def _parse_line(line: str, interface: str) -> tuple[dict, float] | None:
    parts = line.rstrip("\r\n").split("\t")
    if len(parts) != len(_FIELDS):
        return None
    try:
        stamp = float(parts[0])
        reported = int(parts[1], 0)
        subtype = _SUBTYPES.get(reported, reported)
        frequency = int(parts[5])
        rssi = int(parts[6])
        raw = bytes.fromhex(parts[9].replace(":", ""))
    except (ValueError, OverflowError):
        return None
    if (not math.isfinite(stamp) or stamp < 0 or len(raw) < 24
            or not -127 <= rssi <= 0 or not band_of(frequency)):
        return None
    if subtype not in (0x80, 0x40, 0x50, 0xD0, 0xC0, 0xA0, 0x08, 0x88):
        return None
    try:
        radiotap = int.from_bytes(raw[2:4], "little")
        if radiotap < 8 or radiotap > len(raw) - 24:
            return None
        header = raw[radiotap:radiotap + 24]
        if len(header) < 24 or header[1] & 3:
            return None
        ie_start = radiotap + 24 + (12 if subtype in (0x80, 0x50) else 0)
        ies = raw[ie_start:] if subtype in (0x80, 0x50, 0x40) else b""
        if len(ies) > 1024:
            ies = b""
        protected = parts[8] in ("1", "True", "true")
        if header[0] != subtype:
            return None
        # Beacons and probe responses never set the Protected Frame bit; their privacy bit is in
        # the capability field after the timestamp and beacon interval.
        fixed = raw[radiotap + 24:radiotap + 36]
        capability = (int.from_bytes(fixed[10:12], "little")
                      if subtype in (0x80, 0x50) and len(fixed) == 12 else None)
        frame = {"subtype": subtype, "addr1": parts[2], "addr2": parts[3],
                 "addr3": parts[4], "freq_mhz": frequency,
                 "channel": mhz_to_channel(frequency), "rssi": rssi,
                 "ssid": parts[7], "protected": protected, "capability": capability,
                 "ies": ies,
                 "raw_hex": raw[:1024].hex(),
                 "source": SourceRef("deepscan", interface, air=True)}
        return frame, stamp
    except (ValueError, IndexError):
        return None


def _observation(frame: dict, stamp: float) -> Observation | None:
    if frame["subtype"] not in (0x80, 0x50):
        return None
    address = frame["addr3"]
    if len(address) != 17:
        return None
    try:
        capability = frame["capability"]
        auth = "" if capability is None else security_from_elements(frame["ies"], capability)
        return Observation.wifi(
            address=address.upper(), name=frame["ssid"][:32], security=SecurityLabel.of(auth),
            channel=frame["channel"], frequency_mhz=frame["freq_mhz"],
            band=band_of(frame["freq_mhz"]), rssi=frame["rssi"], heard_at=stamp,
            received_at=time.time(), source=frame["source"],
        )
    except ValueError:
        return None


@dataclass
class _Listener:
    adapter: dict
    steps: list[tuple[int, int]]
    stop: Event = field(default_factory=Event)
    ready: Event = field(default_factory=Event)
    tree: object | None = None
    thread: Thread | None = None
    frames: int = 0
    events: int = 0
    dropped: int = 0
    error: str = ""
    cpu: float | None = None
    rate: float = 0.0
    relief: str = ""
    check: dict | None = None
    cpu_sample: tuple[float, dict[int, float]] | None = None
    low_samples: int = 0

    claim: Claim | None = None
    info: Callable[[], tool_process.CaptureResult] | None = None
    original: recovery.Mode | None = None
    restoration: str = "idle"
    restore_reason: str = ""
    attempts: int = 0

    def mode(self) -> recovery.Mode:
        if self.info is None:
            return recovery.windows_mode(self.adapter)
        return recovery.linux_mode(self.adapter, self.info, _default_route(), self.original)

    def release(self, state: str) -> None:
        if self.claim is not None:
            service._owners.release(self.claim)
            self.claim = None
        self.restoration = state
        self.restore_reason = ""

    def restore(self, set_channel=None, set_managed=None) -> None:
        self.restoration = "restoring"
        try:
            try:
                mode = self.mode()
            except FileNotFoundError:
                # A USB interface may briefly disappear when the reader releases it.
                mode = self.mode()
            while not mode.matches(self.original) and self.attempts < recovery.MAX_ATTEMPTS:
                if mode.name != "monitor" or set_managed is None:
                    break
                self.attempts += 1
                if self.original.channel is not None and mode.channel != self.original.channel:
                    result = set_channel(str(self.original.channel))
                    if not result.seen_gone:
                        self.restoration = "release_unconfirmed"
                        self.restore_reason = "Channel change may still be running."
                        return
                    mode = self.mode()
                    if mode.name != "monitor" or mode.channel != self.original.channel:
                        continue
                result = set_managed()
                if not result.seen_gone:
                    self.restoration = "release_unconfirmed"
                    self.restore_reason = "Mode change may still be running."
                    return
                mode = self.mode()
            if mode.matches(self.original):
                self.release("verified")
                return
            self.restore_reason = "Original Wi-Fi mode or channel not confirmed. Check the adapter."
        except recovery.Unavailable as exc:
            self.restore_reason = str(exc)
        except (OSError, ValueError, RuntimeError):
            self.restore_reason = "Could not verify the USB adapter. Check it and refresh."
        self.restoration = "unresolved"

    def own(self, tree) -> None:
        self.tree = tree

    def end_capture(self) -> bool:
        try:
            try:
                return self.tree.end()
            finally:
                self.tree.close()
        except (OSError, RuntimeError):
            return False
        finally:
            self.tree = None

    @property
    def uncertain(self):
        return self.stop.is_set() and self.claim is not None

    def finish_check(self):
        self.check = dict(verified=self.restoration == "verified",
                          reason=self.restore_reason, at=time.time())

    def record(self):
        error = "Adapter restoration uncertain" if self.uncertain else self.error
        prior = self.original.name if self.original else self.adapter.get("type")
        return dict(interface=self.adapter["interface"], original=self.adapter["interface"],
                    label=self.adapter.get("label", ""), bands=list(self.adapter.get("bands", ())),
                    channels=len(self.steps), frames=self.frames, frames_per_s=self.rate,
                    cpu=self.cpu, dropped=self.dropped, error=error,
                    prior_mode=prior, check=self.check, relief=self.relief,
                    running=not self.stop.is_set() and self.tree is not None,
                    pause_reason=self.relief, restoration=self.restoration,
                    restore_reason=self.restore_reason, restore_attempts=self.attempts,
                    restoration_uncertain=self.uncertain)


class DeepScan:
    def __init__(self, ctx):
        self._ctx = ctx
        self._lock = RLock()
        self._listeners: list[_Listener] = []
        self._completed = []
        self._stopping = False
        self._rules = FrameRules(())
        self._requested = False
        self._plan = "balanced"
        self._error = ""
        self._closed = False
        self._level = 0
        self._cap = _MAX_READERS
        self._capacity_check = None
        self._counts = {"flock": 0, "deauth": 0, "networks": 0}

    def _windows_probe(self, adapter, tshark, capture, *, stopped=None) -> str:
        """Raise Overtaken without claiming the adapter or running a tool if STOP ALL came first."""
        worker = _Listener(adapter.copy(), [])
        try:
            # STOP ALL counts the press before any stop runs. The claim sees that press
            # or came first, in which case the check runs to its own five-second limit.
            worker.claim = service._owners.claim(service._radio(adapter), "deepscan",
                                                  stopped=stopped, what="deep scan")
            worker.original = worker.mode()
        except Overtaken:
            raise
        except (OSError, ValueError, RuntimeError):
            worker.release("idle")
            return "Adapter is busy or its identity and mode could not be verified."
        worker.stop.set()
        worker.ready.set()
        try:
            result = capture(tool_process.Command([tshark, "-L", "-I", "-i", adapter["interface"]],
                                                  tool_process.Touch.COMPUTER), whole=5)
        except (OSError, RuntimeError):
            result = None
        if result is None or not result.seen_gone:
            worker.restoration = "release_unconfirmed"
            worker.restore_reason = "The adapter check may still be running."
        else:
            worker.restore()
        worker.finish_check()
        if worker.uncertain:
            with self._lock:
                self._listeners.append(worker)
            return worker.restore_reason
        if result.code or not result.stdout.strip():
            return "Npcap monitor mode is unavailable"
        return ""

    def capabilities(self) -> list[dict]:
        restored = set()
        with self._lock:
            readers = self._listeners + self._completed
            for worker in readers:
                if worker.restoration != "unresolved":
                    continue
                try:
                    if worker.mode().matches(worker.original):
                        worker.release("verified")
                        worker.finish_check()
                        restored.add(worker.adapter["interface"])
                except (OSError, ValueError, RuntimeError):
                    pass
            held = {w.adapter["interface"] for w in readers if w.claim is not None}
        wifi = self._ctx.service("hostradio")
        adapters = wifi.adapters() if wifi is not None else []
        windows = sys.platform == "win32"
        tshark, tshark_reason = _tshark(self._ctx)
        routes = _default_route() if tshark and sys.platform.startswith("linux") else set()
        iw = shutil.which("iw") if tshark and not windows else None
        privilege = _privilege(iw, tshark) if tshark and iw and not windows else ""
        rows = []
        for adapter in adapters:
            reason = _eligible(adapter, routes, windows)
            if adapter["interface"] in held:
                reason = "Deep scan has not released this adapter."
            elif not tshark:
                reason = tshark_reason
            elif windows and adapter["interface"] in restored:
                reason = "Adapter restored. Refresh again to check monitor support."
            elif windows and not reason:
                reason = self._windows_probe(adapter, tshark, tool_process.capture)
            elif not windows and not iw:
                reason = "iw is unavailable"
            elif privilege:
                reason = privilege
            rows.append(dict(adapter, available=not reason, reason=reason))
        return rows

    def status(self) -> dict:
        with self._lock:
            listeners = [w.record() for w in self._listeners]
            completed = [w.record() for w in self._completed]
            # The receiver view distinguishes the last job by the absence of a running flag.
            for row in completed:
                row.pop("running")
            active = sum(row["running"] for row in listeners)
            pending = [row for row in completed if row["restoration_uncertain"]]
            readers = listeners + pending if listeners else completed
            uncertain = any(row["restoration_uncertain"] for row in readers)
            reason = "Adapter restoration uncertain" if uncertain else self._error
            return dict(ok=not reason, requested=self._requested, running=bool(active),
                        available=not uncertain, restoration_uncertain=uncertain,
                        readers=readers, completed=completed,
                        capacity_check=self._capacity_check,
                        state="error" if reason else "ready" if active else "off",
                        reason=reason, error=reason, plan=self._plan,
                        level=self._level, cap=self._cap, listeners=listeners,
                        counts=dict(self._counts), active=active,
                        fallback="Scanning normally" if not listeners and not uncertain else "")

    def _stopped_reason(self) -> str:
        if self._listeners:
            return "STOP ALL was pressed while deep scan started. It was told to stop."
        return safety.STOPPED_FIRST.format("deep scan")

    def start(self, plan, adapters, *, stopped=None) -> dict:
        with self._lock:
            if self._closed:
                return {"ok": False, "reason": "Deep scan is closed"}
            if self._stopping:
                return {"ok": False, "reason": "Deep scan is stopping"}
            readers = self._completed + self._listeners
            if any(not w.stop.is_set() or w.claim is not None or w.thread and w.thread.is_alive()
                   for w in readers):
                state = self.status()
                if state["ok"] and all(w.stop.is_set() for w in readers):
                    # Nothing runs or was started. A drive told otherwise would take the
                    # readers that are ending for its own.
                    state.update(ok=False, reason="Deep scan is still finishing. Try again.")
                return state
            if self._listeners:
                self._completed = self._listeners
            # Also in place of an empty list, which someone may hold from readers().
            self._listeners = []
            self._requested = True
            self._plan = plan
            self._error = ""
            self._level = 0
            if plan not in ("balanced", "flock") or not isinstance(adapters, list):
                self._error = "Invalid deep scan plan or adapters"
                return self.status()
            windows = sys.platform == "win32"
            if not windows and not sys.platform.startswith("linux"):
                self._error = "Deep scan requires Windows or Linux"
                return self.status()
            tshark, tshark_reason = _tshark(self._ctx)
            iw = shutil.which("iw") if tshark and not windows else None
            if not tshark or not windows and not iw:
                self._error = tshark_reason or "iw is unavailable"
                return self.status()
            self._rules = FrameRules(_watch_makers(self._ctx))
            if not windows:
                self._error = _privilege(iw, tshark)
                if self._error:
                    return self.status()
            routes = _default_route() if not windows else set()
            chosen, reasons = _allocate(adapters, "auto", self._cap, routes, windows)
            if not chosen:
                self._error = next((reason for reason in reasons.values() if reason), "No spare adapter can listen")
                return self.status()
            plans = _split_steps(chosen, plan) if len(chosen) > 1 and not windows else {}
            for adapter in chosen:
                if windows:
                    try:
                        self._error = self._windows_probe(adapter, tshark, tool_process.capture,
                                                          stopped=stopped)
                    except Overtaken:
                        self._error = self._stopped_reason()
                        break
                    if self._error:
                        break
                bands = set(adapter.get("bands", ()))
                steps = [] if windows else plans.get(adapter["interface"], _steps(plan, bands))
                worker = _Listener(adapter.copy(), steps)
                # The checks before each listener take seconds, and STOP ALL waits for this lock.
                with stop_gate.beginning(stopped) as late:
                    if late:
                        self._error = self._stopped_reason()
                        break
                    self._listeners.append(worker)
                worker.thread = Thread(target=self._run, args=(worker, tshark, iw), daemon=True)
                try:
                    worker.thread.start()
                except RuntimeError:
                    self._listeners.pop()
                    self._error = "Could not start a deep scan listener."
                    break
            workers = self._listeners
            reason = self._error
        for worker in workers:
            if not worker.ready.wait(8):
                reason = "Capture process did not become ready"
                break
            if worker.error:
                reason = worker.error
                break
        if reason:
            return self._stop(workers, reason)
        return self.status()

    def _run(self, worker: _Listener, tshark: str, iw: str | None) -> None:
        name = worker.adapter["interface"]
        hopper = None
        argv = [tshark, "-I", "-i", name, "-l", "-f", "type mgt or type data",
                "-T", "fields", "-E", "occurrence=f"]
        for field_name in _FIELDS:
            argv += ["-e", field_name]
        try:
            if worker.stop.is_set():
                return
            worker.claim = service._owners.claim(service._radio(worker.adapter), "deepscan")
            if iw:
                worker.info = lambda: tool_process.capture(tool_process.Command(
                    [iw, "dev", name, "info"], tool_process.Touch.COMPUTER), whole=3)
            worker.original = worker.mode()
            if worker.original.name != "managed":
                worker.error = "Adapter was not in managed mode. Left it alone."
                return
            if worker.stop.is_set():
                return
            worker.tree = tool_process.OwnedTree(
                tool_process.Command(argv, tool_process.Touch.COMPUTER), None, own=worker.own)
            worker.restoration = "borrowed"
            worker.ready.set()
            if iw and worker.steps:
                hopper = Thread(target=self._hop, args=(worker, iw), daemon=True)
                hopper.start()
            pending = b""
            began = time.monotonic()
            self._load(worker, began)
            sample_frames = 0
            while not worker.stop.is_set() and not worker.tree.gone():
                now = time.monotonic()
                if now - began >= _SAMPLE_SECONDS:
                    worker.rate = round(sample_frames / (now - began), 1)
                    began, sample_frames = now, 0
                    self._load(worker, now)
                    if worker.stop.is_set():
                        break
                # A pipe cannot be given to select on Windows; the descriptor is nonblocking.
                data = tool_process.bytes_from(worker.tree.output)
                if not data:
                    time.sleep(0.05)
                    continue
                pending += data
                if len(pending) > 262144:
                    pending = b""
                    worker.dropped += 1
                while b"\n" in pending and not worker.stop.is_set():
                    line, pending = pending.split(b"\n", 1)
                    parsed = _parse_line(line.decode("utf-8", "replace"), name)
                    if parsed is None:
                        worker.dropped += 1
                        continue
                    frame, stamp = parsed
                    if frame["rssi"] < -95 and frame["subtype"] not in (0x80, 0x50):
                        continue
                    if self._level and frame["subtype"] in (0x08, 0x88):
                        continue
                    worker.frames += 1
                    sample_frames += 1
                    observation = _observation(frame, stamp)
                    if observation is not None:
                        self._ctx.hub.publish("observation", observation)
                        with self._lock:
                            self._counts["networks"] += 1
                    for event in self._rules.feed(frame, stamp):
                        limit = 1024 if event.rule in ("drone", "pwnagotchi") else 512
                        event = replace(event, frame_hex=frame["raw_hex"][:limit * 2])
                        self._ctx.hub.publish("frame", event)
                        worker.events += 1
                        if event.rule in ("probe", "addr1", "addr2", "addr3", "deauth"):
                            with self._lock:
                                self._counts["deauth" if event.rule == "deauth" else "flock"] += 1
            if not worker.stop.is_set():
                worker.error = "Capture process stopped"
        except Busy:
            worker.error = "Wi-Fi adapter is busy."
        except recovery.Unavailable as exc:
            worker.error = str(exc)
        except (OSError, ValueError, RuntimeError) as exc:
            worker.error = type(exc).__name__
        finally:
            worker.stop.set()
            worker.ready.set()
            if hopper is not None:
                hopper.join(timeout=5)
            if worker.tree is None or not worker.tree.ran:
                # Nothing touched the adapter, so it is given back as it was found.
                if worker.tree is not None:
                    worker.end_capture()
                worker.release("idle")
            else:
                if (not worker.end_capture() or hopper and hopper.is_alive()
                        or worker.restoration == "release_unconfirmed"):
                    worker.restoration = "release_unconfirmed"
                    worker.restore_reason = ("A reader may still be using this adapter. "
                                             "Check the reader before restarting the app.")
                elif iw:
                    command = [iw, "dev", name, "set"]
                    worker.restore(
                        lambda value: tool_process.capture(tool_process.Command(
                            [*command, "channel", value], tool_process.Touch.COMPUTER), whole=3),
                        lambda: tool_process.capture(tool_process.Command(
                            [*command, "type", "managed"], tool_process.Touch.COMPUTER), whole=3))
                else:
                    worker.restore()
                worker.finish_check()
            if worker.error:
                with self._lock:
                    self._error = worker.error

    def _hop(self, worker: _Listener, iw: str) -> None:
        name = worker.adapter["interface"]
        rotation = 0
        failures = 0
        while not worker.stop.is_set():
            if len(self._listeners) == 1 and self._plan == "balanced" and self._level < 3:
                worker.steps = _steps("balanced", set(worker.adapter.get("bands", ())), rotation=rotation)
                rotation += 2
            if not worker.steps:
                return
            for frequency, dwell in worker.steps:
                if worker.stop.is_set():
                    break
                try:
                    recovery.check_link(worker.adapter, _default_route())
                    if socket.if_nametoindex(name) != worker.original.ifindex:
                        raise recovery.Unavailable("Adapter identity changed.")
                except (OSError, ValueError, RuntimeError):
                    worker.relief = "Adapter is busy or its identity could not be verified."
                    worker.stop.set()
                    return
                if worker.stop.is_set():
                    return
                result = tool_process.capture(tool_process.Command(
                    [iw, "dev", name, "set", "channel", str(mhz_to_channel(frequency))],
                    tool_process.Touch.COMPUTER), whole=2)
                if not result.seen_gone:
                    worker.restoration = "release_unconfirmed"
                    worker.stop.set()
                    return
                if result.code:
                    failures += 1
                    if failures >= recovery.MAX_ATTEMPTS:
                        worker.relief = "Adapter stopped responding to channel changes."
                        worker.stop.set()
                        return
                    if worker.stop.wait(1):
                        break
                else:
                    failures = 0
                    if worker.stop.wait(dwell / 1000):
                        break

    @staticmethod
    def _sample_cpu(worker: _Listener, now: float) -> float | None:
        previous_sample = worker.cpu_sample
        try:
            process = psutil.Process(worker.tree.process.pid)
            times = {}
            for part in [process, *process.children(recursive=True)]:
                usage = part.cpu_times()
                times[part.pid] = usage.user + usage.system
        except (psutil.Error, OSError, RuntimeError):
            worker.cpu_sample = None
            return None
        worker.cpu_sample = now, times
        if not previous_sample:
            return None
        then, previous = previous_sample
        if (times.keys() != previous.keys() or not _SAMPLE_SECONDS <= now - then <= 2 * _SAMPLE_SECONDS
                or any(value < previous[pid] for pid, value in times.items())):
            return None
        return sum(value - previous[pid] for pid, value in times.items()) * 100 / (now - then)

    def _load(self, worker: _Listener, now: float) -> None:
        self._reduce_load(worker, self._sample_cpu(worker, now), now)

    def _reduce_load(self, worker: _Listener, cpu: float | None, now: float) -> None:
        with self._lock:
            active = [w for w in self._listeners if not w.stop.is_set()]
            if worker.stop.is_set() or not any(w is worker for w in active):
                return
            worker.cpu = round(cpu, 1) if cpu is not None else None
            worker.low_samples = worker.low_samples + 1 if cpu is not None and cpu <= _RECOVERY_CPU else 0
            if cpu is None or cpu <= _CPU_LIMIT:
                if self._cap == _MAX_READERS:
                    return
                stable = all(w.low_samples >= _RECOVERY_SAMPLES and w.cpu_sample
                             and now - w.cpu_sample[0] <= 1.5 * _SAMPLE_SECONDS for w in active)
                released = [w for w in self._listeners if w.stop.is_set()]
                if stable and all(w.check and w.check["verified"] for w in released):
                    self._cap = _MAX_READERS
                    self._capacity_check = dict(at=time.time(), samples=_RECOVERY_SAMPLES, cap=self._cap)
                return
            for reader in active:
                reader.low_samples = 0
            reason = f"{worker.adapter['interface']} used {worker.cpu}% CPU. The limit is {_CPU_LIMIT}%."
            if len(active) > 1:
                self._cap = len(active) - 1
                active[-1].relief = reason
                active[-1].stop.set()
            else:
                worker.relief = reason
                self._level += 1
                if self._level == 3:
                    worker.steps = _steps("flock", set(worker.adapter.get("bands", ())))
                elif self._level >= 4:
                    worker.stop.set()
                    self._error = "Busy CPU: Deep scan stopped. Scanning normally."

    def readers(self) -> list[_Listener]:
        """The readers running now. A later stop(run) acts only while this same list is current."""
        with self._lock:
            return self._listeners

    def stop(self, run: list[_Listener] | None = None) -> dict:
        """Stop every reader, or with *run* only those readers and only if nothing has replaced them."""
        return self._stop(run)

    def _stop(self, expected=None, failure="") -> dict:
        with self._lock:
            workers = self._listeners
            if expected is not None and workers is not expected:
                return self.status()
            self._requested = False
            self._stopping = True
            for worker in workers:
                worker.stop.set()
        deadline = time.monotonic() + 12
        for worker in workers:
            if worker.thread is not None and worker.thread is not current_thread():
                worker.thread.join(timeout=max(0, deadline - time.monotonic()))
        with self._lock:
            if workers is self._listeners:
                if workers:
                    # A later capability probe cannot retire another adapter's pending check.
                    self._completed = workers + [w for w in self._completed if w.uncertain]
                self._listeners = []
                self._stopping = False
                if failure:
                    self._error = failure
            return self.status()

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        return any(not w.stop.is_set() for w in self._listeners)

    def cancel_all(self) -> None:
        self.stop()

    def close(self) -> None:
        with self._lock:
            self._closed = True
        self.stop()


def build(ctx):
    return DeepScan(ctx)
