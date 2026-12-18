"""Check local decoder prerequisites without starting a listener or taking a lease."""

import json
import re
from hashlib import sha256
from threading import Lock
from time import time

from flask import abort

from .wire_input_state import _state
from .wire_spectrum_live import _receiver


DECODERS = {"readsb": ("readsb",), "dump1090": ("dump1090", "dump1090-fa"),
            "rtl_adsb": ("rtl_adsb",)}
MAX_AGE = 60


def _classify(call):
    data = call.request
    if data["source"] not in DECODERS:
        return set(), set()
    if data["receiver"] and not re.fullmatch(r"RTL-SDR [0-9a-f]{16}", data["receiver"]):
        return set(), set()
    if data["mode"] == "review":
        if not data["receiver"] or not re.fullmatch("[0-9a-f]{64}", data["stamp"]):
            return set(), set()
    elif data["mode"] not in ("refresh", "cached") or data["stamp"]:
        return set(), set()
    return {"READ"}, set()


def _inventory():
    tools = _state("sdr_programs", "/api/sdr/programs")["rows"]
    devices = _state("sdr_receivers", "/api/sdr/receivers")["rows"]
    return dict(observedAt=time(), tools=[row["name"] for row in tools if row["available"]],
                receivers=[dict(ref=_receiver(row["id"]), index=row["index"])
                           for row in devices if row["kind"] == "rtlsdr"])


def _aircraft(service):
    if service is None:
        return None
    # The tracker counts decoder starts within this feed, including automatic restarts.
    with service._lock:
        state = service.status()
        starts = service._tracker._decoder
    return dict(state=state["state"], detail=state["detail"], source=state["source"],
                receiver=_receiver(state["receiver_id"]) if state["receiver_id"] else "",
                restarts=max(0, starts - 1), viewer=state["viewer"], drive=state["drive"],
                aircraft=state["aircraft"], frames=state["frames"])


def _lease(field, ref):
    state = _state("sdr_state", "/api/sdr/state")
    identity = next((key for key in state["owners"] if _receiver(key) == ref), None)
    owner = field.service("receiver_owner")
    if not identity or not owner:
        return None
    with owner._lock:
        readers = owner._claims.get(identity, ())
        claim = next(iter(readers), None)
        job = claim.job_id if claim else None
        lease = dict(owner=job, readers=len(readers), stopping=bool(claim and claim.cancel.is_set()),
                     closed=owner._closed, page=None)
    if not job:
        return lease
    if job == "aircraft":
        lease.update(page="aircraft", activity="Aircraft reception")
        return lease
    for op in state["operations"]:
        if op["receiver_id"] == identity and op["id"] == job:
            lease.update(activity=op["kind"], page="spectrum" if op["kind"] == "spectrum" else None)
            return lease
    sdr = field.service("sdr")
    for row in sdr.jobs() if sdr else ():
        if row.id == job and row.receiver_id == identity:
            lease.update(page="decoders", activity=row.decoder, state=row.state,
                         records=row.records, dropped=row.dropped)
            return lease
    audio = field.service("listen")
    if audio:
        with audio._lock:
            if job in audio._sessions:
                lease.update(page="listen", activity="Audio listener")
    return lease


def _reason(result):
    ref, source = result["receiver"], result["source"]
    air, lease = result["air"], result["lease"]
    if not result["receivers"]:
        return "No RTL-SDR found. Connect a receiver and check again."
    if not ref:
        return "Choose an RTL-SDR to check its availability."
    if not result["present"]:
        return "Selected receiver missing. Reconnect it and check again."
    if not lease:
        return "Receiver ownership unknown. Check again."
    if lease["stopping"]:
        return "Stop requested. Wait for the owner to release the receiver."
    if lease["closed"]:
        return "Receiver access is closed."
    if lease["owner"] and lease["owner"] != "aircraft":
        return "Receiver occupied. Review the job before changing sources."
    if not air:
        return "Aircraft service unavailable."
    if air["state"] == "unconfirmed":
        return air["detail"]
    if air["viewer"] or air["drive"] or lease["owner"] == "aircraft":
        if air["state"] not in ("system", "running"):
            return air["detail"]
        if air["receiver"] != ref or air["source"] != source:
            return "Restart required to change the active aircraft source or receiver."
        if lease["owner"] != "aircraft":
            return "Aircraft lease unknown. Check again."
        return ""
    if not set(DECODERS[source]).intersection(result["tools"]):
        return "Missing decoder. Install " + " or ".join(DECODERS[source]) + " and check again."
    return ""


def bind(services):
    inventory = None
    lock = Lock()

    def read(call):
        nonlocal inventory
        data = call.request
        mode = data["mode"]
        with lock:
            if mode == "refresh":
                inventory = _inventory()
            sample = inventory
        if not sample:
            abort(409, description="Check aircraft readiness first.")
        ref = data["receiver"]
        present = any(row["ref"] == ref for row in sample["receivers"])
        result = dict(sample, kind="receiverReadiness", receiver=ref, source=data["source"],
                      present=present, lease=_lease(services.field, ref) if present else None,
                      air=_aircraft(services.field.service("aircraft")))
        result["reason"] = _reason(result)
        # Counts can advance while reviewing the same job. Only bind its identity and state.
        lease = result["lease"] or {}
        air = result["air"] or {}
        review = None
        if lease.get("owner") and lease["owner"] != "aircraft":
            review = "job"
        elif lease and (not result["reason"] or air.get("viewer") or air.get("drive")
                        or lease["owner"] == "aircraft"):
            review = "aircraft"
        evidence = [sample["observedAt"], ref, data["source"], result["reason"],
                    lease.get("owner"), lease.get("state"), lease.get("stopping"), lease.get("page"),
                    air.get("receiver"), air.get("source"), air.get("state"), air.get("restarts"),
                    air.get("viewer"), air.get("drive")]
        stamp = sha256(json.dumps(evidence).encode()).hexdigest()
        stale = not 0 <= time() - sample["observedAt"] < MAX_AGE
        if mode == "review" and (stale or stamp != data["stamp"] or not review):
            abort(409, description="Receiver state changed or expired. Check again.")
        return dict(result, mode=mode, review=review, stamp=stamp, stale=stale, maxAge=MAX_AGE)

    read.classify = _classify
    return {"receivers.readiness": read}
