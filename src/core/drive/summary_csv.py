"""Whole-drive device histories in the Quartermaster spreadsheet format."""

import csv
import io
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from src.core.field import codec
from src.core.field.observation import Observation
from src.core.field.security import keep_label
from src.core.wardrive import csv_line, wigle_time


HEADER = (
    "MAC", "Type", "Name", "Security", "Channel", "FrequencyMHz", "Band",
    "FirstSeen", "LastSeen", "Sightings", "LogRows",
    "StrongestRSSI", "StrongestLatitude", "StrongestLongitude", "StrongestTime",
    "WeakestRSSI", "WeakestLatitude", "WeakestLongitude", "WeakestTime",
)
_SIGNED = (11, 12, 13, 15, 16, 17)


@dataclass(frozen=True)
class SummaryFile:
    header: tuple[str, ...]
    rows: tuple[dict[str, str], ...]
    bad: int


def _check(row: dict[str, str]) -> None:
    if row["Type"] not in ("WIFI", "BLE", "BT"):
        raise ValueError("invalid device type")
    if row["MAC"]:
        codec.mac(row["MAC"])
    elif row["Type"] == "WIFI" or not row["Name"].strip():
        raise ValueError("missing device identity")
    for key in ("Sightings", "LogRows"):
        if not row[key].isascii() or not row[key].isdigit():
            raise ValueError("invalid device count")
    for end in ("Strongest", "Weakest"):
        signal, lat, lon, time = (row[end + key] for key in ("RSSI", "Latitude", "Longitude", "Time"))
        if signal or lat or lon or time:
            codec.rssi(int(signal))
            codec.latitude(float(lat))
            codec.longitude(float(lon))
            if not time:
                raise ValueError("missing point time")


def read(text: str) -> SummaryFile:
    lines = io.StringIO(text.removeprefix("\ufeff"), newline="")
    try:
        header = next(csv.reader([lines.readline()], strict=True))
    except csv.Error as exc:
        raise ValueError("invalid summary header") from exc
    if tuple(header) != HEADER:
        raise ValueError("expected summary header")
    rows = []
    bad = 0
    for line in lines:
        try:
            if not line.endswith("\n"):
                raise ValueError("unfinished summary row")
            cells = next(csv.reader([line], strict=True))
            row = dict(zip(HEADER, cells, strict=True))
            _check(row)
        except (ValueError, csv.Error):
            bad += 1
        else:
            rows.append(row)
    return SummaryFile(HEADER, tuple(rows), bad)


def write(rows: Iterable[Mapping | Sequence]) -> str:
    lines = [csv_line(HEADER)]
    for row in rows:
        cells = [row[key] for key in HEADER] if isinstance(row, Mapping) else row
        if len(cells) != len(HEADER):
            raise ValueError("expected 19 summary columns")
        lines.append(csv_line(cells, _SIGNED))
    return "\n".join(lines) + "\n"


def _point(obs: Observation | None) -> tuple[str, ...]:
    if obs is None:
        return ("", "", "", "")
    return (str(obs.rssi), f"{obs.lat:.7f}", f"{obs.lon:.7f}", wigle_time(obs.heard_at))


def _security(auth: str) -> str:
    if auth == "[ESS]":
        return "OPEN"
    modes = [mode for mode in ("WPA3", "WPA2", "WPA", "WEP", "OWE")
             if f"[{mode}-" in auth or f"[{mode}]" in auth]
    return "/".join(modes) or auth


@dataclass
class _History:
    kind: str
    address: str
    first: float
    last: float
    name: str = ""
    auth: str = ""
    channel: int | None = None
    frequency: int | None = None
    band: str = ""
    sightings: int = 0
    logged: int = 0
    strongest: Observation | None = None
    weakest: Observation | None = None

    def add(self, obs: Observation) -> None:
        self.sightings += 1
        self.first = min(self.first, obs.heard_at)
        self.last = max(self.last, obs.heard_at)
        if self.address:
            self.name = obs.name or self.name or obs.label or ""
        else:
            self.name = obs.label or obs.name
        self.auth = keep_label(self.auth, obs.auth)
        self.channel = obs.channel or self.channel
        self.frequency = obs.frequency_mhz or self.frequency
        self.band = obs.band or self.band
        if obs.lat is None or obs.rssi is None:
            return
        if self.address:
            self.logged += 1
        if self.strongest is None or obs.rssi > self.strongest.rssi:
            self.strongest = obs
        if self.weakest is None or obs.rssi < self.weakest.rssi:
            self.weakest = obs

    def row(self) -> tuple:
        return (
            self.address.lower(), self.kind.upper(), self.name, _security(self.auth),
            self.channel, self.frequency, self.band,
            wigle_time(self.first), wigle_time(self.last), self.sightings, self.logged,
            *_point(self.strongest), *_point(self.weakest),
        )


def summarize(observations: Iterable[Observation]) -> str:
    histories = {}
    for obs in observations:
        key = (obs.kind, obs.key)
        if key not in histories:
            histories[key] = _History(obs.kind, obs.address or "", obs.heard_at, obs.heard_at)
        histories[key].add(obs)
    return write(history.row() for history in histories.values())
