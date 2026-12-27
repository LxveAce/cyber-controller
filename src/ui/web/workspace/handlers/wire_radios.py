"""Read the listener and peer feed without opening or reserving a receiver."""

import re
import time

from flask import abort

from src.core.lora import radios
from src.core.lora.session import _Selection


def _classify(call):
    radio = call.request["radio_id"]
    if radio and not re.fullmatch(r"lora:[0-9]+-[0-9]+", radio):
        return set(), set()
    return {"READ"}, set()


def _listener_conflict(service, state, devices, owners):
    if not state["running"]:
        return None
    if devices is None or owners is None:
        return "Receiver ownership unknown."
    matches = [device for device in devices if _radio_id(device) == state["radio_id"]]
    if not matches:
        return "The listening radio is absent from the USB list."
    if len(matches) != 1 or service._selected is None:
        return "Radio identity uncertain."
    device = matches[0]
    if _Selection.identify(device, devices) != service._selected:
        return "Radio identity changed."
    claim = service._reservation.held
    if (not claim or claim.receiver_id != "lora-usb:" + device["port"]
            or owners[device["port"]] != claim.job_id):
        return "Listener no longer owns this radio."
    if claim.cancel.is_set():
        return "Listener cancelled. Radio still reserved."
    if state["health"]["phase"] != "listening":
        return "Reception is not active."
    return None


def _radio_id(device):
    return f'lora:{device["bus"]}-{device["address"]}'


def bind(services):
    def peers(call):
        pinned = call.request["radio_id"]
        service = services.field.service("lora")
        if service is None:
            abort(503, description="LoRa is unavailable.")
        owner = services.field.service("receiver_owner")
        try:
            devices = radios.list_radios()
        except OSError:
            devices = None

        # A new listener replaces the feed. Read counts and rows from the same session.
        with service._lock:
            state = service.status()
            if pinned and (not state["running"] or state["radio_id"] != pinned):
                abort(409, description="The selected listener changed or stopped.")
            owners = None
            if owner is not None and devices is not None:
                owners = {d["port"]: owner.owner_of("lora-usb:" + d["port"]) for d in devices}
            conflict = _listener_conflict(service, state, devices, owners)
            if pinned and conflict:
                abort(409, description=conflict)
            page = service.nodes(0, 500, attach=False).to_json()
        rows = None if devices is None else [
            dict(id=_radio_id(d), label=d["product"] or d["kind"],
                 owner=owners[d["port"]] if owners is not None else None)
            for d in devices
        ]
        return dict(listener=state, peers=page, radios=rows, owners_known=owners is not None,
                    conflict=conflict, observed_at=time.time())

    peers.classify = _classify
    return {"lora.peers": peers}
