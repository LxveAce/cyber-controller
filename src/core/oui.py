"""Look up the registered vendor of a MAC address offline. Local, randomized and multicast
addresses have no assigned vendor and yield an empty string.

The bundled table (``src/config/oui_table.tsv.gz``) is generated from the public IEEE
registry via Wireshark's manuf file by ``scripts/gen_oui_table.py`` and is
lazy-loaded on first lookup. Merge local registry updates with load_ieee_csv or load_manuf.
"""
from __future__ import annotations

import csv
import gzip
import logging
import re
import zlib
from dataclasses import dataclass
from pathlib import Path

from src.core.resources import resource_path

log = logging.getLogger(__name__)

# resource_path finds the bundled vendor table under _MEIPASS in PyInstaller builds.
_TABLE_PATH = resource_path("src", "config", "oui_table.tsv.gz")
_HEX6 = re.compile(r"[0-9A-Fa-f]{6}")
_MANUF_WIDTHS = {"24": 6, "28": 7, "36": 9}
_MAC = re.compile(
    r"(?:[0-9a-f]{12}|[0-9a-f]{2}([: -])[0-9a-f]{2}(?:\1[0-9a-f]{2}){4}"
    r"|[0-9a-f]{4}(?:\.[0-9a-f]{4}){2})", re.IGNORECASE
)
_NON_HEX = re.compile(r"[^0-9A-Fa-f]")


@dataclass(frozen=True)
class Registration:
    prefix: str
    organization: str
    source: str


@dataclass(frozen=True)
class NoRegistration:
    reason: str


# Keep the bundled names compact. Imports carry provenance with each replacement.
_table: dict[str, str | Registration] | None = None


def _clean_mac(mac: str | None) -> str | NoRegistration:
    if not mac or not _MAC.fullmatch(mac):
        return NoRegistration("A complete device address is required.")
    full = _NON_HEX.sub("", mac).upper()
    if full == "000000000000":
        return NoRegistration("An all-zero address has no maker.")
    first = int(full[:2], 16)
    if first & 1:
        return NoRegistration("A group address has no individual maker.")
    if first & 2:
        return NoRegistration("A locally assigned address has no registered maker.")
    return full


def normalize_oui(mac: str | None) -> str | None:
    """Return six uppercase hex digits or None. Strip colons, hyphens, periods and spaces.
    Require all 12 hex digits because synthetic keys like ``idx:COM7:196`` can contain enough
    hex for a false OUI match (DC7196). Reject multicast and locally administered addresses,
    including randomized ones, because they have no IEEE vendor.
    """
    full = _clean_mac(mac)
    return full[:6] if isinstance(full, str) else None


def _load_table() -> dict[str, str | Registration]:
    """Load the gzipped prefix and organization table on first use. Publish the dictionary only
    after a complete read. Missing, corrupt, truncated or misencoded data yields an empty
    table so optional vendor lookup cannot break ingestion or the targets page.
    """
    global _table
    if _table is not None:
        return _table
    tbl: dict[str, str | Registration] = {}
    try:
        with gzip.open(_TABLE_PATH, "rt", encoding="utf-8") as f:
            for line in f:
                pref, _sep, name = line.partition("\t")
                name = name.rstrip("\n")
                # Variable-length prefixes: 6 hex = 24-bit MA-L, 7 = 28-bit MA-M, 9 = 36-bit MA-S.
                if len(pref) in (6, 7, 9) and name:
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


def lookup_registration(mac: str | None) -> Registration | NoRegistration:
    """Prefer a suballocation to the administrator of the enclosing block."""
    full = _clean_mac(mac)
    if isinstance(full, NoRegistration):
        return full
    table = _load_table()
    if not table:
        return NoRegistration("The offline maker registry is unavailable.")
    for n in (9, 7, 6):   # MA-S (36-bit) -> MA-M (28-bit) -> MA-L (24-bit)
        prefix = full[:n]
        org = table.get(prefix)
        if isinstance(org, Registration):
            return org
        if org:
            return Registration(prefix, org, "IEEE registration via Wireshark manuf")
    return NoRegistration("No registration in the offline maker registry covers this address.")


def lookup_vendor(mac: str | None) -> str:
    """Return the registered organization or an empty string."""
    result = lookup_registration(mac)
    return result.organization if isinstance(result, Registration) else ""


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
                table[pref] = Registration(pref, name, "local CSV")
                added += 1
    return added


def load_manuf(path: str | Path) -> int:
    """Merge Wireshark ``MAC[/bits]<TAB>Short[<TAB>Long]`` records and return the count. Accept
    24-, 28- and 36-bit prefixes like the bundled table. Prefer the full name in column
    three.
    """
    table = _load_table()
    added = 0
    with open(path, encoding="utf-8", errors="replace") as f:
        for raw in f:
            line = raw.rstrip("\n")
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            block, slash, bits = parts[0].strip().partition("/")
            nhex = _MANUF_WIDTHS.get(bits.strip()) if slash else 6
            if nhex is None or not re.fullmatch(r"[0-9A-Fa-f:.-]+", block):
                continue
            digits = _NON_HEX.sub("", block).upper()
            if not slash and len(digits) != 6:
                continue
            if len(digits) > 12 or digits[nhex:].strip("0"):
                continue
            pref = digits[:nhex]
            full = parts[2].strip() if len(parts) > 2 and parts[2].strip() else ""
            name = full or (parts[1].strip() if len(parts) > 1 else "")
            if len(pref) == nhex and name:
                table[pref] = Registration(pref, name, "local manuf")
                added += 1
    return added
