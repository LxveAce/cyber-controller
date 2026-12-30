"""Country channel sets and per-scanner sweep plans."""

from dataclasses import dataclass, replace
from time import time

from ..field.node import NodePlan


_LOW = tuple(range(36, 65, 4))
_MID = tuple(range(100, 145, 4))
_HIGH = tuple(range(149, 178, 4))
_BITS24 = {ch: 1 << ch for ch in range(1, 15)}
_BITS5 = {ch: 1 << bit for bit, ch in enumerate(_LOW + _MID + _HIGH, 1)}
_COUNTRIES = {
    code: (top, _LOW + more)
    for codes, top, more in (
        ("01", 11, ()),
        ("US", 11, _MID + _HIGH[:5] + (173, 177)),
        ("CA", 13, _MID + _HIGH[:5] + (173, 177)),
        ("AU", 13, _MID[:5] + _MID[8:] + _HIGH[:5] + (173,)),
        ("BR KR", 13, _MID[:11] + _HIGH[:5]),
        ("CN", 13, _HIGH[:5]),
        ("GB HK MX TW", 13, _MID + _HIGH[:5]),
        ("JP", 13, _MID),
        ("NZ", 13, _MID + _HIGH[:7]),
        ("AT BE BG CH CY CZ DE DK EE ES FI FR GR HR HU IE IN IS IT LI LT LU LV "
         "MT NL NO PL PT RO SE SI SK", 13, _MID[:11] + _HIGH[:7]),
    )
    for code in codes.split()
}
_ACTIVE_MIN, _ACTIVE_MAX, _PASSIVE = 30, 80, 110


def countries() -> tuple[str, ...]:
    """Every code with channels of its own. Any other code is planned as "01"."""
    return tuple(sorted(_COUNTRIES))


def _country(country):
    code = (country or "US").strip().upper()
    return code if code in _COUNTRIES else "01"


def channels_for(country="US") -> tuple[list[int], list[int]]:
    top, five = _COUNTRIES[_country(country)]
    return list(range(1, top + 1)), list(five)


def masks(ch24, ch5) -> tuple[int, int]:
    """Bit zero means skip the entire band."""
    try:
        return (sum(_BITS24[ch] for ch in set(ch24)) or 1,
                sum(_BITS5[ch] for ch in set(ch5)) or 1)
    except KeyError as exc:
        raise ValueError("invalid channel for band") from exc


def _dwell(ch):
    if 12 <= ch <= 14 or 52 <= ch <= 144 or ch >= 169:
        return _PASSIVE
    return _ACTIVE_MAX


@dataclass(frozen=True)
class _Radio:
    id: str
    caps: frozenset[str]
    weight: int
    ble: bool

    def load(self, channels):
        return self.weight * sum(map(_dwell, channels))


def _active(nodes, ble):
    ready = [n for n in nodes if n.get("id") and n.get("saved", True)
             and n.get("link_state", "ready") == "ready"
             and str(n.get("protocol", "1")) == "1"]
    hubs = {n["id"] for n in ready if n.get("is_hub") or n.get("role") == "hub"}
    now = time()
    radios = {}
    for node in ready:
        key = node["id"]
        if key in hubs:
            continue
        caps = frozenset(node.get("capabilities", ()))
        weight = 100
        if node.get("role") == "air" or (not node.get("role") and node.get("wireless")):
            heard = node.get("last_heard_at")
            if not hubs or not caps or not node.get("protocol") or not heard or now - heard >= 30:
                continue
            weight = 135 if (node.get("hops") or 1) > 1 else 115
        if key not in radios or weight < radios[key].weight:
            enabled = bool(ble and node.get("ble_enabled") and "ble" in caps)
            radios[key] = _Radio(key, caps, weight, enabled)
    return [radios[key] for key in sorted(radios)]


def _partition(radios: list[_Radio], channels: list[int]) -> dict[_Radio, list[int]]:
    # A later run can equalize two peaks, so retain the best peak per crossing count.
    states = {(0, 0): (0, ())}
    for radio in radios:
        following = {}
        for (start, crossings), (peak, cuts) in states.items():
            duration = 0
            for end in range(start, len(channels) + 1):
                if end > start:
                    duration += _dwell(channels[end - 1])
                if end > start + 1:
                    crossings += (channels[end - 2] < 15) != (channels[end - 1] < 15)
                key = end, crossings
                cost = max(peak, duration * radio.weight)
                if key not in following or cost < following[key][0]:
                    following[key] = cost, cuts + (end,)
        states = following

    _, _, cuts = min(
        (peak, count, cuts)
        for (end, count), (peak, cuts) in states.items()
        if end == len(channels)
    )
    return {radio: channels[start:end]
            for radio, start, end in zip(radios, (0,) + cuts, cuts)}


