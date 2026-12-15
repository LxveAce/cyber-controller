"""Regional LoRa listening turns and packet airtime."""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Iterator
from importlib.resources import files

from src.protocols.meshtastic_ref import modem_preset_name, region_name

_PLANS = files("src.config").joinpath("lora", "plans.json")
_BY_COUNTRY = {
    country: band
    for band in json.loads(_PLANS.read_text(encoding="utf-8"))
    for country in band["countries"]
}


def _fits(freq_hz: int, bw_hz: int) -> bool:
    half = bw_hz / 2
    return freq_hz - half >= 868_000_000 - 1 and freq_hz + half <= 923_200_000 + 1


def _mesh_profiles(band: dict) -> Iterator[tuple[str, dict]]:
    low, high = band["slots_hz"]
    for preset, bw_hz, cr in ((0, 250_000, 5), (9, 500_000, 8)):
        slots = (high - low) // bw_hz
        if not slots:
            continue
        label = modem_preset_name(preset).title().replace("_", "")
        channel_hash = 5381
        for byte in label.encode("ascii"):
            channel_hash = (33 * channel_hash + byte) & 0xFFFFFFFF
        freq_hz = low + (channel_hash % slots) * bw_hz + bw_hz // 2
        if _fits(freq_hz, bw_hz):
            yield label.lower(), {
                "network": "meshtastic", "label": label, "freq_hz": freq_hz,
                "bw_hz": bw_hz, "sf": 11, "cr": cr, "sync_word": 0x2B, "preamble": 16,
            }

    public = band.get("meshcore")
    if public and _fits(public["freq_hz"], public["bw_hz"]):
        yield "meshcore", {
            "network": "meshcore", "label": "Public", **public,
            "sync_word": 0x12, "preamble": 32 if public["sf"] <= 8 else 16,
        }


def plan_for(country: str, networks: Iterable[str] | None) -> list[dict]:
    """Select mesh turns, appending a drive turn if networks includes lorawan.

    Empty or unavailable choices use LongFast and Public where available.
    A zero dwell holds the only channel.
    """
    band = _BY_COUNTRY.get((country or "").strip().upper())
    if not band:
        return []
    profiles = dict(_mesh_profiles(band))
    default = [profiles[key] for key in ("longfast", "meshcore") if key in profiles]
    # An optional preset alone cannot open a region without a default plan.
    if not default:
        return []

    if isinstance(networks, str):
        networks = (networks,)
    choices = {name.strip().lower() for name in networks or ()}
    if "meshtastic" in choices:
        choices.add("longfast")
    selected = [profile for key, profile in profiles.items() if key in choices]
    turns = default if "all" in choices or not selected else selected
    if "lorawan" in choices and _fits(band["lorawan_hz"], 125_000):
        turns.append({
            "network": "lorawan", "label": "LoRaWAN", "freq_hz": band["lorawan_hz"],
            "bw_hz": 125_000, "sf": 7, "cr": 5, "sync_word": 0x34, "preamble": 8,
            "receive_only": True,
        })
    region = band.get("region") or region_name(band["region_code"])
    for turn in turns:
        turn["region"] = region
        turn["dwell_s"] = 30 if len(turns) > 1 else 0
    return turns


class ListeningPlan:
    """Keep a session's current turn across plan changes using monotonic seconds."""

    def __init__(self) -> None:
        self._turns: list[dict] = []
        self._index = 0
        self._started = 0.0

    def replan(self, turns: list[dict], now: float) -> dict | None:
        previous = self._turns[self._index] if self._turns else None
        self._turns = turns
        for index, turn in enumerate(turns):
            if not previous or (turn["label"], turn["freq_hz"]) != (
                previous["label"], previous["freq_hz"]
            ):
                continue
            self._index = index
            if previous["dwell_s"] != turn["dwell_s"]:
                self._started = now
            break
        else:
            self._index = 0
            self._started = now
        return self.current(now)

    def current(self, now: float) -> dict | None:
        if not self._turns:
            return None
        dwell = self._turns[self._index]["dwell_s"]
        if dwell and now - self._started >= dwell:
            self._index = (self._index + 1) % len(self._turns)
            self._started = now
        return self._turns[self._index]


def airtime_s(n: int, sf: int, bw_hz: int, cr: int, preamble: int) -> float:
    """Seconds for n payload bytes with explicit header, CRC and coding rate 4/cr."""
    if n < 0 or preamble < 0 or bw_hz <= 0 or not 5 <= sf <= 12 or not 5 <= cr <= 8:
        raise ValueError("invalid LoRa packet parameters")
    symbol_s = (1 << sf) / bw_hz
    low_rate = symbol_s > 0.016
    bits = 8 * n - 4 * sf + 28 + 16
    blocks = max(0, math.ceil(bits / (4 * (sf - 2 * low_rate))))
    return (preamble + 4.25 + 8 + blocks * cr) * symbol_s
