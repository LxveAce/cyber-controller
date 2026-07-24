"""Look up the registered vendor of a MAC address offline. Local, randomized and multicast
addresses have no assigned vendor and yield an empty string.

The bundled table (``src/config/oui_table.tsv.gz``) is generated from the public IEEE
registry (https://standards-oui.ieee.org/oui/oui.csv) by ``scripts/gen_oui_table.py`` and is
lazy-loaded on first lookup. Merge local registry updates with load_ieee_csv or load_manuf.
"""
from __future__ import annotations

import csv
import gzip
import logging
import re
import zlib
from pathlib import Path

from src.core.resources import resource_path

log = logging.getLogger(__name__)

# resource_path finds the bundled vendor table under _MEIPASS in PyInstaller builds.
_TABLE_PATH = resource_path("src", "config", "oui_table.tsv.gz")
_HEX6 = re.compile(r"[0-9A-Fa-f]{6}")
_NON_HEX = re.compile(r"[^0-9A-Fa-f]")

# Lazy cache: OUI prefix (6 uppercase hex) -> organization name. None until first load.
_table: dict[str, str] | None = None


def normalize_oui(mac: str) -> str | None:
    """Return six uppercase hex digits or None. Strip colons, hyphens, periods and spaces.
    Require all 12 hex digits because synthetic keys like ``idx:COM7:196`` can contain enough
    hex for a false OUI match (DC7196). Reject multicast and locally administered addresses,
    including randomized ones, because they have no IEEE vendor.
    """
    if not mac:
        return None
    hex_only = _NON_HEX.sub("", mac)
    if len(hex_only) < 12:   # A partial address has no reliable OUI.
        return None
    first_octet = int(hex_only[:2], 16)
    if first_octet & 0b01:   # multicast / group address
        return None
    if first_octet & 0b10:   # locally administered (randomized privacy MAC) — no IEEE vendor
        return None
    return hex_only[:6].upper()


def _load_table() -> dict[str, str]:
    """Load the gzipped prefix and organization table on first use. Publish the dictionary only
    after a complete read. Missing, corrupt, truncated or misencoded data yields an empty
    table so optional vendor lookup cannot break ingestion or the targets page.
    """
    global _table
    if _table is not None:
        return _table
    tbl: dict[str, str] = {}
    try:
        with gzip.open(_TABLE_PATH, "rt", encoding="utf-8") as f:
            for line in f:
                pref, _sep, name = line.partition("\t")
                name = name.rstrip("\n")
                if len(pref) == 6 and name:
                    tbl[pref.upper()] = name
    except FileNotFoundError:
        log.warning("OUI table missing at %s; vendor lookups will return ''", _TABLE_PATH)
        tbl = {}
    except (OSError, EOFError, UnicodeDecodeError, zlib.error) as exc:
        # Treat a damaged table as missing so lookups still work without vendor names.
        log.warning("OUI table %s unreadable (%s); vendor lookups return ''", _TABLE_PATH, exc)
        tbl = {}
    _table = tbl
    return _table


def lookup_vendor(mac: str) -> str:
    """Resolve *mac* to its IEEE-registered vendor, or "" if unknown / not vendor-assigned."""
    pref = normalize_oui(mac)
    if pref is None:
        return ""
    return _load_table().get(pref, "")


def load_ieee_csv(path: str | Path) -> int:
    """Merge a full IEEE OUI CSV (``Registry,Assignment,Organization Name,Address``) into the live
    table for complete/refreshed coverage. Returns the number of OUIs merged."""
    table = _load_table()
    added = 0
    with open(path, newline="", encoding="utf-8", errors="replace") as f:
        for row in csv.reader(f):
            if len(row) < 3:
                continue
            pref, name = row[1].strip().upper(), row[2].strip()
            if _HEX6.fullmatch(pref) and name and name.lower() != "private":
                table[pref] = name
                added += 1
    return added


def load_manuf(path: str | Path) -> int:
    """Merge a Wireshark ``manuf`` file (``AA:BB:CC<TAB>Short[<TAB>Long]``) into the live table.
    Only 24-bit OUIs are used (longer MA-M/MA-S blocks are skipped). Returns the number merged."""
    table = _load_table()
    added = 0
    with open(path, encoding="utf-8", errors="replace") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            token = parts[0].split("/")
            if len(token) == 2 and token[1].strip() != "24":
                continue  # a sub-OUI (MA-M/MA-S) block — we key strictly on 24-bit prefixes
            pref = _NON_HEX.sub("", token[0])[:6].upper()
            name = parts[1].strip() if len(parts) > 1 else ""
            if _HEX6.fullmatch(pref) and name:
                table[pref] = name
                added += 1
    return added
