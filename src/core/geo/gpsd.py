"""One bounded gpsd JSON watch. The position service owns retries."""

import json
import socket
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace
from datetime import datetime, timezone

from src.core.field.codec import heading, integer, nonnegative, number
from src.core.field.files import LineBuffer
from src.core.field.geo import Fix


def _optional(value, parse=nonnegative):
    try:
        return parse(value)
    except ValueError:
        return None


def _utc(value) -> float | None:
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            return stamp.timestamp()
        except (ValueError, OverflowError, OSError):
            pass
    return None


def _position(row: dict, details: dict) -> Fix | None:
    mode = row.get("mode")
    if type(mode) is not int or mode not in (2, 3):
        return None
    alt = _optional(row.get("altMSL"), number)
    if alt is None:
        alt = _optional(row.get("altHAE", row.get("alt")), number)
    try:
        return Fix.from_json({
            "time_utc": details["stamp"],
            "lat": number(row.get("lat")), "lon": number(row.get("lon")),
            "alt_m": alt, "speed_mps": _optional(row.get("speed")),
            "track_deg": _optional(row.get("track"), heading),
            "hdop": details.get("hdop"), "satellites": details.get("satellites"),
            "accuracy_m": _optional(row.get("eph")),
            "epx": _optional(row.get("epx")), "epy": _optional(row.get("epy")),
            "quality": "dgps" if row.get("status") == 2 else f"{mode}d",
            "source": "gpsd", "sure": True,
        })
    except ValueError:
        return None


class _Receiver:
    def __init__(self):
        self.details = {}
        self.fix = None

    def update(self, row: dict, heard: tuple[float, float, bool] | None = None) -> bool:
        """Take one message. *heard* is the monotonic and wall time at which its bytes arrived,
        and whether both were read without a pause."""
        kind = row.get("class")
        if kind == "DEVICES":
            devices = row.get("devices")
            if not isinstance(devices, list):
                return False
            if not devices:
                raise ConnectionError("no gpsd devices")
            row = next((d for d in devices if isinstance(d, dict)), {})
            kind = "DEVICE"
        if kind not in ("DEVICE", "SKY", "TPV"):
            return False
        path = row.get("path" if kind == "DEVICE" else "device")
        if isinstance(path, str) and path and path[:160] != self.details.get("device"):
            self.details = {"device": path[:160]}
            self.fix = None
        if kind == "DEVICE":
            if row.get("activated") == 0:
                raise ConnectionError("gpsd device disconnected")
            return bool(self.details.get("device"))
        if kind == "SKY":
            satellites = row.get("satellites")
            if isinstance(satellites, list):
                used = sum(isinstance(s, dict) and s.get("used") is True for s in satellites)
            else:
                used = _optional(row.get("uSat"), integer)
            hdop = _optional(row.get("hdop"))
            self.details.update(satellites=used, hdop=hdop)
            if self.fix is not None:
                self.fix = replace(self.fix, satellites=used, hdop=hdop)
            return True

        mode = row.get("mode")
        if type(mode) is int and mode in (2, 3) and ("lat" not in row or "lon" not in row):
            return False
        at, received, steady = heard or (time.monotonic(), time.time(), False)
        utc = _utc(row.get("time"))
        self.fix = _position(row, dict(self.details, stamp=received if utc is None else utc))
        if self.fix:
            self.details.update(received=received, at=at, utc=utc, steady=steady,
                                invalid_time=row.get("time") is not None and utc is None)
        else:
            for key in ("received", "at", "utc", "steady", "invalid_time"):
                self.details.pop(key, None)
        self.details["mode"] = mode if type(mode) is int and 0 <= mode <= 3 else 0
        for key in ("altHAE", "altMSL", "epx", "epy", "epv"):
            parse = number if key.startswith("alt") else nonnegative
            self.details[key] = _optional(row.get(key), parse) if self.fix else None
        return True


class Watch:
    def __init__(self):
        self.stop = threading.Event()
        self._lock = threading.Lock()
        self._stream = None

    def cancel(self):
        self.stop.set()
        self._disconnect()

    def _disconnect(self):
        with self._lock:
            stream, self._stream = self._stream, None
        if stream is not None:
            with suppress(OSError):
                stream.shutdown(socket.SHUT_RDWR)
            with suppress(OSError):
                stream.close()

    def run(self, address: tuple[str, int], report: Callable[[Fix | None, dict], None]) -> None:
        if self.stop.is_set():
            return
        stream = socket.create_connection(address, timeout=1.0)
        with self._lock:
            self._stream = stream
        try:
            if not self.stop.is_set():
                self._receive(stream, report)
        finally:
            self._disconnect()

    def _receive(self, stream, report):
        stream.settimeout(0.5)
        stream.sendall(b'?WATCH={"enable":true,"json":true};\n')
        lines = LineBuffer(65536)
        receiver = _Receiver()
        deadline = time.monotonic() + 3.0
        while not self.stop.is_set() and time.monotonic() < deadline:
            try:
                data = stream.recv(8192)
            except TimeoutError:
                continue
            # Message time is paired with these stamps, so decoding must not delay them.
            at, received = time.monotonic(), time.time()
            heard = at, received, time.monotonic() - at < 0.1
            if not data:
                return
            batch = lines.feed(data)
            if lines.dropped:
                return
            for line in batch:
                if self.stop.is_set():
                    return
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(row, dict) and receiver.update(row, heard):
                    deadline = time.monotonic() + 15.0
                    report(receiver.fix, receiver.details.copy())
