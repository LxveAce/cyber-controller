"""Build a deterministic local preview solely from caller-supplied facts. Read no logs,
settings, environment, paths, identities, clocks or host state. Output is identical across
runs, machines and input order. Never upload, submit or open an issue.

Allow only listed keys with bounded strings, finite floats, integers of bounded decimal
width, booleans or None for portable JSON. This does not detect or scrub personal information
inside allowed values. Report withheld fields with fixed reasons without truncating values.
Replace invalid labels with a fixed placeholder and reason so every label renders as bounded
UTF-8. Bound both field and allowlist counts.
"""

from __future__ import annotations

import itertools
from typing import Any, Iterable, Mapping

FORMAT = "cc-report-preview-v1"

# Allowlisted values pass through without scrubbing. Free text can contain identifiers, so
# callers must opt in to each such field.
DEFAULT_ALLOW: tuple[str, ...] = (
    "app",
    "build",
    "channel",
    "component",
    "error_code",
    "status",
    "version",
)

# Even a truncated string can leak data. Omit values over the UTF-8 limit.
MAX_VALUE_BYTES = 256

# Replace oversized labels wherever they appear, including omitted keys and allowlist entries.
MAX_KEY_BYTES = 128

# Compare magnitudes before formatting. Converting a large integer to decimal can itself raise
# ValueError under Python's digit limit.
MAX_INT_DIGITS = 40
_INT_ABS_LIMIT = 10 ** MAX_INT_DIGITS  # |value| >= this has more than MAX_INT_DIGITS decimal digits

# Bounded totals: a caller may not force an unbounded preview by supplying an unbounded number of fields
# or an unbounded allowlist. Exceeding either is a structural misuse and raises, deterministically.
MAX_FIELDS = 256
MAX_ALLOW = 256

# No caller bytes may appear in the replacement for an unrenderable label.
PLACEHOLDER_LABEL = "<unrenderable-label>"

# The preview restricts fields but cannot detect personal data in their values.
NOTES: tuple[str, ...] = (
    "Preview includes only explicitly-supplied fields on the allowlist; every other field you "
    "supplied is listed under 'omitted'.",
    "It reads no logs, settings, environment variables, file paths, identities, clocks, or host "
    "state — the only input is the facts you pass in.",
    "Fields are chosen by allowlist, not removed by pattern matching, so this makes no claim to "
    "detect or scrub personal data inside a value you supply.",
    "Nothing here is uploaded or submitted; this is a local preview only.",
)

# Fixed omission reason codes (stable strings, safe to branch on downstream).
REASON_NOT_ALLOWLISTED = "not_allowlisted"
REASON_UNSUPPORTED_TYPE = "unsupported_type"
REASON_TOO_LONG = "too_long"
REASON_INVALID_STRING = "invalid_string"
REASON_INVALID_KEY = "invalid_key"
REASON_TOO_MANY_FIELDS = "too_many_fields"
REASON_TOO_MANY_ALLOW = "too_many_allow"


def _normalize_allow(allow: Iterable[str] | None) -> tuple[str, ...]:
    """Return sorted unique keys as a tuple, defaulting to DEFAULT_ALLOW for None. Raise
    TypeError for non-string entries, a non-iterable or a bare string that would split into
    characters. Read at most MAX_ALLOW + 1 entries so even infinite input raises ValueError
    promptly.
    """
    if allow is None:
        return DEFAULT_ALLOW
    if isinstance(allow, (str, bytes)):
        raise TypeError("allow must be an iterable of str keys, not a single string")
    # One extra entry proves overflow without exhausting a possibly infinite iterable.
    keys = list(itertools.islice(allow, MAX_ALLOW + 1))
    if len(keys) > MAX_ALLOW:
        raise ValueError(f"allow has too many entries (max {MAX_ALLOW}): {REASON_TOO_MANY_ALLOW}")
    for key in keys:
        if type(key) is not str:
            raise TypeError(f"allow keys must be str, got {type(key).__name__}")
    return tuple(sorted(set(keys)))


def _check_value(value: Any) -> tuple[bool, str | None]:
    """``(ok, reason)`` for a supplied value. Accepts ``None``/bool/int/finite float/bounded str."""
    # ``None`` is a legitimate explicit value (e.g. status not yet known) and is kept as JSON null.
    if value is None:
        return True, None
    # Booleans render as JSON literals and need no decimal width check.
    if isinstance(value, bool):
        return True, None
    if type(value) is int:
        if -_INT_ABS_LIMIT < value < _INT_ABS_LIMIT:
            return True, None
        return False, REASON_TOO_LONG
    if type(value) is float:
        # Reject non-finite numbers for strict JSON.
        if value != value or value in (float("inf"), float("-inf")):
            return False, REASON_UNSUPPORTED_TYPE
        return True, None
    if type(value) is str:
        try:
            encoded = value.encode("utf-8")  # a lone surrogate is not encodable
        except UnicodeEncodeError:
            return False, REASON_INVALID_STRING
        if len(encoded) > MAX_VALUE_BYTES:
            return False, REASON_TOO_LONG
        return True, None
    return False, REASON_UNSUPPORTED_TYPE