def _place(shares, radios, ch, *, duplicate=False):
    def rank(radio):
        assigned = shares[radio]
        if duplicate:
            penalty = not any(other < 15 for other in assigned)
        else:
            penalty = any((other < 15) != (ch < 15) for other in assigned)
        return radio.load(assigned), penalty, radio.id

    eligible = [r for r in radios if ch not in shares[r]]
    if eligible:
        shares[min(eligible, key=rank)].append(ch)


def _mixed(single, dual, low, high, extra):
    # A block must remain contiguous in its own channel list.
    has_block = any("block" in r.caps for r in dual)
    skipped = [ch for ch in high if has_block and ch in (104, 108)]
    common = [ch for ch in high if ch not in skipped]
    start = len(low) if single else 0
    best = None
    for cut in range(start, -1, -1):
        shares = _partition(single, low[:cut]) | _partition(dual, low[cut:] + common)
        peak = max(r.load(share) for r, share in shares.items())
        if best is None or peak < best:
            best, chosen = peak, shares

    free = [r for r in dual if "block" not in r.caps]
    for ch in skipped:
        _place(chosen, free, ch)
    for ch in extra:
        preferred = [r for r in single if "block" not in r.caps and ch not in chosen[r]]
        _place(chosen, preferred or free, ch)
    return chosen


def _greedy(wifi, low, high, extra):
    shares = {r: [] for r in wifi}
    block_order = [ch for ch in low + high if ch not in (104, 108)]
    pending = []
    for band, channels in (("wifi24", low), ("wifi5", high)):
        receivers = [r for r in wifi if band in r.caps]
        if not receivers:
            continue
        if all("block" in r.caps for r in receivers):
            runs = _partition(receivers, [ch for ch in channels if ch in block_order])
            for radio, run in runs.items():
                shares[radio].extend(run)
        else:
            pending.extend(channels)

    def accepts(radio, ch):
        if ("wifi24" if ch < 15 else "wifi5") not in radio.caps:
            return False
        if "block" not in radio.caps:
            return True
        if ch not in block_order:
            return False
        run = shares[radio] + [ch]
        return block_order.index(max(run)) - block_order.index(min(run)) + 1 == len(run)

    for ch in sorted(pending + extra, key=_dwell, reverse=True):
        _place(shares, [r for r in wifi if accepts(r, ch)], ch)
    return shares


def _allocate(radios, low, high):
    wifi = [r for r in radios if r.caps & {"wifi24", "wifi5"}]
    single = [r for r in wifi if "wifi5" not in r.caps]
    dual = [r for r in wifi if {"wifi24", "wifi5"} <= r.caps]
    extra = [ch for ch in (1, 6, 11) if ch in low and len(radios) >= 3]
    if dual and len(single) + len(dual) == len(wifi):
        if single or any("block" in r.caps for r in dual):
            return _mixed(single, dual, low, high, extra)
        shares = _partition(dual, low + high + extra)
        for ch in extra:
            for share in shares.values():
                if share.count(ch) == 2:
                    share.remove(ch)
                    _place(shares, dual, ch, duplicate=True)
                    break
        return shares

    return _greedy(wifi, low, high, extra)


def plan(nodes: list[dict], country, bands, ble, previous: dict, *,
         after: int = 0) -> dict[str, NodePlan]:
    """Plan a ready fleet. Bands are '2.4' and '5', or None for both. A new plan's version is
    above *after* and above every version in *previous*."""
    code = _country(country)
    low, high = channels_for(code)
    if bands is not None:
        if "2.4" not in bands:
            low = []
        if "5" not in bands:
            high = []
    radios = _active(nodes, ble)
    shares = _allocate(radios, low, high)
    used = {after, *(p.version for p in previous.values())}
    version = max(used) % 0xffffffff + 1
    while version in used:
        version += 1
    plans = {}
    for radio in radios:
        channels = tuple(sorted(shares.get(radio, ())))
        mask24, mask5 = masks((ch for ch in channels if ch < 15),
                              (ch for ch in channels if ch >= 15))
        candidate = NodePlan(version, code, mask24, mask5, _ACTIVE_MIN, _ACTIVE_MAX,
                             _PASSIVE, radio.ble, channels)
        old = previous.get(radio.id)
        if old and 0 < old.version <= 0xffffffff and replace(old, version=version) == candidate:
            plans[radio.id] = old
        else:
            plans[radio.id] = candidate
    return plans
