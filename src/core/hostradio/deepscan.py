"""Passive Wi-Fi capture on spare adapters."""

import json
import math
import os
import select
import shutil
import sys
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from threading import Event, RLock, Thread, current_thread

from .. import local_paths, tool_process
from ..field.observation import Observation
from ..field.radio_units import band_of, channel_to_mhz, mhz_to_channel
from ..field.source import SourceRef
from ..resources import resource_path
from .frame_rules import FrameRules

_DRIVERS = frozenset({"mt7921u", "mt7925u", "mt76x2u", "mt76x0u",
                      "rtw88_8822bu", "rtw88_8821cu", "ath9k_htc"})
_FIELDS = ("frame.time_epoch", "wlan.fc.type_subtype", "wlan.da", "wlan.sa",
           "wlan.bssid", "wlan_radio.frequency", "radiotap.dbm_antsignal",
           "wlan.ssid", "wlan.fc.protected", "frame")
_PRIORITY = (11, 6, 1)
_FIVE = (36, 40, 44, 48, 52, 56, 60, 64, 100, 104, 108, 112, 116,
         120, 124, 128, 132, 136, 140, 144, 149, 153, 157, 161, 165)
_SUBTYPES = {0x04: 0x40, 0x05: 0x50, 0x08: 0x80, 0x0A: 0xA0,
             0x0C: 0xC0, 0x0D: 0xD0, 0x20: 0x08, 0x28: 0x88}


def _tshark(ctx) -> tuple[str | None, str]:
    loaded = ctx.load_settings()
    hostradio = loaded.get("hostradio", {}) if isinstance(loaded, dict) else {}
    configured = hostradio.get("tshark_path", "") if isinstance(hostradio, dict) else ""
    if configured != "":
        if not isinstance(configured, str) or len(configured) > 4096:
            return None, "Configured TShark path is invalid"
        path = local_paths.program_path(configured, "tshark")
        if path is None or not path.is_file():
            return None, "Configured TShark path is invalid"
        probe = tool_process.capture([configured, "--version"], whole=3)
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
        frame = {"subtype": subtype, "addr1": parts[2], "addr2": parts[3],
                 "addr3": parts[4], "freq_mhz": frequency,
                 "channel": mhz_to_channel(frequency), "rssi": rssi,
                 "ssid": parts[7], "protected": protected, "ies": ies,
                 "raw_hex": raw[:1024].hex(),
                 "source": SourceRef("deepscan", interface, "", None, True)}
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
        elements = frame["ies"]
        kinds = set()
        offset = 0
        while offset + 2 <= len(elements):
            kind, size = elements[offset], elements[offset + 1]
            offset += 2
            if offset + size > len(elements):
                break
            payload = elements[offset:offset + size]
            kinds.add(48 if kind == 48 else 221 if kind == 221 and payload.startswith(b"\x00\x50\xf2\x01") else kind)
            offset += size
        auth = "[ESS]"
        if frame["protected"]:
            auth = "[WPA2][ESS]" if 48 in kinds else "[WPA][ESS]" if 221 in kinds else "[WEP][ESS]"
        return Observation(kind="wifi", address=address.upper(), address_type="",
                           name=frame["ssid"][:32], name_hex=None,
                           auth=auth,
                           auth_raw=None, channel=frame["channel"],
                           frequency_mhz=frame["freq_mhz"], band=band_of(frame["freq_mhz"]),
                           rssi=frame["rssi"], rssi_estimated=False, flags=None,
                           mfgr_id=None, rcois="", heard_at=stamp, received_at=time.time(),
                           lat=None, lon=None, alt_m=None, accuracy_m=None,
                           source=frame["source"], session_id=None, seq=None)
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
    original_channel: int | None = None


