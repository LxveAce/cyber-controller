"""Measure an RTL receiver's clock error separately from applying it."""

import re
import time

from src.config.settings import load_settings, patch_map_entry, patch_settings
from src.core import tool_process
from src.core.field import codec, files
from src.core.field.sdr import Receiver

from . import discovery, programs, runner
from .owner import Busy

_RTL_ID = codec.pattern(r"rtlsdr:[A-Za-z0-9_.-]{1,57}")
_RATE = re.compile(
    r"real sample rate:\s*([0-9]{1,12})\s+current PPM:\s*[+-]?[0-9]{1,9}"
    r"\s+cumulative PPM:\s*([+-]?[0-9]{1,9})\s*", re.I,
)
_ERROR = re.compile(
    r"failed to open|open failed|usb_claim|busy|no supported devices|library error|"
    r"cb transfer status|device disconnected|unsupported tuner|no supported tuner|unknown tuner",
    re.I,
)


def select_receiver(receiver_id: str) -> Receiver:
    """Resolve the current device order while the caller holds the receiver claim."""
    receivers = discovery.list_receivers()
    matches = [device for device in receivers if device.id == receiver_id]
    if len(matches) != 1:
        raise ValueError("Refresh the receiver list and select a unique receiver.")
    device = matches[0]
    if device.owner:
        raise Busy("The receiver is in use.")
    if device.kind == "hackrf":
        if not re.fullmatch(r"[0-9a-fA-F]{32}", device.serial):
            raise ValueError("HackRF requires a 32-digit hexadecimal serial number.")
        return device
    if device.kind != "rtlsdr" or device.index is None or device.index < 0:
        raise ValueError("Choose an RTL-SDR or HackRF receiver.")
    sticks = [item for item in receivers if item.kind == "rtlsdr"]
    serial = device.serial
    if len(sticks) > 1 and (
        not re.fullmatch(r"[a-zA-Z0-9_.-]+", serial)
        or sum(item.serial == serial for item in sticks) != 1
        or (serial.isdecimal() and int(serial) < len(sticks))
    ):
        raise ValueError("Multiple RTL receivers require distinct serials that cannot be indices.")
    if discovery._TV_DRIVERS.intersection(device.label.split()) or discovery._other_rtl_user():
        raise Busy("Another program or TV driver may be using the receiver.")
    return device


def applied_ppm(receiver_id: str) -> int:
    sdr = load_settings().get("sdr")
    receivers = sdr.get("receivers") if isinstance(sdr, dict) else None
    prefs = receivers.get(receiver_id) if isinstance(receivers, dict) else None
    ppm = prefs.get("ppm_applied") if isinstance(prefs, dict) else None
    return ppm if type(ppm) is int and -200 <= ppm <= 200 else 0


def apply(receiver_id: str, ppm: int) -> None:
    _RTL_ID(receiver_id)
    codec.integer(ppm, -200, 200)
    patch_map_entry("sdr", "receivers", receiver_id, {"ppm_applied": ppm}, patch=patch_settings)


def measure(receiver_id: str, *, should_cancel=lambda: False, on_progress=None) -> dict:
    """The caller holds the receiver claim and can pass its cancellation event's is_set."""
    _RTL_ID(receiver_id)
    device = select_receiver(receiver_id)
    program = programs.find("rtl_test")
    if not program:
        raise ValueError("rtl_test is unavailable.")
    stdout = files.LineBuffer(65536)
    readings = files.LiveRing(1000)
    losses = 0
    failure = ""
    total = 0
    matched = not device.serial

    def diagnostic(line):
        nonlocal failure, matched, losses
        if _ERROR.search(line):
            failure = "Receiver error. Check USB access and the tuner."
        for index, serial, _ in discovery._rtl_rows(line):
            if index == device.index:
                matched = serial == device.serial
                if not matched:
                    failure = "The receiver serial number changed."
        used = re.search(r"Using device (\d{1,5}):", line)
        if used and int(used[1]) != device.index:
            failure = "The receiver index changed."

        events = len(re.findall(r"lost at least \d+ bytes", line, re.I))
        losses += events
        if losses > 1 or (total and events):
            failure = "Sample loss after startup or repeated startup loss."

    def receive(chunk):
        nonlocal total
        for line in stdout.feed(chunk):
            diagnostic(line)
            match = _RATE.fullmatch(line.strip())
            if not match or int(match[1]) == 0:
                continue
            ppm = int(match[2])
            readings.add(ppm)
            total += 1
            if on_progress:
                on_progress(total, ppm)

    deadline = time.monotonic() + 120
    end = runner.run_program(
        [program.path, "-d", str(device.index), "-p"], on_line=diagnostic, on_bytes=receive,
        should_cancel=lambda: should_cancel() or time.monotonic() >= deadline,
    )
    receive(b"\n")
    values = readings.items()
    latest = values[len(values) - 1] if values else None
    if not end.seen_gone:
        failure = "The check may still be running."
    elif stdout.dropped or end.dropped or (
        not end.ok and end.code is not tool_process.CANCELLED
    ):
        failure = failure or "Clock measurement ended with incomplete output."
    if not failure:
        if not matched:
            failure = "Could not confirm the receiver serial number."
        elif not values:
            failure = "No sample rate readings."
        elif total < 6:
            failure = "At least six readings are needed."
        elif abs(latest) > 200:
            failure = "The clock correction exceeds 200 ppm."
        elif abs(latest - values[len(values) // 2 - 1]) > 10:
            failure = "The clock drift exceeds 10 ppm."
    current = applied_ppm(receiver_id)
    pending = None if failure else latest
    choices = list(dict.fromkeys(value for value in (0, current, pending) if value is not None))
    return {"ok": not failure, "detail": failure or "Stable clock measurement.",
            "readings": total, "latest_ppm": latest, "ppm_pending": pending,
            "ppm_applied": current, "choices": choices}
