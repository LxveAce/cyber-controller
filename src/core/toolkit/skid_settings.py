"""Preview nightlight preferences from an unversioned JSON export."""

import json
from typing import NoReturn


MAX_BYTES = 10_000

_DISPLAY: dict[str, tuple[int, int] | None] = {
    "light": None,
    "mode": (0, 21),
    "brightness": (0, 255),
    "saturation": (0, 255),
    "cycle": (2, 3600),
    "color": (0, 0xFFFFFF),
    "color2": (0, 0xFFFFFF),
}
_VERSION_KEYS = {
    "version", "schema", "schemaversion", "formatversion", "settingsversion", "firmwareversion",
}
_OPTIONS: dict[str, tuple[int, int] | None] = {
    "reverse": None,
    "palette": (0, 5),
    "speed": (1, 100),
    "effectMs": (200, 60_000),
    "nightFloor": (0, 100),
    "strobeDuty": (5, 90),
}


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON key.")
    return obj


def _invalid_constant(_: str) -> NoReturn:
    raise ValueError("Invalid JSON number.")


def _decode(data: str | bytes) -> dict[str, object]:
    if not isinstance(data, (str, bytes)):
        raise ValueError("Supply settings as UTF-8 JSON text or bytes.")
    if len(data) > MAX_BYTES:
        raise ValueError("Settings exceed 10,000 bytes.")
    try:
        text = data.decode("utf-8") if isinstance(data, bytes) else data
        if len(text.encode("utf-8")) <= MAX_BYTES:
            obj = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
            if isinstance(obj, dict):
                return obj
            message = "Expected a settings object."
        else:
            message = "Settings exceed 10,000 bytes."
    except (ValueError, RecursionError):
        # Decoder exceptions can retain the entire export through exception chaining.
        message = "Expected valid UTF-8 settings JSON with unique keys."
    raise ValueError(message)


def preview_skid_settings(data: str | bytes) -> dict[str, int | bool]:
    """Read only the display fields present in a file, without inferring a release.

    Colors are packed RGB integers. The color cycle uses seconds and effectMs
    uses milliseconds. The brightness floor and strobe duty are percentages.
    """
    obj = _decode(data)
    if any(key.lower().replace("_", "").replace("-", "") in _VERSION_KEYS for key in obj):
        raise ValueError("Only unversioned settings exports are supported.")
    if not _DISPLAY.keys() <= obj.keys():
        raise ValueError("Missing required nightlight preferences.")

    preview = {}
    for key, bounds in (_DISPLAY | _OPTIONS).items():
        if key not in obj:
            continue
        value = obj[key]
        if bounds is None:
            if type(value) is not bool:
                raise ValueError(f"Expected a switch for {key}.")
        elif type(value) is not int or not bounds[0] <= value <= bounds[1]:
            raise ValueError(f"Invalid number for {key}.")
        preview[key] = value
    return preview