class DeepScan:
    def __init__(self, ctx):
        self._ctx = ctx
        self._lock = RLock()
        self._listeners: list[_Listener] = []
        self._rules = FrameRules(())
        self._requested = False
        self._plan = "balanced"
        self._error = ""
        self._closed = False
        self._level = 0
        self._cap = 3
        self._counts = {"flock": 0, "deauth": 0, "networks": 0}

    def capabilities(self) -> list[dict]:
        service = self._ctx.service("hostradio")
        adapters = service.adapters() if service is not None else []
        windows = sys.platform == "win32"
        tshark, tshark_reason = _tshark(self._ctx)
        routes = _default_route() if tshark and sys.platform.startswith("linux") else set()
        iw = shutil.which("iw") if tshark and not windows else None
        privilege = _privilege(iw, tshark) if tshark and iw and not windows else ""
        rows = []
        for adapter in adapters:
            reason = _eligible(adapter, routes, windows)
            if not tshark:
                reason = tshark_reason
            elif windows:
                result = tool_process.capture([tshark, "-L", "-I", "-i", adapter["interface"]], whole=5)
                if result.code or not result.stdout.strip():
                    reason = "Npcap monitor mode is unavailable"
            elif not iw:
                reason = "iw is unavailable"
            elif privilege:
                reason = privilege
            rows.append(dict(adapter, available=not reason, reason=reason))
        return rows

    def status(self) -> dict:
        with self._lock:
            listeners = [dict(interface=w.adapter["interface"], original=w.adapter["interface"],
                              label=w.adapter.get("label", ""), bands=list(w.adapter.get("bands", ())),
                              channels=len(w.steps), frames=w.frames,
                              frames_per_s=w.rate, cpu=w.cpu,
                              dropped=w.dropped, error=w.error) for w in self._listeners]
            return dict(ok=not self._error, requested=self._requested,
                        running=bool(listeners) and any(not w.stop.is_set() and w.tree for w in self._listeners),
                        state="error" if self._error else "ready" if listeners else "off",
                        reason=self._error, error=self._error, plan=self._plan,
                        level=self._level, cap=self._cap, listeners=listeners,
                        counts=dict(self._counts), active=len(listeners),
                        fallback="Scanning normally" if not listeners else "")

    def start(self, plan, adapters) -> dict:
        with self._lock:
            if self._closed:
                return {"ok": False, "reason": "Deep scan is closed"}
            if self._listeners:
                return self.status()
            self._requested = True
            self._plan = plan
            self._error = ""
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
                    result = tool_process.capture([tshark, "-L", "-I", "-i", adapter["interface"]], whole=5)
                    if result.code or not result.stdout.strip():
                        self._error = "Npcap monitor mode is unavailable"
                        break
                bands = set(adapter.get("bands", ()))
                steps = [] if windows else plans.get(adapter["interface"], _steps(plan, bands))
                worker = _Listener(adapter, steps)
                self._listeners.append(worker)
                worker.thread = Thread(target=self._run, args=(worker, tshark, iw), daemon=True)
                worker.thread.start()
            workers = list(self._listeners)
        for worker in workers:
            if not worker.ready.wait(8):
                self._error = "Capture process did not become ready"
                break
            if worker.error:
                self._error = worker.error
                break
        if self._error:
            reason = self._error
            self.stop()
            with self._lock:
                self._requested = True
                self._error = reason
        return self.status()

    def _run(self, worker: _Listener, tshark: str, iw: str | None) -> None:
        name = worker.adapter["interface"]
        hopper = None
        argv = [tshark, "-I", "-i", name, "-l", "-f", "type mgt or type data",
                "-T", "fields", "-E", "occurrence=f"]
        for field_name in _FIELDS:
            argv += ["-e", field_name]
        try:
            if iw:
                old = tool_process.capture([iw, "dev", name, "info"], whole=5)
                if not old.code:
                    import re
                    found = re.search(r"\bchannel\s+(\d+)\s+\(\d+ MHz\)", old.stdout)
                    if found:
                        worker.original_channel = int(found[1])
            worker.tree = tool_process.OwnedTree(argv, None)
            worker.ready.set()
            if iw and worker.steps:
                hopper = Thread(target=self._hop, args=(worker, iw), daemon=True)
                hopper.start()
            pending = b""
            began = time.monotonic()
            sample_frames = 0
            while not worker.stop.is_set() and not worker.tree.gone():
                ready, _, _ = select.select([worker.tree.output], [], [], 0.25)
                if not ready:
                    continue
                data = os.read(worker.tree.output, 65536)
                if not data:
                    continue
                pending += data
                if len(pending) > 262144:
                    pending = b""
                    worker.dropped += 1
                while b"\n" in pending:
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
                    elapsed = time.monotonic() - began
                    if elapsed >= 10:
                        worker.rate = round(sample_frames / elapsed, 1)
                        began = time.monotonic()
                        sample_frames = 0
                        self._load(worker)
            if not worker.stop.is_set():
                worker.error = "Capture process stopped"
        except (OSError, ValueError, RuntimeError) as exc:
            worker.error = type(exc).__name__
        finally:
            worker.ready.set()
            worker.stop.set()
            if hopper is not None:
                hopper.join(timeout=5)
            if worker.tree is not None:
                worker.tree.end()
                worker.tree.close()
                worker.tree = None
            if iw:
                if worker.original_channel is not None:
                    tool_process.capture([iw, "dev", name, "set", "channel",
                                          str(worker.original_channel)], whole=5)
                result = tool_process.capture([iw, "dev", name, "set", "type", "managed"], whole=5)
                if result.code:
                    worker.error = "Adapter restoration uncertain"
            if worker.error:
                with self._lock:
                    self._error = worker.error

    def _hop(self, worker: _Listener, iw: str) -> None:
        name = worker.adapter["interface"]
        rotation = 0
        while not worker.stop.is_set():
            if len(self._listeners) == 1 and self._plan == "balanced" and self._level < 3:
                worker.steps = _steps("balanced", set(worker.adapter.get("bands", ())), rotation=rotation)
                rotation += 2
            for frequency, dwell in worker.steps:
                if worker.stop.is_set():
                    break
                result = tool_process.capture([iw, "dev", name, "set", "channel",
                                               str(mhz_to_channel(frequency))], whole=2)
                if result.code:
                    if worker.stop.wait(1):
                        break
                elif worker.stop.wait(dwell / 1000):
                    break

    def _load(self, worker: _Listener) -> None:
        try:
            import psutil
            process = psutil.Process(worker.tree.process.pid)
            children = [process, *process.children(recursive=True)]
            cpu = sum(p.cpu_percent(interval=None) for p in children)
        except (ImportError, OSError, RuntimeError):
            return
        worker.cpu = cpu
        if cpu <= 25:
            return
        with self._lock:
            if len(self._listeners) > 1:
                self._cap = max(1, len(self._listeners) - 1)
                self._listeners[-1].stop.set()
            else:
                self._level += 1
                if self._level == 3:
                    worker.steps = _steps("flock", set(worker.adapter.get("bands", ())))
                elif self._level >= 4:
                    worker.stop.set()
                    self._error = "Busy CPU: Deep scan stopped. Scanning normally."

    def stop(self) -> dict:
        with self._lock:
            workers = self._listeners
            self._listeners = []
            for worker in workers:
                worker.stop.set()
        for worker in workers:
            if worker.thread is not None and worker.thread is not current_thread():
                worker.thread.join()
        with self._lock:
            self._requested = False
            return self.status()

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        return bool(self._listeners)

    def cancel_all(self) -> None:
        self.stop()

    def close(self) -> None:
        self.stop()
        self._closed = True


def build(ctx):
    return DeepScan(ctx)
