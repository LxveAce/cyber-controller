"""Aggregate reports for saved observations and WiGLE parts."""

from collections import Counter
from copy import deepcopy
from datetime import UTC, datetime
from math import asin, cos, radians, sin, sqrt
from time import monotonic_ns, perf_counter_ns

from src.core import wardrive, wardrive_import
from src.core.field.drive import DriveSession
from src.core.field.files import BoundedTable
from src.core.field.observation import Observation
from src.core.field.radio_units import band_of, mhz_to_channel
from src.core.field.source import FileKind

from .store import SessionStore


_LIMIT = 120_000
_BANDS = ("2.4", "5", "6")
_SCORES = {"Open": 0, "WEP": 5, "WPA": 25, "WPA2": 70, "WPA2/3": 88,
           "WPA3": 100, "OWE": 80, "EAP": 100}
_GRADES = ((85, "A"), (72, "B"), (58, "C"), (42, "D"), (0, "F"))
_BINS = ((-50, "≥ -50"), (-60, "-60 to -51"), (-70, "-70 to -61"),
         (-80, "-80 to -71"), (-90, "-90 to -81"), (-127, "< -90"))
_cache = BoundedTable(4, retire_first=lambda entry: (entry["at"],))


def _mode(auth: str) -> str:
    if "EAP" in auth or "ENTERPRISE" in auth:
        return "EAP"
    if "OWE" in auth:
        return "OWE"
    if "WEP" in auth:
        return "WEP"
    if "WPA3" in auth or "SAE" in auth or "WPA2/3" in auth:
        mixed = "WPA2" in auth or ("SAE" in auth and "PSK" in auth)
        return "WPA2/3" if mixed else "WPA3"
    if "WPA2" in auth or "RSN" in auth:
        return "WPA2"
    return "WPA" if "WPA" in auth else "Open"


def _band(obs: Observation) -> str:
    band = band_of(obs.frequency_mhz)
    if band:
        return band
    channel = obs.channel or 0
    if 1 <= channel <= 14:
        return "2.4"
    return "5" if 32 <= channel <= 177 else "unknown"


def _meters(a: Observation, b: Observation) -> float:
    lat, lon = radians(b.lat - a.lat), radians(b.lon - a.lon)
    h = sin(lat / 2) ** 2 + cos(radians(a.lat)) * cos(radians(b.lat)) * sin(lon / 2) ** 2
    return 12_742_000 * asin(sqrt(min(1, h)))


class _Journey:
    def __init__(self):
        self.first = float("inf")
        self.last = 0
        self.anchor = None
        self.last_fix = -1
        self.meters = self.seconds = 0
        self.window_m = self.window_s = 0
        self.speeds = []
        self.discoveries = Counter()

    def add(self, obs: Observation):
        t = obs.heard_at
        self.first = min(self.first, t)
        self.last = max(self.last, t)
        if obs.lat is None or (obs.lat == 0 and obs.lon == 0) or t <= self.last_fix:
            return
        self.last_fix = t
        if self.anchor is None:
            self.anchor = obs
            return
        elapsed = t - self.anchor.heard_at
        distance = _meters(self.anchor, obs)
        if elapsed > 300 or distance > 70 * elapsed or (distance < 8 and elapsed >= 60):
            self.window_m = self.window_s = 0
        elif distance < 8:
            return
        else:
            self.meters += distance
            self.seconds += elapsed
            self.window_m += distance
            self.window_s += elapsed
            if self.window_s >= 5:
                self.speeds.append(3.6 * self.window_m / self.window_s)
                self.window_m = self.window_s = 0
        self.anchor = obs

    def summary(self, devices: int) -> dict:
        duration = self.last - self.first
        speeds = sorted(self.speeds)
        peak = max(self.discoveries.values())
        minute = min(m for m, n in self.discoveries.items() if n == peak)
        return dict(
            duration_s=duration, distance_km=self.meters / 1000, moving_s=self.seconds,
            average_kmh=3.6 * self.meters / self.seconds if self.seconds else None,
            top_kmh=speeds[int(0.98 * (len(speeds) - 1))] if speeds else None,
            per_km=devices * 1000 / self.meters if self.meters >= 200 else None,
            per_minute=devices * 60 / duration if duration >= 30 else None,
            busiest_minute=dict(time_utc=minute * 60, count=peak) if peak > 1 else None,
        )


