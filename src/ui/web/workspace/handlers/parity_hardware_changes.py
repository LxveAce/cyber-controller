"""Compare reported receivers and run a selected diagnostic under the existing lease."""

import re
from time import time

from flask import abort, current_app

from src.core import safety

from .wire_input_state import _state
from .wire_spectrum_live import _receiver

_FAILURES = {
    "The driver did not recognize the Blog V4.": "driver",
    "Could not open the receiver. Check the driver and other users.": "open",
    "USB transfer failed.": "transfer",
    "No samples reported.": "silent",
    "Unsupported tuner.": "tuner",
    "The receiver disappeared.": "missing",
    "HackRF did not report this receiver.": "missing",
    "Receiver check cancelled.": "cancelled",
    "The check may still be running.": "pending",
    "rtl_test is unavailable.": "unavailable",
    "hackrf_info is unavailable.": "unavailable",
}


def _check(report, kind):
    if not report:
        return None
    # Diagnostic text can include USB strings. Only publish known outcomes.
    if report["ok"]:
        state = "samples" if kind == "rtlsdr" else "responded"
    else:
        state = _FAILURES.get(report["detail"], "failed")
    return dict(at=report["at"], state=state, loss=report["sample_loss"])


def _classify(call):
    key = call.request["receiver"]
    if key and not re.fullmatch(r"(?:RTL-SDR|HackRF) [a-f0-9]{16}", key):
        return set(), set()
    return {"READ"}, set()


def _stable(row):
    return bool(row["serial"]) and not re.fullmatch(r"rtlsdr:index\d+", row["id"])


def _read(call):
    target = call.request["receiver"]
    # The check asks again when it claims the receiver, but looking for receivers runs tools.
    if target and call.stopped():
        abort(409, safety.STOPPED_FIRST.format("receiver check"))
    page = _state("sdr_receivers", "/api/sdr/receivers")
    rows = page["rows"]
    if len(rows) >= 500 or page["dropped"]:
        abort(409, "Inventory may be incomplete. Check receivers again.")
    inventory = {}
    for row in rows:
        if row["kind"] not in ("rtlsdr", "hackrf"):
            continue
        key = _receiver(row["id"])
        if key in inventory:
            abort(409, "Receiver identity is ambiguous. Refresh the inventory.")
        inventory[key] = row
    if target:
        row = inventory.get(target)
        if not row or not _stable(row):
            abort(409, "Receiver missing or identity changed. Refresh the inventory.")
        if row["owner"]:
            abort(409, "Receiver in use. Wait for the reader to finish.")
        response = current_app.make_response(
            current_app.view_functions["sdr_check"](receiver_id=row["id"], stopped=call.stopped))
        report = response.get_json()
        if response.status_code != 200:
            abort(response.status_code, report["message"] if report.get("error") == "stopped"
                  else "Check unavailable. Check the driver and other users.")
        row["last_check"] = report
    devices = []
    for key, row in inventory.items():
        stable = _stable(row)
        check = _check(row["last_check"], row["kind"]) if stable else None
        devices.append(dict(key=key, stable=stable, busy=bool(row["owner"]), check=check))
    return dict(kind="receiverChanges", observedAt=time(), devices=devices, rechecked=target)


def bind(services):
    _read.classify = _classify
    return {"receivers.hardwareChanges": _read}
