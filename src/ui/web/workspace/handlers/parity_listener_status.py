"""Explain recorded Wi-Fi checks and claims without probing or allocating an adapter."""

from collections import defaultdict

from flask import abort

from src.core.hostradio.service import _radio

from .parity_host_inputs import _current
from .wire_input_state import _state

_OWNERS = {
    "drive": ("sweep", "Drive Wi-Fi sweep"),
    "sweep": ("sweep", "Wi-Fi sweep"),
    "deepscan": ("deep", "Deep scan"),
}


def _classify(call):
    if call.request["role"] not in ("deep", "sweep"):
        abort(400, "Choose Deep scan or Wi-Fi sweep.")
    return {"READ"}, set()


def _coverage(adapters, owners):
    # Multiple interfaces on the same radio cannot cover each other.
    radios = defaultdict(set)
    for adapter in adapters:
        if (adapter.get("type") != "managed" or adapter.get("reason")
                or adapter.get("connected") or owners.get(adapter["interface"]) == "deepscan"):
            continue
        for band in adapter.get("bands", ()):
            radios[band].add(_radio(adapter))
    return radios


def _explain(role, adapter, owner, check, scan, coverage):
    if owner:
        held, label = _OWNERS.get(owner, (None, "Another reader"))
        state = "Held" if held == role else "Conflict"
        reason = f"{label} holds this radio."
        if any(row["interface"] == adapter["interface"] and row["restoration_uncertain"]
               for row in scan.get("readers", ())):
            reason += " Adapter restoration is uncertain."
        return state, reason
    if adapter.get("reason"):
        return "Rejected", adapter["reason"]
    if role == "sweep":
        if adapter.get("phy") and not adapter.get("bands"):
            return "Rejected", "No enabled bands in the saved inventory."
        return "Available", "The saved inventory allows sweeps and shows no owner."
    if not scan.get("available"):
        return "Unavailable", scan["reason"]
    if not check:
        return "Unknown", "No Deep scan check matches this inventory."
    if not check["available"]:
        return "Rejected", check["reason"]
    if scan["active"] >= scan["cap"]:
        return "Conflict", "Deep scan has reached its reader limit."
    if any(coverage[band] <= {_radio(adapter)} for band in adapter.get("bands", ())):
        return "Conflict", "This adapter is needed to keep its bands covered."
    return "Available", "Passed the saved Deep scan check. No owner recorded."


def _report(role, state):
    wifi, scan = state["wifi"], state["deepscan"]
    backend = wifi.get("service")
    if not backend:
        helper = "Unknown"
    elif backend["mode"] == "helper":
        helper = "The local helper handles Wi-Fi sweeps."
    else:
        helper = backend["reason"] + " Desktop handles Wi-Fi sweeps directly."

    notice = ""
    if not wifi["available"]:
        notice = "Host Wi-Fi unavailable. Check the radio service."
    elif not wifi["adapters_checked"]:
        notice = "No saved inventory. Check Wi-Fi adapters in Receivers first."
    elif not state["adapters"]:
        notice = "No adapters in the saved inventory."

    checks = {row["interface"]: row for row in state["capabilities"]}
    coverage = _coverage(state["adapters"], wifi.get("owners", {}))
    inputs = []
    for adapter in state["adapters"]:
        name = adapter["interface"]
        status, reason = _explain(role, adapter, wifi["owners"].get(name), checks.get(name),
                                  scan, coverage)
        inputs.append(dict(interface=name, state=status, reason=reason))

    readers = [
        dict(interface=row["interface"], frames=row["frames"], dropped=row["dropped"],
             running=row.get("running"), reason=row["error"] or row["pause_reason"])
        for row in scan.get("readers", ()) if not row.get("check")
    ]
    return dict(kind="listenerStatus", role=role, inputs=inputs, notice=notice, helper=helper,
                active=scan.get("active"), limit=scan.get("cap"), readers=readers,
                scanReason=scan.get("reason"))


def bind(services):
    def read(call):
        _current(call)
        return _report(call.request["role"], _state("hostradio_state", "/api/hostradio/state"))

    read.classify = _classify
    return {"receivers.listenerStatus": read}
