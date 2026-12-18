"""Read one generation of the shared mesh listener without claiming its radio."""

import json
import re
import time
from hashlib import sha256
from heapq import nlargest
from uuid import uuid4
from weakref import WeakKeyDictionary

from flask import abort, current_app, request, session

from src.core.lora.session import _page


def _classify(call):
    view, listener = call.request["view"], call.request["listener"]
    if view in ("status", "packets", "chat", "nodes") and (
        (view == "status" and not listener) or re.fullmatch("[0-9a-f]{64}", listener)
    ):
        return {"READ"}, set()
    return set(), set()


def _current(call):
    event = request.get_json()
    document = request.headers.get("X-Workspace-Document", session.get("workspace_last"))
    if document != call.document_id or event["revision"] != call.document.revision:
        abort(409, "Document changed. Reopen LoRa.")
    registry = current_app.view_functions["workspace.commands"]().get_json()
    if event["registryRevision"] != registry["revision"]:
        abort(409, "Commands changed. Reopen LoRa.")


def _packet(row, details):
    data = row["decoded"]
    node, kind = row["node_id"], row["kind"]
    report = dict(seq=row["seq"], time=row["time_utc"], network=row["network"],
                  node=node, kind=kind, hops=row["hops"], rssi=row["rssi"])
    if row["network"] == "meshtastic":
        report["mqtt"] = data.get("via_mqtt", False)
        if node and kind != "Message":
            report["kind"] = ("Node info" if "role" in data else
                              "Position" if "position" in data else "Sender only")
    elif row["network"] == "meshcore" and kind == "Advert":
        report["verified"] = bool(node and data.get("public_key"))
    for field in ("name", "short_name", "role"):
        if field in data:
            report[field] = data[field]
    if details and "position" in data:
        report["position"] = data["position"]
    return report


def _node(peer, details):
    result = dict(network=peer.network, node=peer.node_id, name=peer.name, short_name=peer.short_name,
                  role=peer.role, heard=peer.heard, origin=peer.origin, time=peer.last_seen)
    if peer.network == "meshcore":
        result["verified"] = peer.origin == "air" and bool(peer.public_key)
    if details and peer.reported:
        result["position"] = [peer.reported["lat"], peer.reported["lon"]]
        result["reportedAt"] = peer.reported["time"]
    return result


def _records(service, view, details):
    # The public packet and node getters both renew chat decoding on a drive.
    feed = service._feed
    if view == "packets":
        page = _page(feed.packets, 0, 200)
        return dict(records=[_packet(row, details) for row in page.rows],
                    total=feed.received, dropped=page.dropped)
    if view == "nodes":
        peers = nlargest(500, (peer for _, peer in feed.peers.values()), key=lambda p: p.last_seen)
        return dict(records=[_node(peer, details) for peer in peers],
                    total=len(feed.peers), dropped=feed.dropped)
    if view == "chat":
        if not details:
            abort(403, "Operator access is required for message text.")
        page = service.chat()
        return dict(records=[dict(network=m["network"], sender=m["sender"], node=m["sender_node"],
                                  text=m["text"], time=m["time_utc"], to=m["to"], hops=m["hops"])
                             for m in page.rows], total=feed.incoming, dropped=page.dropped)
    return {}


def _unavailable(state, claim, owner):
    phase = state["health"]["phase"]
    if phase in ("paused", "selection"):
        return "Reception lost. " + state["reason"]
    if phase != "listening":
        return state["reason"] or "No active listener."
    if not claim or owner != claim.job_id or claim.cancel.is_set():
        return "Receiver ownership changed or cancelled."
    if state["waiting_for_fix"]:
        return "Drive is waiting for a position fix."
    return ""


def bind(services):
    generations = WeakKeyDictionary()

    def read(call):
        _current(call)
        service = services.field.service("lora")
        if service is None:
            abort(503, "LoRa is unavailable.")
        owners = services.field.service("receiver_owner")
        view, expected = call.request["view"], call.request["listener"]
        details = call.access.role == "operator"
        with service._lock:
            state = service.status()
            claim = service._reservation.held
            owner = owners.owner_of(claim.receiver_id) if owners and claim else None
            reason = _unavailable(state, claim, owner)
            drive = state["session_id"]
            radio = state["radio_id"]
            health = state["health"]
            turns = state["turns"]
            # A restart can reuse the same radio, drive name and plan but replaces the feed.
            generation = generations.setdefault(service._feed, uuid4().hex)
            identity = [generation, call.document_id, drive, radio, turns, health["losses"]]
            listener = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
            if expected and (reason or expected != listener):
                abort(409, reason or "Listener or plan changed. Check the listener again.")
            records = _records(service, view, details)
            decoding = not reason and (drive is None or time.monotonic() < service._attached_until)
            return dict(kind="mesh-viewer", view=view, listener="" if reason else listener,
                        radio=radio, drive=drive, owner=owner, phase=health["phase"], reason=reason,
                        losses=health["losses"], resumes=health["resumes"], decoding=decoding,
                        profiles=[dict(region=t["region"], network=t["network"], label=t["label"],
                                       frequency=t["freq_hz"], current=t == state["current"])
                                  for t in turns if state["running"]],
                        **records)

    read.classify = _classify
    return {"lora.viewer": read}
