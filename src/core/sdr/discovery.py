"""Receiver inventory and short, receive-only device checks."""

import os
import re
import time
from collections import Counter
from pathlib import Path

from src.core import tool_process
from src.core.field.sdr import Receiver

from . import programs

_USB = Path("/sys/bus/usb/devices")
_TV_DRIVERS = {"dvb_usb_rtl28xxu", "dvb_usb_v2", "rtl2832", "rtl2832_sdr"}
_RTL_ROW = re.compile(r"^[ \t]*(\d{1,5}):[ \t]*(.*?)(?:,[ \t]*SN:[ \t]*(.*))?$", re.M)


def _text(value):
    return " ".join(value.replace("\0", "").split())[:40]


def _usb_text(path):
    try:
        return _text(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return ""


def _usb_sticks():
    try:
        ports = sorted(_USB.iterdir())
    except OSError:
        return
    for port in ports:
        if _usb_text(port / "idVendor") != "0bda":
            continue
        product_id = _usb_text(port / "idProduct")
        if product_id not in ("2832", "2838"):
            continue
        maker = _usb_text(port / "manufacturer")
        model = _usb_text(port / "product")
        driver = port / (port.name + ":1.0") / "driver"
        try:
            bound = driver.readlink().name
        except OSError:
            bound = ""
        label = f"{port.name} 0bda:{product_id} {bound}".strip()[:64]
        yield _usb_text(port / "serial"), f"{maker} {model}".strip()[:64], label


def _other_rtl_user():
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            entry = stat.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        process, _, fields = entry.rpartition(")")
        name = process.partition("(")[2]
        if name.startswith(("readsb", "dump1090", "rtl_")):
            status = fields.split()
            if len(status) > 1 and status[1] != str(os.getpid()):
                return True
    return False


def _rtl_rows(output):
    for row in _RTL_ROW.finditer(output):
        yield int(row[1]), _text(row[3] or ""), _text(row[2].replace(", ", " "))


def _rtl_receivers():
    sticks = list(_usb_sticks())
    rows = []
    program = programs.find("rtl_test")
    if program:
        # Ask for an absent index so the tool lists its own order without sampling.
        result = tool_process.capture(
            tool_process.Command([program.path, "-d", "2147483647"], tool_process.Touch.COMPUTER),
            whole=3)
        if result.seen_gone and not isinstance(result.code, tool_process.Cut):
            rows = list(_rtl_rows(result.stderr + "\n" + result.stdout))
    from_usb = not rows
    if from_usb:
        rows = [(index, serial, product) for index, (serial, product, _) in enumerate(sticks)]
    counts = Counter(serial for _, serial, _ in rows)
    for index, serial, product in rows:
        matches = [stick for stick in sticks if stick[0] == serial]
        label = ""
        if from_usb:
            label = sticks[index][2]
        elif len(matches) == 1 and counts[serial] == 1:
            _, model, label = matches[0]
            product = model or product
        unique = (counts[serial] == 1 and re.fullmatch(r"[A-Za-z0-9_.-]+", serial)
                  and not re.fullmatch(r"index\d+", serial))
        suffix = serial if unique else f"index{index}"
        product = product or "RTL-SDR"
        yield Receiver(id=f"rtlsdr:{suffix}", kind="rtlsdr", index=index, serial=serial,
                       product=product, label=label or f"{product} #{index}", tuner="",
                       owner=None, ppm_applied=None, ppm_pending=None, last_check=None)


def _hackrfs(output):
    for index, block in enumerate(re.split(r"(?im)^Found HackRF.*$", output)[1:]):
        serial_line = re.search(r"(?im)^Serial number:\s*([a-z0-9_.-]{1,40})[ \t]*\r?$", block)
        if not serial_line:
            continue
        serial = serial_line[1]
        board = re.search(r"(?im)^Board ID Number:.*?\(([^)\r\n]+)\)", block)
        number = re.search(r"(?im)^Index:\s*(\d{1,5})", block)
        product = _text(board[1]) if board else "HackRF"
        yield Receiver(id=f"hackrf:{serial}", kind="hackrf",
                       index=int(number[1]) if number else index, serial=serial,
                       product=product, label=f"{product} {serial}"[:64], tuner="",
                       owner=None, ppm_applied=None, ppm_pending=None, last_check=None)


def list_receivers() -> list[Receiver]:
    receivers = list(_rtl_receivers())
    program = programs.find("hackrf_info")
    if program:
        result = tool_process.capture(
            tool_process.Command([program.path], tool_process.Touch.COMPUTER), whole=3)
        if result.seen_gone and result.code == 0:
            receivers.extend(_hackrfs(result.stdout + "\n" + result.stderr))
    return receivers


def _report(ok, detail, loss=None):
    return {"at": time.time(), "ok": ok, "detail": detail, "sample_loss": loss}


def _gains(output):
    line = re.search(r"Supported gain values \((\d{1,2})\):([^\r\n]*)", output)
    if not line:
        return []
    values = line[2].split()
    if not 1 <= len(values) <= 64 or len(values) != int(line[1]):
        return []
    try:
        gains = {float(value) for value in values}
    except ValueError:
        return []
    return sorted(gains) if all(-20 <= gain <= 100 for gain in gains) else []


def _rtl_health(receiver, result):
    output = result.stderr + "\n" + result.stdout
    used = re.search(r"Using device (\d{1,5}):", output)
    if used and int(used[1]) != receiver.index:
        return _report(False, "The device index changed. Refresh the receiver list.")
    rows = {index: serial for index, serial, _ in _rtl_rows(output)}
    if rows and receiver.index not in rows:
        return _report(False, "The receiver disappeared.")
    if re.search(r"unsupported tuner|no supported tuner|unknown tuner", output, re.I):
        return _report(False, "Unsupported tuner.")
    if re.search(r"failed to open|open failed|usb_claim|busy|no supported devices", output, re.I):
        return _report(False, "Could not open the receiver. Check the driver and other users.")
    if re.search(r"library error|cb transfer status|device disconnected", output, re.I):
        return _report(False, "USB transfer failed.")
    if receiver.serial and rows.get(receiver.index) != receiver.serial:
        return _report(False, "The receiver serial number could not be matched.")
    if not used and receiver.index not in rows:
        return _report(False, "The receiver could not be identified.")
    if receiver.product == "RTLSDRBlog Blog V4" and "RTL-SDR Blog V4 Detected" not in output:
        return _report(False, "The driver did not recognize the Blog V4.")
    if result.code is not tool_process.TIMED_OUT:
        return _report(False, "The sample test ended before five seconds.")

    losses = list(re.finditer(r"lost at least (\d+) bytes", result.stdout, re.I))
    rate = re.search(r"sample rate:\s*\d|\d\s*(?:bytes|samples) per second", result.stdout, re.I)
    if not losses and not rate and not re.search(r"reading samples", output, re.I):
        return _report(False, "No samples reported.")
    lost = sum(min(10**9, int(event[1].lstrip("0")[:10] or "0")) for event in losses)
    late = sum(event.start() > rate.start() for event in losses) if rate else 0
    if len(losses) > 1 or late:
        return _report(False, f"Loss events: {len(losses)} total, {late} after the first rate reading.", lost)
    tuner = re.search(r"Found ([^\r\n]{1,40}) tuner", output)
    detail = _text(tuner[1]) if tuner else "RTL-SDR"
    gains = _gains(output)
    if gains:
        detail += f", {len(gains)} gains up to {max(gains):g} dB"
    detail += ". Startup loss only." if losses else ". Samples received."
    return _report(True, detail, lost)


def check(receiver: Receiver) -> dict:
    """Check an idle receiver while the caller holds the receiver claim."""
    if receiver.owner:
        return _report(False, "The receiver is in use.")
    if receiver.kind == "rtlsdr":
        if receiver.index is None or receiver.index < 0:
            return _report(False, "Missing receiver index.")
        if _TV_DRIVERS.intersection(receiver.label.split()):
            return _report(False, "A TV driver may be using this receiver.")
        if _other_rtl_user():
            return _report(False, "Another receiver program appears to be running.")
        name = "rtl_test"
        args = ["-d", str(receiver.index)]
    elif receiver.kind == "hackrf":
        name = "hackrf_info"
        args = []
    else:
        return _report(False, "No check for this receiver type.")
    program = programs.find(name)
    if not program:
        return _report(False, f"{name} is unavailable.")
    result = tool_process.capture(
        tool_process.Command([program.path, *args], tool_process.Touch.COMPUTER), whole=5)
    if not result.seen_gone:
        return _report(False, "The check may still be running.")
    if result.code is tool_process.NOT_STARTED:
        return _report(False, "Could not start the receiver check.")
    if result.code is tool_process.CANCELLED:
        return _report(False, "Receiver check cancelled.")
    if receiver.kind == "rtlsdr":
        return _rtl_health(receiver, result)
    devices = _hackrfs(result.stdout + "\n" + result.stderr)
    if result.code == 0 and any(device.id == receiver.id for device in devices):
        return _report(True, "HackRF responded. Sampling was not tested.")
    return _report(False, "HackRF did not report this receiver.")
