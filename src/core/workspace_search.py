"""Search redacted incident records offline. Treat filenames and URLs as text. Never discover
records, perform I/O or import the parser or export layer. Local SUPPORTED_TYPES and STATUSES
mirror incident_import and the three record statuses to avoid import-time filesystem access.

Project each row to _RECORD_FIELDS before matching or returning it. Extra fields such as raw,
node and src must never leak. Only status, category and reason participate in
case-insensitive substring search. Combine with exact category and status filters using AND.
Sort deterministically by position then status, category and reason without fuzzy matching,
repair or ranking.

Check MAX_RECORDS (the parser line cap) and MAX_QUERY_CHARS before scanning. Reject excess
with fixed codes without truncating. Synthetic input only.
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

# Unknown categories are errors. An empty result could look like a valid search with no
# matches.
SUPPORTED_TYPES = frozenset({
    "EVILTWIN", "BEACON_FORGE", "DEAUTH_FORGE", "DEAUTH_FLOOD", "PROBE_FLOOD", "CSA_SPOOF", "SSID_CONFUSION",
})

# The three record statuses a redacted projection can carry, mirrored from the import/export layer.
STATUSES = frozenset({"admitted", "unsupported", "malformed"})

# Apply the export allowlist before searching or returning records so extra fields cannot leak
# through a match.
_RECORD_FIELDS: Tuple[str, ...] = ("line", "status", "category", "ts", "epoch", "reason")

# Keep line numbers and clocks out of text searches.
SEARCHABLE_FIELDS: Tuple[str, ...] = ("status", "category", "reason")

MAX_RECORDS = 10_000          # mirrors incident_import.MAX_LINES; a larger supplied set is a fixed error
MAX_QUERY_CHARS = 256         # plain-text query bound; a longer query is a fixed error, never truncated-and-run

# Empty strings, "all" and None leave this filter unset.
_ANY = frozenset({"all", ""})


class SearchError(ValueError):
    """A bounded, fixed-code search-input error. The ``code`` is a constant label; no supplied value is ever
    interpolated into it, so an error can never echo raw record content back to a caller or a log."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _safe_record(rec: Mapping[str, Any]) -> Dict[str, Any]:
    """Project one supplied record to the fixed safe field allowlist, dropping every unlisted key.

    ``line``/``ts``/``epoch`` keep their value only when it is a real ``int`` (``bool`` excluded), else ``None``;
    ``status``/``category``/``reason`` keep their value only when it is a real ``str``, else ``""``. This means a
    caller cannot smuggle a non-string object into the text scan, and cannot surface any field outside the
    allowlist."""
    if not isinstance(rec, Mapping):
        raise SearchError("record-not-a-mapping")
    out: Dict[str, Any] = {}
    for key in ("line", "ts", "epoch"):
        val = rec.get(key)
        out[key] = val if (type(val) is int) else None
    for key in ("status", "category", "reason"):
        val = rec.get(key)
        out[key] = val if isinstance(val, str) else ""
    return out


def _sort_key(rec: Mapping[str, Any]) -> Tuple[Any, ...]:
    """A total-order deterministic sort key: real positions first in ascending order, position-less records
    last, then status/category/reason to break any tie. Never compares an int against ``None`` (which would
    raise), because the leading flag separates the two groups."""
    line = rec.get("line")
    has_line = type(line) is int
    return (0 if has_line else 1, line if has_line else 0,
            rec.get("status") or "", rec.get("category") or "", rec.get("reason") or "")


