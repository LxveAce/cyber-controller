"""Summarize distinct networks and cumulative channel coverage from WiGLE CSV for offline
planning. Use observed channels so regional and 5 GHz data need no assumed 2.4 GHz defaults.

LAWFUL, OWNER-AUTHORIZED USE ONLY — this only reads a CSV of already-captured broadcast
metadata; it transmits nothing and touches no hardware.
"""
from __future__ import annotations

import csv
import io
import os
from typing import Dict, List, Tuple

from src.core.wardrive import _MAC_RE  # reuse the WiGLE MAC-row validator


def channel_yield(csv_text: str) -> Dict[int, int]:
    """Return distinct network counts by positive channel. Append-only WiGLE files can repeat a
    BSSID when a stronger signal arrives, so count only the first channel seen for each
    BSSID. Skip headers and malformed rows without a real MAC and usable channel.
    """
    channel_of: Dict[str, int] = {}
    for row in csv.reader(io.StringIO(csv_text)):
        if len(row) < 14 or not _MAC_RE.fullmatch(row[0].strip()):
            continue  # pre-header, the "MAC,..." header, or a non-data row
        try:
            ch = int(row[4])  # WIGLE_HEADER: MAC,SSID,AuthMode,FirstSeen,Channel,...
        except (ValueError, IndexError):
            continue
        if ch <= 0:
            continue  # 0 / negative = no real channel reading
        channel_of.setdefault(row[0].strip().upper(), ch)
    counts: Dict[int, int] = {}
    for ch in channel_of.values():
        counts[ch] = counts.get(ch, 0) + 1
    return counts


def _ranked(yields: Dict[int, int]) -> List[Tuple[int, int]]:
    """Sort (channel, count) by descending count, breaking ties by ascending channel."""
    return sorted(yields.items(), key=lambda kv: (-kv[1], kv[0]))


def cumulative_coverage(yields: Dict[int, int]) -> List[Tuple[int, int, float]]:
    """Return (channel, cumulative_networks, cumulative_percent) in busiest-first order. Percent
    uses all distinct networks as the denominator. Empty input returns [].
    """
    total = sum(yields.values())
    out: List[Tuple[int, int, float]] = []
    running = 0
    for ch, n in _ranked(yields):
        running += n
        out.append((ch, running, (running / total * 100.0) if total else 0.0))
    return out


def assign_nodes(yields: Dict[int, int], n: int) -> List[int]:
    """Pick the ``n`` highest-yield channels to assign ``n`` simultaneous radios/nodes to, so a fixed
    number of listeners covers the most networks. Returns channels busiest-first (ties by ascending
    channel). ``n <= 0`` -> ``[]``; ``n`` >= the number of observed channels -> every channel. The set
    comes from the data, never a {1, 6, 11} assumption.
    """
    if n <= 0:
        return []
    return [ch for ch, _ in _ranked(yields)[:n]]


def format_plan(csv_text: str, nodes: int = 3) -> str:
    """Return an ASCII plan with per-channel yield, cumulative coverage and the top channels for
    *nodes*. No I/O.
    """
    yields = channel_yield(csv_text)
    total = sum(yields.values())
    lines = [f"wardrive channel plan - {total} distinct network(s) across {len(yields)} channel(s)"]
    if not yields:
        lines.append("  (no channelled networks found - is this a WiGLE CSV?)")
        return "\n".join(lines)
    lines.append("  yield (distinct networks per channel, busiest first):")
    for ch, running, pct in cumulative_coverage(yields):
        lines.append(f"    ch{ch:<3} {yields[ch]:>4} net  ->  cumulative {running:>4} ({pct:5.1f}%)")
    picks = assign_nodes(yields, nodes)
    if picks:
        covered = sum(yields[ch] for ch in picks)
        pct = covered / total * 100.0 if total else 0.0
        lines.append(f"  assign {nodes} node(s) -> channels {picks}  (covers {covered}/{total} = {pct:.1f}%)")
    return "\n".join(lines)


def wardrive_plan_cli(csv_path: str, nodes: int = 3) -> int:
    """CLI for ``--wardrive-plan``: print the channel-coverage plan for a WiGLE CSV, then exit (0 on
    success, 1 if the file is missing). Read-only, ASCII-only output for console safety.
    """
    if not os.path.isfile(csv_path):
        print(f"[wardrive] no such file: {csv_path}")
        return 1
    with open(csv_path, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()
    print(f"[wardrive] {csv_path}")
    print(format_plan(text, nodes))
    return 0
