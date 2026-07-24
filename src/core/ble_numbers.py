"""Bluetooth SIG company-identifier → vendor name lookup (BLE manufacturer resolver).

A passive enrichment: given the 16-bit company identifier a BLE advertiser puts in its manufacturer-specific
data (``mfg_data[0..1]``, little-endian), resolve it to the registering company — so a BLE row shows
"Apple, Inc." instead of a raw ``76``. LxveOS emits this as ``company=<decimal>`` on its LXVEOS/1 ble line
(the firmware only names ~6 companies on-device, "never mislabelled"; this resolves all of them CC-side).

Mirrors :mod:`src.core.oui`: the bundled gzipped table (``src/config/ble_company_ids.tsv.gz``, ``HEX4<TAB>name``)
is generated from the public Bluetooth SIG Assigned Numbers (via NordicSemiconductor/bluetooth-numbers-database,
MIT — see ``ble_company_ids.SOURCE.md``) and is lazy-loaded on first lookup. An unknown/unparseable id resolves
to "" — we never fabricate a vendor.
"""
from __future__ import annotations

import gzip
import logging
import zlib

from src.core.resources import resource_path

log = logging.getLogger(__name__)

# PyInstaller puts the table under _MEIPASS. A path relative to __file__ would miss it.
_TABLE_PATH = resource_path("src", "config", "ble_company_ids.tsv.gz")

# Lazy cache: 4-hex company id (uppercase) -> company name. None until first load.
_table: dict[str, str] | None = None


def normalize_company(value: object) -> str | None:
    """Return a four-digit uppercase hex key or None for invalid input or values outside
    0..0xFFFF. Accept integers and explicit hex such as ``0x004C`` or ``004c``. Read
    digit-only strings as decimal like LxveOS. Treating ``76`` as hex would name the
    wrong vendor.
    """
    if value is None:
        return None
    if isinstance(value, bool):  # exclude boolean IDs
        return None
    if isinstance(value, int):
        n = value
    else:
        s = str(value).strip().lower()
        if not s:
            return None
        try:
            if s.startswith("0x"):
                n = int(s, 16)
            elif s.isdigit():
                n = int(s)            # firmware reports decimal
            else:
                n = int(s, 16)        # e.g. "4c" / "004c" with hex letters
        except ValueError:
            return None
    if n < 0 or n > 0xFFFF:
        return None
    return "%04X" % n


def _load_table() -> dict[str, str]:
    """Lazy-load the bundled gzipped ``HEX4<TAB>name`` table into the module cache. Publishes only after a
    clean read (never a half-loaded table); any unreadable table degrades to empty (enrichment is optional,
    never critical) rather than raising into BLE ingestion or the analyzer view."""
    global _table
    if _table is not None:
        return _table
    tbl: dict[str, str] = {}
    try:
        with gzip.open(_TABLE_PATH, "rt", encoding="utf-8") as f:
            for line in f:
                key, _sep, name = line.partition("\t")
                name = name.rstrip("\n")
                if len(key) == 4 and name:
                    tbl[key.upper()] = name
    except FileNotFoundError:
        log.warning("BLE company table missing at %s; company lookups return ''", _TABLE_PATH)
        tbl = {}
    except (OSError, EOFError, UnicodeDecodeError, zlib.error) as exc:
        log.warning("BLE company table %s unreadable (%s); company lookups return ''", _TABLE_PATH, exc)
        tbl = {}
    _table = tbl
    return _table


def lookup_company(value: object) -> str:
    """Resolve a BLE company id (int / decimal string / hex string) to its vendor name, or "" if unknown."""
    key = normalize_company(value)
    if key is None:
        return ""
    return _load_table().get(key, "")