def _normalize_choice(value: Optional[str], allowed: "frozenset[str]", error_code: str) -> Optional[str]:
    """None or the any sentinel disables this filter. Otherwise require an exact allowed
    category or status. Non-strings raise TypeError and unknown choices give a fixed error.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"{error_code} filter must be a string or None")
    if value in _ANY:
        return None
    if value not in allowed:
        raise SearchError(error_code)
    return value


def _normalize_text(text: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """Validate the optional plain-text query. Returns ``(needle_lower, echo)`` where *needle_lower* is the
    lowercased substring actually matched (or ``None`` for no text filter) and *echo* is the trimmed original
    for reporting. A non-string (other than ``None``) is a type error; a query longer than the bound is a fixed
    error BEFORE any scan; an all-whitespace/empty query is simply no text filter."""
    if text is None:
        return None, None
    if not isinstance(text, str):
        raise TypeError("text query must be a string or None")
    if len(text) > MAX_QUERY_CHARS:
        raise SearchError("query-too-long")
    trimmed = text.strip()
    if not trimmed:
        return None, None
    return trimmed.lower(), trimmed


def search_records(records: Sequence[Mapping[str, Any]], *, text: Optional[str] = None,
                   category: Optional[str] = None, status: Optional[str] = None) -> Dict[str, Any]:
    """Filter already-redacted rows by substring, category and status together. Check bounds and
    allowed choices before scanning. Apply the export field allowlist before matching and
    return matched in fixed order. Only shape or bound violations raise TypeError or
    SearchError.
    """
    if isinstance(records, (str, bytes, bytearray)) or not isinstance(records, Sequence):
        raise TypeError("records must be a sequence of record mappings")
    if len(records) > MAX_RECORDS:
        raise SearchError("too-many-records")

    needle, echo_text = _normalize_text(text)
    cat = _normalize_choice(category, SUPPORTED_TYPES, "unknown-category")
    st = _normalize_choice(status, STATUSES, "unknown-status")

    matched: List[Dict[str, Any]] = []
    for raw in records:
        rec = _safe_record(raw)
        if st is not None and rec["status"] != st:
            continue
        if cat is not None and rec["category"] != cat:
            continue
        if needle is not None and not any(needle in rec[f].lower() for f in SEARCHABLE_FIELDS):
            continue
        matched.append(rec)

    matched.sort(key=_sort_key)
    return {
        "matched": matched,
        "match_count": len(matched),
        "total_records": len(records),
        "query": {"text": echo_text, "category": cat, "status": st},
    }


def _projection_group(projection: Mapping[str, Any], name: str) -> Sequence[Any]:
    """Return one projection group as a validated sequence. A missing group (absent key or ``None``) is an
    empty group. A PRESENT group of any other shape (a string, a scalar, a mapping) is a fixed-code error, so a
    supplied ``{"events": "bad"}`` can never be iterated character-by-character into invented rows. The item
    SHAPE is checked later, while building rows."""
    val = projection.get(name)
    if val is None:
        return ()
    if not isinstance(val, (list, tuple)):
        raise SearchError("malformed-projection-group")
    return val


def records_from_projection(projection: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """Build searchable rows from the redacted projection as the browser does. Keep a distinct
    row per entry, including duplicates. Admitted rows retain position, fixed label and
    claimed clock. Unsupported and malformed rows keep position and fixed reason.

    Require list or tuple groups when present and mapping entries. Report
    malformed-projection-group or malformed-projection-item without echoing supplied values.
    Check combined lengths before traversal or allocation and reject excess with
    too-many-records.
    """
    if not isinstance(projection, Mapping):
        raise SearchError("projection-not-a-mapping")
    events = _projection_group(projection, "events")
    unsupported = _projection_group(projection, "unsupported")
    malformed = _projection_group(projection, "malformed")
    # Check the combined size before allocating any rows.
    if len(events) + len(unsupported) + len(malformed) > MAX_RECORDS:
        raise SearchError("too-many-records")
    rows: List[Dict[str, Any]] = []
    for e in events:
        if not isinstance(e, Mapping):
            raise SearchError("malformed-projection-item")
        rows.append(_safe_record({"line": e.get("line"), "status": "admitted",
                                   "category": e.get("category"), "ts": e.get("ts"),
                                   "epoch": e.get("epoch"), "reason": ""}))
    for group, items in (("unsupported", unsupported), ("malformed", malformed)):
        for it in items:
            if not isinstance(it, Mapping):
                raise SearchError("malformed-projection-item")
            rows.append(_safe_record({"line": it.get("line"), "status": group,
                                      "category": "", "ts": None, "epoch": None,
                                      "reason": it.get("reason")}))
    return rows
