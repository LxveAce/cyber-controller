"""Regional receive presets and customary uses of overlapping bands."""

import json
from importlib.resources import files


_PLAN = json.loads(files("src").joinpath("config/sdr/bands.json").read_text(encoding="utf-8"))


def _scopes(country: str) -> set[str]:
    code = country.strip().upper() if isinstance(country, str) else ""
    scopes = {"*"}
    if len(code) == 2 and code.isalpha() and code.isascii():
        scopes.add(code)
    if code != "JP":
        scopes.add("outside-JP")
    for region, countries in _PLAN["regions"].items():
        if code in countries:
            scopes.add(region)
    return scopes


def presets(country: str) -> list[dict]:
    scopes = _scopes(country)
    result = []
    for group in _PLAN["presets"]:
        for variant in group["variants"]:
            if scopes.isdisjoint(variant["scope"].split()):
                continue
            preset = {key: group[key] for key in ("key", "title", "mode")}
            preset.update({key: value for key, value in variant.items() if key != "scope"})
            if channels := variant.get("channels_hz"):
                preset.update(
                    channels_hz=channels.copy(), low_hz=min(channels),
                    high_hz=max(channels), step_hz=0,
                )
            result.append(preset)
            break
    return result


def label_ranges(country: str) -> list[dict]:
    """Return inclusive ranges in plan order, including uses without a preset."""
    scopes = _scopes(country)
    return [
        dict(low_hz=low, high_hz=high, title=title)
        for scope, low, high, title in _PLAN["labels_hz"]
        if not scopes.isdisjoint(scope.split())
    ]


def labels(freq_hz: int, country: str, preset: dict | None = None) -> list[str]:
    """Put the active preset first, then the narrowest matching uses in plan order."""
    if not isinstance(freq_hz, (int, float)):
        return []
    matches = [
        (row["high_hz"] - row["low_hz"], row["title"])
        for row in label_ranges(country)
        if row["low_hz"] <= freq_hz <= row["high_hz"]
    ]
    matches.sort(key=lambda match: match[0])
    titles = [title for _, title in matches]
    if preset and preset["low_hz"] <= freq_hz <= preset["high_hz"]:
        if not preset.get("channels_hz") or freq_hz in preset["channels_hz"]:
            titles.insert(0, preset["title"])
    return list(dict.fromkeys(titles))


def step(freq_hz: int, preset: dict, n: int) -> int:
    """Cycle numbered channels in plan order and stop continuous tuning at band edges."""
    if type(freq_hz) is not int or type(n) is not int:
        raise ValueError("Frequency and step count must be integers")
    if channels := preset.get("channels_hz"):
        nearest = min(range(len(channels)), key=lambda i: abs(channels[i] - freq_hz))
        return channels[(nearest + n) % len(channels)]
    low, high = preset["low_hz"], preset["high_hz"]
    spacing = preset["step_hz"]
    if not spacing:
        return preset["start_hz"]
    # Rounding each individual airband step would lose a hertz every three channels.
    index = round((freq_hz - low) / spacing) + n
    last = round((high - low) / spacing)
    return low + round(max(0, min(index, last)) * spacing)
