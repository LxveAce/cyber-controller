"""Receiver decoder options and line formats."""

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from src.core.field.codec import identifier, integer, number
from src.core.field.sdr import DecoderRecord, Receiver


@dataclass(frozen=True)
class DecoderSpec:
    options: dict
    validate: Callable[[dict], dict]
    build_argv: Callable[[dict, Receiver], list[str]]
    parse_line: Callable[[str], DecoderRecord | None]


_OPTIONS = {
    "frequency_hz": {"type": "integer", "min": 24_000_000, "max": 1_766_000_000,
                     "default": 433_920_000},
    "gain_db": {"type": "number", "min": 0, "max": 49.6, "default": "auto"},
}


def _validate(options: dict) -> dict:
    if not isinstance(options, dict) or options.keys() - _OPTIONS.keys():
        raise ValueError("Unknown decoder options.")
    freq = _OPTIONS["frequency_hz"]
    gain = _OPTIONS["gain_db"]
    hz = integer(options.get("frequency_hz", freq["default"]), freq["min"], freq["max"])
    db = options.get("gain_db", gain["default"])
    if db != "auto":
        db = number(db, gain["min"], gain["max"])
    return {"frequency_hz": hz, "gain_db": db}


def _argv(options: dict, receiver: Receiver) -> list[str]:
    if receiver.kind != "rtlsdr":
        raise ValueError("rtl_433 needs an RTL-SDR receiver.")
    index = integer(receiver.index, 0, 2**31 - 1)
    opts = _validate(options)
    # Suppress local configuration files, which can add other output destinations.
    argv = ["rtl_433", "-c", "", "-d", str(index), "-f", str(opts["frequency_hz"]),
            "-F", "json", "-M", "time:unix:usec:utc", "-M", "level"]
    if opts["gain_db"] != "auto":
        argv.extend(["-g", str(opts["gain_db"])])
    if receiver.ppm_applied is not None:
        argv.extend(["-p", str(round(number(receiver.ppm_applied, -1000, 1000)))])
    return argv


def _timestamp(value) -> float:
    if value is None:
        return time.time()
    if not isinstance(value, str):
        return number(value)
    try:
        return float(value)
    except ValueError:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            stamp = datetime.combine(stamp.date(), stamp.time(), UTC)
        return stamp.timestamp()


def _parse_line(text: str) -> DecoderRecord | None:
    if not text.lstrip().startswith("{"):
        return None
    try:
        data = json.loads(text)
        model = identifier(data.pop("model", None))
        device = data.pop("id", "")
        if type(device) not in (str, int):
            return None
        stamp = _timestamp(data.pop("time", None))
        mhz = data.pop("freq", None)
        hz = None if mhz is None else round(number(mhz) * 1_000_000)
        rssi = data.pop("rssi", None)
        snr = data.pop("snr", None)
        fields = {}
        for key, value in data.items():
            if not isinstance(value, (dict, list)):
                fields[key] = value
                if len(fields) == 64:
                    break
        return DecoderRecord.from_json({
            "seq": 0, "job_id": "pending", "time_utc": stamp, "frequency_hz": hz,
            "rssi_db": rssi, "snr_db": snr, "model": model, "device_id": str(device),
            "fields": fields,
        })
    except (ValueError, OverflowError, RecursionError, OSError):
        return None


DECODERS: dict[str, DecoderSpec] = {
    "rtl_433": DecoderSpec(_OPTIONS, _validate, _argv, _parse_line),
}
