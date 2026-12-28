"""Check local decoder prerequisites without starting a listener or taking a lease."""

import json
import re
from dataclasses import dataclass
from hashlib import sha256
from threading import Lock
from time import time
from uuid import uuid4

from flask import abort, session

from src.core.sdr import programs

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
    tools = programs.status()
    devices = _state("sdr_receivers", "/api/sdr/receivers")["rows"]
    return dict(observedAt=time(), tools=[row["name"] for row in tools if row["available"]],
                versions={row["name"]: row["version"] for row in tools if row["available"]},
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


def _snapshot(field, sample, data):
    ref = data["receiver"]
    present = any(row["ref"] == ref for row in sample["receivers"])
    result = dict(sample, kind="receiverReadiness", receiver=ref, source=data["source"],
                  present=present, lease=_lease(field, ref) if present else None,
                  air=_aircraft(field.service("aircraft")))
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
    return dict(result, review=review, stamp=stamp, stale=stale, maxAge=MAX_AGE)


@dataclass
class _Selection:
    request: dict
    page: str
    revision: int
    stamp: str
    destination: str | None = None


def _classify_selection(call):
    data = call.request
    if (data["source"] in DECODERS and re.fullmatch(r"RTL-SDR [0-9a-f]{16}", data["receiver"])
            and re.fullmatch("[0-9a-f]{32}", data["ref"])
            and re.fullmatch("[A-Za-z0-9_-]{1,128}", data["opener"])
            and re.fullmatch("[A-Za-z0-9_.-]{0,128}", data["job"])):
        return {"READ"}, set()
    return set(), set()


def bind(services):
    inventory = None
    selections = {}
    lock = Lock()

    def read(call):
        nonlocal inventory
        data = call.request
        mode = data["mode"]
        with lock:
            selections.pop(call.document_id, None)
            if mode == "refresh":
                inventory = _inventory()
                selections.clear()
            if not inventory:
                abort(409, description="Check aircraft readiness first.")
            result = _snapshot(services.field, inventory, data)
            result["mode"] = mode
            if mode != "review":
                return result
            if result["stale"] or result["stamp"] != data["stamp"] or not result["review"]:
                abort(409, description="Receiver state changed or expired. Check again.")
            lease = result["lease"]
            page = "aircraft" if result["review"] == "aircraft" else lease["page"]
            if page in ("aircraft", "decoders"):
                selection = dict(opener=call.document_id, ref=uuid4().hex, receiver=data["receiver"],
                                 source=data["source"], job=lease["owner"] or "")
                selections[call.document_id] = _Selection(
                    selection, page, call.document.revision, result["stamp"])
                result["selection"] = selection
            return result

    def preselect(call):
        data = call.request
        opener = data["opener"]
        slot = session.get("workspace", {}).get(opener)
        if not slot or tuple(slot[:2]) != (call.user, "receivers"):
            abort(403, description="Open the review from Receivers in this session.")
        with lock:
            saved = selections.get(opener)
            if not saved or saved.request != data or saved.page != call.scope:
                abort(409, description="The reference does not match this receiver, job or page.")
            current = services.document(call.user, "receivers", slot[2])
            if (not current or current.revision != saved.revision
                    or saved.destination not in (None, call.document_id)):
                abort(409, description="The original selection is no longer current.")
            if not 0 <= time() - inventory["observedAt"] < MAX_AGE:
                abort(409, description="The receiver inventory expired. Check readiness again.")
            result = _snapshot(services.field, inventory, data)
            lease = result["lease"]
            if (result["stale"] or result["stamp"] != saved.stamp or not lease
                    or lease["closed"] or lease["stopping"]):
                abort(409, description="Receiver availability or ownership changed. Check again.")
            if call.scope == "decoders":
                if (lease["page"] != "decoders" or lease["owner"] != data["job"]
                        or lease["state"] not in ("starting", "running")):
                    abort(409, description="That decoder job no longer owns this receiver.")
            elif (not result["air"] or result["air"]["state"] == "unconfirmed"
                  or lease["owner"] not in (None, "aircraft")
                  or not set(DECODERS[data["source"]]).intersection(result["tools"])):
                abort(409, description="The aircraft source is unavailable. Check readiness again.")
            saved.destination = call.document_id
            return dict(kind="receiverSelection", receiver=result["receiver"], source=result["source"],
                        observedAt=result["observedAt"], maxAge=MAX_AGE, reason=result["reason"],
                        lease=lease, air=result["air"] if call.scope == "aircraft" else None)

    read.classify = _classify
    preselect.classify = _classify_selection
    return {"receivers.readiness": read, "aircraft.receiverReview": preselect,
            "decoders.receiverReview": preselect}