class _Report:
    def __init__(self):
        self.journey = _Journey()
        self.peaks = {}
        self.placed = {}
        self.truncated = False
        self.kinds = Counter()
        self.modes = Counter()
        self.bands = Counter()
        self.channels = {band: Counter() for band in (*_BANDS, "unknown")}
        self.points = self.wps = self.tkip = self.unnamed = 0

    def add(self, obs: Observation):
        self.journey.add(obs)
        key = obs.kind, obs.address
        if key not in self.peaks:
            if len(self.peaks) >= _LIMIT:
                self.truncated = True
                return
            self.peaks[key] = None
            self.kinds[obs.kind] += 1
            self.journey.discoveries[int(obs.heard_at // 60)] += 1
            if obs.kind == "wifi":
                self._classify(obs)
        if obs.rssi and (self.peaks[key] is None or obs.rssi > self.peaks[key]):
            self.peaks[key] = obs.rssi
        # WiGLE totals use the strongest placed row per MAC, across all types.
        if obs.lat is not None and obs.rssi is not None:
            best = self.placed.get(obs.address)
            if best is None or (obs.rssi and (not best.rssi or obs.rssi > best.rssi)):
                self.placed[obs.address] = obs

    def _classify(self, obs: Observation):
        auth = obs.auth.upper()
        mode = _mode(auth)
        self.modes[mode] += 1
        wps = "WPS" in auth
        tkip = "TKIP" in auth and "CCMP" not in auth and mode not in ("WEP", "WPA")
        self.wps += wps
        self.tkip += tkip
        self.unnamed += not obs.name.strip()
        penalty = 10 * wps + 15 * tkip
        self.points += max(0, _SCORES[mode] - penalty)
        band = _band(obs)
        self.bands[band] += 1
        channel = mhz_to_channel(obs.frequency_mhz) or obs.channel
        if channel:
            self.channels[band][channel] += 1

    def _signal(self) -> dict:
        counts = Counter()
        for (kind, _), peak in self.peaks.items():
            if kind == "wifi" and peak is not None:
                counts[next(label for lower, label in _BINS if peak >= lower)] += 1
        bands = []
        for band, channels in self.channels.items():
            if self.bands[band]:
                top = sorted(channels, key=lambda ch: (-channels[ch], ch))[:3]
                bands.append(dict(band=band, count=self.bands[band], channels=[
                    dict(channel=ch, count=channels[ch]) for ch in top
                ]))
        return dict(bins=[dict(label=label, count=counts[label]) for _, label in _BINS],
                    bands=bands)

    def _findings(self, busiest) -> list[str]:
        findings = []
        weak = sum(self.modes[m] for m in ("Open", "WEP", "WPA"))
        for count, label in (
            (weak, "Open or legacy Wi-Fi"), (self.wps, "WPS advertised"),
            (self.tkip, "TKIP without CCMP"), (self.unnamed, "Unnamed Wi-Fi"),
            (self.bands["6"], "6 GHz"),
        ):
            if count:
                findings.append(f"{label} · {count} {'network' if count == 1 else 'networks'}")
        wifi = self.kinds["wifi"]
        if wifi:
            modern = sum(self.modes[m] for m in ("WPA2/3", "WPA3", "OWE"))
            findings.append(f"{modern / wifi:.0%} of Wi-Fi networks advertised WPA3 or Enhanced Open.")
        if busiest:
            stamp = datetime.fromtimestamp(busiest["time_utc"], UTC)
            findings.append(f"Discoveries peaked at {busiest['count']} in the minute starting at {stamp:%H:%M} UTC.")
        if self.truncated:
            findings.append(f"Device statistics cover only the first {_LIMIT:,} distinct devices.")
        return findings or ["Nothing stands out in these observations."]

    def summary(self) -> dict:
        wifi, ble, bt = (self.kinds[k] for k in ("wifi", "ble", "bt"))
        devices = len(self.peaks)
        journey = self.journey.summary(devices)
        score = round(self.points / wifi) if wifi else None
        lines = [wardrive.WIGLE_HEADER]
        lines.extend(wardrive.csv_line(wardrive.to_wigle_row_full(obs), wardrive.WIGLE_NUMERIC)
                     for obs in self.placed.values())
        return dict(
            overview=dict(wifi=wifi, ble=ble, bt=bt, bluetooth=ble + bt, devices=devices),
            grade=next(g for floor, g in _GRADES if score >= floor) if wifi else None,
            score=score, security=[dict(mode=m, count=self.modes[m], share=self.modes[m] / wifi)
                                   for m in _SCORES if wifi],
            signal=self._signal(), journey=journey, findings=self._findings(journey["busiest_minute"]),
            wigle=wardrive.summarize_wigle_csv("\n".join(lines)),
        )


class _Lap:
    def __init__(self):
        self.times = {band: {} for band in _BANDS}
        self.start = float("inf")
        self.truncated = False

    def add(self, obs: Observation):
        if obs.kind != "wifi":
            return
        band = band_of(obs.frequency_mhz)
        if not band:
            return
        times = self.times[band]
        if obs.address not in times and sum(map(len, self.times.values())) >= _LIMIT:
            self.truncated = True
            return
        self.start = min(self.start, obs.heard_at)
        times[obs.address] = min(times.get(obs.address, obs.heard_at), obs.heard_at)

    def rate(self, band: str) -> float:
        times = self.times[band]
        if not times:
            return 0
        return 60 * len(times) / max(60, max(times.values()) - self.start)


def _fingerprint(store, id, part):
    folder = store.session_dir(id)
    stamps = []
    for name in ("session.json", "observations.jsonl"):
        path = folder / name
        if path.is_symlink() or path.is_junction():
            raise ValueError("unexpected link")
        info = path.stat()
        stamps.append((info.st_size, info.st_mtime_ns))
    return folder.absolute(), part, tuple(stamps)


def _scan(store, session, target, part, cancelled) -> dict:
    start = 0
    expected = session.counts.get("rows", 0)
    if part is not None:
        for entry in session.parts:
            if entry.kind != FileKind.WIGLE:
                continue
            if entry.index == part:
                if entry.state == "active":
                    return dict(state="active", message="This part is still being recorded.")
                expected = entry.rows
                break
            start += entry.rows
        else:
            return dict(state="missing", message="WiGLE part not found.")

    cursor = rows = damaged = 0
    while part is None or rows < expected:
        if cursor and cancelled and cancelled():
            return dict(state="cancelled", message="Reading cancelled.")
        page = store.read(session.id, "observations", cursor, 2000)
        damaged += page.dropped
        for row in page.rows:
            try:
                obs = Observation.from_json(row)
            except ValueError:
                damaged += 1
                continue
            if part is not None:
                if obs.lat is None or obs.rssi is None:
                    continue
                if start:
                    start -= 1
                    continue
            target.add(obs)
            rows += 1
            if part is not None and rows == expected:
                break
        if page.next_cursor <= cursor or len(page.rows) < 2000:
            break
        cursor = page.next_cursor

    damaged = max(damaged, expected - rows)
    if part is None:
        damaged += sum(f.rows_bad for f in session.files if f.kind == FileKind.WIGLE)
    result = dict(id=session.id, name=session.name, part=part, rows=rows,
                  damaged_rows=damaged, truncated=target.truncated)
    if damaged:
        return dict(result, state="damaged", message="Some observations are damaged or missing.")
    if not rows:
        if session.counts.get("aircraft") or session.counts.get("mesh"):
            return dict(result, state="unsupported", message="Aircraft and mesh have no drive report.")
        return dict(result, state="empty", message="No saved observations.")
    return dict(result, state="ok", message="")


def _read(store, id, part, cancelled, lap=None) -> dict:
    try:
        session = store.load(id)
        if session.state in ("waiting", "running", "stopping"):
            return dict(state="active", message="This session is still recording.")
        if session.state == "discarded":
            return dict(state="missing", message="This session was discarded.")
        if store.open_incomplete():
            return dict(state="busy", message="Collection takes priority. Try again after it stops.")
        if cancelled and cancelled():
            return dict(state="cancelled", message="Reading cancelled.")
        if lap is not None:
            return _scan(store, session, lap, None, cancelled)
        try:
            key = _fingerprint(store, id, part)
        except FileNotFoundError:
            key = None
        cached = _cache.get(key)
        if cached:
            return deepcopy(cached["report"])
        report = _Report()
        result = _scan(store, session, report, part, cancelled)
        if result.get("rows"):
            if cancelled and cancelled():
                return dict(state="cancelled", message="Reading cancelled.")
            result.update(report.summary())
            if key and key == _fingerprint(store, id, part):
                _cache.put(key, dict(at=monotonic_ns(), report=deepcopy(result)))
        return result
    except FileNotFoundError:
        return dict(state="missing", message="Session not found.")
    except (ValueError, RecursionError):
        return dict(state="damaged", message="Invalid session data.")
    except OSError:
        return dict(state="unreadable", message="Cannot read the saved session.")


def build_report(store: SessionStore, id: str, part: int | None = None, *, cancelled=None) -> dict:
    """Report on a whole session or one WiGLE part. Check cancelled() between pages."""
    if part is not None and type(part) is not int:
        return dict(state="missing", message="Expected a WiGLE part number.")
    return _read(store, id, part, cancelled)


def compare(store: SessionStore, a: str, b: str, *, cancelled=None) -> dict:
    """Compare distinct Wi-Fi counts and discovery rates in two saved laps."""
    left, right = _Lap(), _Lap()
    for side, id, lap in (("A", a, left), ("B", b, right)):
        result = _read(store, id, None, cancelled, lap)
        if result["state"] != "ok":
            return dict(state=result["state"], message=f"Session {side}: {result['message']}")
        if lap.truncated:
            return dict(state="truncated", message=f"Session {side} exceeds the comparison limit.")
        if not any(lap.times.values()):
            return dict(state="empty", message=f"Session {side} has no Wi-Fi rows with a valid frequency.")
    bands = []
    for band in _BANDS:
        x, y = left.times[band].keys(), right.times[band].keys()
        shared, union = len(x & y), len(x | y)
        bands.append(dict(
            band=band, a=len(x), b=len(y), shared=shared, union=union,
            shared_fraction=shared / len(x) if x else None,
            a_per_minute=left.rate(band), b_per_minute=right.rate(band),
            regression=len(y) < len(x),
        ))
    return dict(state="ok", message="", a=a, b=b, bands=bands,
                regression=any(row["regression"] for row in bands))


class _SourceTiming:
    def __init__(self):
        self.count = 0
        self.first = self.last = None

    def add(self, obs):
        self.first = min(self.first, obs.heard_at) if self.count else obs.heard_at
        self.last = max(self.last, obs.heard_at) if self.count else obs.heard_at
        self.count += 1

    def summary(self):
        span = self.last - self.first if self.count > 1 else None
        return dict(rows=self.count, recorded=bool(self.count), span_seconds=span,
                    mean_interval_ms=span * 1000 / (self.count - 1) if span is not None else None)


class _SurveyTiming:
    limit = 128
    truncated = False

    def __init__(self, sources):
        self.times = {(s.family, s.id): _SourceTiming() for s in sources}
        if len(self.times) > self.limit:
            raise ValueError("Too many sources.")

    def add(self, obs):
        key = obs.source.family, obs.source.id
        if key not in self.times:
            if len(self.times) >= self.limit:
                self.truncated = True
                return
            self.times[key] = _SourceTiming()
        self.times[key].add(obs)


def _parser_trial(samples):
    if not samples:
        return None
    rows = (f"02:00:00:00:{i // 256:02X}:{i % 256:02X},sample,,2025-01-01 00:00:00,"
            "1,2412,-60,1,1,0,2,,,WIFI\n" for i in range(samples))
    fixture = "WigleWifi-1.6\n" + wardrive.WIGLE_HEADER + "\n" + "".join(rows)
    start = perf_counter_ns()
    parsed = wardrive_import.read_wigle_file(fixture)
    elapsed = perf_counter_ns() - start
    if parsed.bad or len(parsed.rows) != samples or elapsed <= 0:
        raise ValueError("Incomplete parser trial.")
    return dict(format="WiGLE 1.6", samples=samples, bytes=len(fixture.encode()),
                elapsed_ns=elapsed, ns_per_sample=elapsed / samples)


def survey_diagnostics(store: SessionStore | None, sessions: list[DriveSession], samples: int) -> dict:
    """Compare saved observation streams. Source numbers apply only within this pair."""
    if type(samples) is not int or samples not in (0, 128, 1024):
        raise ValueError("Unknown sample set.")
    if not sessions:
        return dict(saved=dict(rows=[], sources=[]), synthetic=None)
    if store is None or len(sessions) != 2:
        raise ValueError("Expected a pair of surveys.")
    totals = []
    surveys = []
    for session in sessions:
        timing = _SurveyTiming(session.sources)
        result = _read(store, session.id, None, None, timing)
        if result["state"] not in ("ok", "empty") or timing.truncated:
            raise ValueError("Cannot compare these recordings.")
        totals.append(result["rows"])
        surveys.append(timing.times)

    sources = []
    a, b = surveys
    absent = _SourceTiming()
    for key in sorted(a.keys() | b.keys()):
        sources.append(dict(family=key[0], baseline=a.get(key, absent).summary(),
                            comparison=b.get(key, absent).summary()))
    return dict(saved=dict(rows=totals, sources=sources),
                synthetic=_parser_trial(samples) if all(totals) else None)