def _safe_label(key: Any) -> tuple[str, str | None]:
    """Return (key, None) for strings encodable in at most MAX_KEY_BYTES of UTF-8. For other
    types, lone surrogates or oversized keys return (PLACEHOLDER_LABEL, REASON_INVALID_KEY)
    so no invalid caller bytes reach the preview or rendering.
    """
    if type(key) is not str:
        return PLACEHOLDER_LABEL, REASON_INVALID_KEY
    try:
        encoded = key.encode("utf-8")  # a lone surrogate is not encodable
    except UnicodeEncodeError:
        return PLACEHOLDER_LABEL, REASON_INVALID_KEY
    if len(encoded) > MAX_KEY_BYTES:
        return PLACEHOLDER_LABEL, REASON_INVALID_KEY
    return key, None


def build_preview(facts: Mapping[str, Any], *, allow: Iterable[str] | None = None) -> dict[str, Any]:
    """Return a stable dict with format, sorted allowlist (allow), included scalars in key
    order, sorted omitted labels, omitted_detail mapping each to its reason, and fixed notes.
    Use only supplied fields. Keep original immutable values without mutating facts or
    reading the environment.

    Every label must be bounded UTF-8. Report invalid keys under PLACEHOLDER_LABEL with a
    fixed reason. Raise TypeError for a non-mapping and ValueError above MAX_FIELDS or
    MAX_ALLOW.
    """
    if not isinstance(facts, Mapping):
        raise TypeError(f"facts must be a mapping, got {type(facts).__name__}")
    if len(facts) > MAX_FIELDS:
        raise ValueError(f"facts has too many keys (max {MAX_FIELDS}): {REASON_TOO_MANY_FIELDS}")
    allowed = _normalize_allow(allow)
    allowed_set = set(allowed)

    included: dict[str, Any] = {}
    omitted_detail: dict[str, str] = {}
    saw_invalid_key = False

    for key, value in facts.items():
        label, label_reason = _safe_label(key)
        if label_reason is not None:
            # A valid key can equal PLACEHOLDER_LABEL. Track invalid keys separately so
            # insertion order cannot decide which reason survives the collision. Never copy
            # bytes from invalid keys.
            saw_invalid_key = True
            continue
        if key not in allowed_set:
            omitted_detail[label] = REASON_NOT_ALLOWLISTED
            continue
        ok, reason = _check_value(value)
        if ok:
            included[key] = value
        else:
            omitted_detail[label] = reason or REASON_UNSUPPORTED_TYPE

    # Report invalid keys once. That reason takes precedence even if a literal placeholder key
    # was also omitted.
    if saw_invalid_key:
        omitted_detail[PLACEHOLDER_LABEL] = REASON_INVALID_KEY

    # Every allowlist entry is also an emitted label; sanitize any that is not itself renderable. An
    # unrenderable entry is inert for matching (no renderable supplied key can equal it), so using the
    # raw entries above for ``allowed_set`` is safe while the displayed list stays fully encodable.
    allow_display = sorted({_safe_label(entry)[0] for entry in allowed})

    return {
        "format": FORMAT,
        "allow": allow_display,
        "included": {k: included[k] for k in sorted(included)},
        "omitted": sorted(omitted_detail),
        "omitted_detail": {k: omitted_detail[k] for k in sorted(omitted_detail)},
        "notes": list(NOTES),
    }


def _render_scalar(value: Any) -> str:
    """Deterministic display form of an included scalar."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def render_text(preview: Mapping[str, Any]) -> str:
    """Format an existing preview deterministically without reading or deriving new facts."""
    lines: list[str] = [f"# {preview.get('format', FORMAT)}", ""]

    included = preview.get("included") or {}
    lines.append("## Included fields")
    if included:
        for key in included:  # already stored in sorted order by build_preview
            lines.append(f"{key}: {_render_scalar(included[key])}")
    else:
        lines.append("(none)")

    detail = preview.get("omitted_detail") or {}
    lines += ["", "## Omitted fields (withheld from this preview)"]
    omitted = preview.get("omitted") or []
    if omitted:
        for label in omitted:
            lines.append(f"{label}  -- {detail.get(label, 'omitted')}")
    else:
        lines.append("(none)")

    lines += ["", "## Notes"]
    for note in preview.get("notes") or NOTES:
        lines.append(f"- {note}")

    return "\n".join(lines)
