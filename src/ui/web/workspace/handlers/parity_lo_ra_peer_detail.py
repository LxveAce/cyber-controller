"""Read one reported node without attaching to the drive's chat decoder."""

import re
from hashlib import sha256
from heapq import nlargest
from uuid import uuid4
from weakref import WeakKeyDictionary

from flask import abort

from .parity_lo_ra_listener import _current, _unavailable


def _classify(call):
    key, pin = call.request["peer"], call.request["listener"]
    if not key and not pin:
        return {"READ"}, set()
    if (re.fullmatch("meshtastic:[0-9a-f]{8}|meshcore:[0-9a-f]{16}", key)
            and re.fullmatch("[0-9a-f]{64}", pin)):
        return {"READ"}, set()
    return set(), set()


def _detail(key, peer, operator):
    point = peer.best
    result = dict(key=key, name=peer.name, short=peer.short_name, role=peer.role,
                  first=peer.first_seen, last=peer.last_seen, heard=peer.heard,
                  origin=peer.origin, hops=point.hops if point else None,
                  bestAt=point.time_utc if point else None)
    if operator:
        pos = peer.reported
        result["position"] = [pos["lat"], pos["lon"]] if pos else None
        result["reported"] = pos["time"] if pos else None
        result["receiver"] = ([point.lat, point.lon] if point and point.lat is not None
                              and point.lon is not None else None)
    return result


def bind(services):
    generations = WeakKeyDictionary()

    def read(call):
        _current(call)
        service = services.field.service("lora")
        if service is None:
            abort(503, "LoRa is unavailable.")
        owners = services.field.service("receiver_owner")
        key = call.request["peer"]
        with service._lock:
            state = service.status()
            claim = service._reservation.held
            owner = owners.owner_of(claim.receiver_id) if owners and claim else None
            reason = _unavailable(state, claim, owner)
            if reason:
                abort(409, reason)

            # Restarting on the same radio can produce the same node IDs in a new feed.
            feed = service._feed
            generation = generations.setdefault(feed, uuid4().hex)
            identity = f'{generation}:{call.document_id}:{state["health"]["losses"]}'
            pin = sha256(identity.encode()).hexdigest()
            if key and call.request["listener"] != pin:
                abort(409, "Selection expired. Refresh nodes for the current listener.")
            peers = nlargest(500, (p for _, p in feed.peers.values()), key=lambda p: p.last_seen)
            total, dropped = len(feed.peers), feed.dropped

        rows = {f"{p.network}:{p.node_id}": p for p in peers}
        if key and key not in rows:
            abort(409, "Selection expired. The node is no longer in the latest reports.")
        detail = _detail(key, rows[key], call.access.role == "operator") if key else None
        choices = [dict(key=k, name=p.name or p.short_name) for k, p in rows.items()]
        return dict(kind="lora-peer", listener=pin, radio=state["radio_id"], choices=choices,
                    total=total, dropped=dropped, detail=detail)

    read.classify = _classify
    return {"lora.peer": read}
