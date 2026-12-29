"""Settings read by the app. Routes still decide which choices they offer."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

Kind = Literal["flag", "whole", "number", "text", "list", "map", "speed", "speed or auto"]


class SettingsView(dict[str, Any]):
    """Keep rejected names with an injected load_settings snapshot, outside its JSON."""

    rejected: frozenset[str] = frozenset()


def rejected_in(view, *names: str) -> bool:
    return isinstance(view, SettingsView) and not view.rejected.isdisjoint(names)


@dataclass(frozen=True)
class Setting:
    section: str | None
    key: str
    kind: Kind
    default: Any
    was: tuple[Any, ...] = ()
    keep_on_reset: bool = False

    @property
    def name(self) -> str:
        return f"{self.section}.{self.key}" if self.section else self.key

    def parse(self, value: Any) -> Any:
        """Normalize speeds only. Readers own the contents of maps and lists."""
        if self.kind == "speed or auto" and value is None:
            return None
        if self.kind in ("speed", "speed or auto"):
            if isinstance(value, (str, float, int)) and not isinstance(value, bool):
                speed = int(value)
                if speed > 0:
                    return speed
        elif self.kind == "number":
            if type(value) is int or (type(value) is float and math.isfinite(value)):
                return value
        elif type(value) is _TYPES[self.kind]:
            return value
        raise ValueError(self.name)


_TYPES = {"flag": bool, "whole": int, "text": str, "list": list, "map": dict}

SETTINGS = (
    Setting("serial", "default_port", "text", ""),
    Setting("serial", "default_baud", "speed", 115200),
    # Auto lets each firmware choose its own speed.
    Setting("flash", "flash_baud", "speed or auto", None, (921600,)),
    Setting("safety", "confirm_dangerous", "flag", True),
    Setting("safety", "suppress_all_warnings", "flag", False),
    # An automatic probe could count as a failed password on a locked board.
    Setting("safety", "identify_on_connect", "flag", False),
    Setting("safety", "connect_on_arrival", "flag", False),
    Setting("security", "secure_container", "flag", False),
    Setting("interface", "mode", "text", "pro"),
    Setting("interface", "theme", "text", "dark"),
    Setting("interface", "touch_mode", "text", "auto"),
    Setting("updates", "enabled", "flag", True),
    Setting("updates", "suppressed", "flag", False),
    Setting("updates", "suppressed_at_behind", "whole", 0),
    Setting("updates", "dismissed_version", "text", ""),
    Setting("updates", "offline_error_suppressed", "flag", False),
    Setting("updates", "last_seen_latest", "text", ""),
    Setting("updates", "last_check_iso", "text", ""),
    Setting("drive", "row_policy", "text", "representative"),
    Setting("drive", "ignore", "list", []),
    Setting("drive", "part_rows", "whole", 50000),
    Setting("drive", "link_devices", "flag", False),
    Setting("gps", "source", "text", "auto"),
    Setting("gps", "gpsd_host", "text", "127.0.0.1"),
    Setting("gps", "gpsd_port", "whole", 2947),
    Setting("hostradio", "wifi", "flag", True),
    Setting("hostradio", "ble", "flag", False),
    Setting("hostradio", "deep_scan", "flag", False),
    Setting("hostradio", "deep_scan_plan", "text", "balanced"),
    Setting("hostradio", "deep_scan_adapter", "text", "auto"),
    Setting("hostradio", "tshark_path", "text", ""),
    Setting("scanners", "nodes", "list", [], keep_on_reset=True),
    Setting("scanners", "country", "text", "US"),
    Setting("scanners", "bands", "list", ["2.4", "5"]),
    Setting("scanners", "ble", "flag", False),
    Setting("sdr", "program_paths", "map", {}),
    Setting("sdr", "receivers", "map", {}, keep_on_reset=True),
    Setting("listen", "freq_hz", "whole", 0),
    Setting("listen", "mode", "text", "fm"),
    Setting("listen", "squelch", "whole", 0),
    Setting("listen", "volume", "number", 0.6),
    Setting("aircraft", "source", "text", "auto"),
    Setting("aircraft", "json_dir", "text", ""),
    Setting("aircraft", "max_range_km", "whole", 300),
    Setting("lora", "country", "text", ""),
    Setting("lora", "networks", "list", []),
    Setting("lora", "sending", "flag", False),
    Setting("lora", "tx_dbm", "whole", 17),
    Setting("lora", "alias_mt", "text", "", keep_on_reset=True),
    Setting("lora", "alias_mc", "text", "", keep_on_reset=True),
    Setting("lora", "mt_node_id", "whole", 0, keep_on_reset=True),
    Setting("lora", "lorawan", "flag", False),
    Setting("alerts", "enabled", "flag", True),
    Setting("alerts", "categories", "list", []),
    Setting("alerts", "mute", "list", []),
    Setting("alerts", "sounds", "map", {}),
    Setting("alerts", "placement", "text", "bottom"),
    Setting("alerts", "volume", "text", "medium"),
    Setting("alerts", "watch", "list", []),
    Setting("alerts", "skip", "list", []),
    Setting("alerts", "recon_display_min", "text", "low"),
    Setting("alerts", "recon_alert_min", "text", "medium"),
    Setting("alerts", "recon_categories", "list", [
        "flock", "axon", "glasses", "skimmer", "raven", "airtag", "drone",
        "alpr", "camera", "samsung_tag", "google_tag", "tile", "ring", "hacker",
        "karr",
    ]),
    Setting("uploads", "wigle_token", "text", "", keep_on_reset=True),
    Setting("uploads", "wdgwars_token", "text", "", keep_on_reset=True),
    Setting("uploads", "wardrift_key", "text", "", keep_on_reset=True),
    Setting("uploads", "wardrift_reporter", "text", "", keep_on_reset=True),
    Setting("uploads", "wardrift_sequence", "whole", 0, keep_on_reset=True),
    Setting("uploads", "auto_upload", "flag", False),
    Setting("ruview", "url", "text", "", keep_on_reset=True),
    Setting("ruview", "token", "text", "", keep_on_reset=True),
    Setting(None, "_interface_mode_ack", "flag", False),
    Setting(None, "_disclaimer_ack", "flag", False, keep_on_reset=True),
)

BY_NAME = {row.name: row for row in SETTINGS}
# The older settings view compares whole sections. Its folder is resolved on demand.
DEFAULTS: dict[str, Any] = {"vault": {}}
for row in SETTINGS:
    section = DEFAULTS.setdefault(row.section, {}) if row.section else DEFAULTS
    section[row.key] = row.default


def older(raw: dict[str, Any]) -> bool:
    serial = raw.get("serial")
    return isinstance(serial, dict) and "timeout" in serial


def settled(raw: dict[str, Any]) -> dict[str, Any]:
    """Older writers saved every default. Only switches keep an ambiguous choice."""
    if not older(raw):
        return raw
    result = {key: value.copy() if isinstance(value, dict) else value
              for key, value in raw.items()}
    del result["serial"]["timeout"]
    for row in SETTINGS:
        if row.kind == "flag":
            continue
        fields = result.get(row.section)
        if not isinstance(fields, dict) or row.key not in fields:
            continue
        value = fields[row.key]
        if value not in (row.default, *row.was):
            continue
        # False and 0.0 compare equal to 0. Malformed values must survive the next save.
        try:
            row.parse(value)
        except (ValueError, OverflowError):
            continue
        del fields[row.key]
    return result
