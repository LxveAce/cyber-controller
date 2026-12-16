"""Read saved observations and the selected node's in-memory reports."""

import re
import time
from dataclasses import asdict
from io import BytesIO
from urllib.parse import urlencode

from flask import abort, current_app, request, session

from src.core.field.mesh import MeshPacket, MeshPeer
from src.core.toolkit.mesh_history import MeshHistory, MeshSession
from src.core.toolkit.tunnel_file import TunnelSummary
from src.ui.web import mesh_status_api

from ..kit.providers import _digest

_LIMIT = 10_000


def _reference(call, *identity):
    # READ uses current access. Tie each picker value to the document and
    # command snapshot in which the user saw it, including the device generation.
    return _digest([call.access.audience, request.get_json()["registryRevision"], *identity])


def _classify(call):
    if request.get_json()["revision"] != call.document.revision:
        abort(409, description="Inventory changed. Reopen Mesh and choose again.")
    if not re.fullmatch("[a-f0-9]{64}", next(iter(call.request.values()))):
        abort(403, description="Choose a listed node or recording.")
    return {"READ"}, set()


def _devices(services, call):
    inventory = services.document(call.user, "inventory", {})
    if not inventory or not inventory.table:
        abort(403)
    return {_reference(call, row["id"]): row["port"] for row in inventory.table.rows
            if row["id"] in call.document.objects and row["firmware"] == "meshtastic"}


def _recordings(services, call):
    if not call.access.capabilities.get("local"):
        return {}
    library = services.document(call.user, "library", {})
    if not library or not library.table:
        abort(403)
    return {_reference(call, library.revision, row["id"]): row for row in library.table.rows
            if row["state"] in {"stopped", "incomplete"}}


def _inbox(port):
    # The authenticated message view owns the app's in-memory list. Give it
    # only the resolved port, never the outer command body or query.
    identity = dict(session)
    env = dict(request.environ, PATH_INFO="/api/mesh/messages", REQUEST_METHOD="GET",
               QUERY_STRING=urlencode({"port": port}), CONTENT_LENGTH="0", CONTENT_TYPE="")
    env["wsgi.input"] = BytesIO()
    with current_app.app_context(), current_app.request_context(env):
        session.update(identity)
        response = current_app.make_response(current_app.view_functions["api_mesh_messages"]())
    if response.status_code != 200:
        abort(response.status_code)
    return response.get_json()


def _records(store, key, stream, record):
    page = store.read(key, stream, 0, _LIMIT + 1)
    rows = []
    invalid = page.dropped
    for data in page.rows[:_LIMIT]:
        try:
            rows.append(record.from_json(data))
        except (ValueError, OverflowError, RecursionError):
            invalid += 1
    return rows, {"unreadable": invalid, "truncated": len(page.rows) > _LIMIT}


def _history(store, saved):
    packets, packet_loss = _records(store, saved.id, "mesh_packets", MeshPacket)
    nodes, node_loss = _records(store, saved.id, "mesh_nodes", MeshPeer)
    if store.load(saved.id) != saved:
        abort(409, description="Recording changed. Choose it again.")

    # Drive counts span all inputs. They cannot supply a mesh drop count,
    # a tunnel footer or the identity of a receiver for an individual packet.
    health = TunnelSummary("unknown", saved.app_version or "unknown", len(packets),
                           None, None, saved.state)
    history = MeshHistory((MeshSession(saved.id, "unknown", health, tuple(packets)),))
    at = saved.stopped_at
    if at is None:
        at = max((p.time_utc for p in packets), default=saved.started_at)
    graph = asdict(history.at(at))
    for edge in graph["edges"]:
        if edge["event_key"] and not re.fullmatch("[a-fA-F0-9]{16}", edge["event_key"]):
            edge["event_key"] = "[withheld]"
    return dict(graph=graph, started=saved.started_at, stopped=saved.stopped_at,
                recordingDrops=saved.counts.get("dropped"), packetLoss=packet_loss,
                nodeLoss=node_loss, afterEnd=sum(p.time_utc > at for p in packets),
                nodes=[dict(network=n.network, sender=n.node_id, lastSeen=n.last_seen)
                       for n in nodes])


def bind(services):
    def choose(call):
        ports = [dict(ref=ref, port=port) for ref, port in _devices(services, call).items()]
        available = (call.access.capabilities.get("local")
                     and services.field.service("drive_store") is not None)
        recordings = _recordings(services, call) if available else {}
        return dict(kind="mesh-choices", ports=ports, libraryAvailable=available,
                    recordings=[dict(ref=ref, id=row["id"], state=row["state"])
                                for ref, row in recordings.items()])

    def history(call):
        ref = call.request["recording"]
        row = _recordings(services, call).get(ref)
        if not row:
            abort(409, description="Recording unavailable. Refresh the list and choose again.")
        store = services.field.service("drive_store")
        try:
            saved = store.load(row["id"])
            if saved.state != row["state"]:
                abort(409)
            return dict(kind="mesh-history", ref=ref, **_history(store, saved))
        except FileNotFoundError:
            abort(409, description="Recording unavailable. Refresh the list and choose again.")

    def node(call):
        ref = call.request["port"]
        port = _devices(services, call).get(ref)
        if port is None:
            abort(403, description="Choose a current Meshtastic node.")
        manager = services.field.device_manager
        # Removal takes this same lock. Keep the inbox view's known-port
        # check on the registered path, which never falls back to a scan.
        with manager.firmware_choice(port):
            choice = manager.stop_selection(port)
            if not choice or _reference(call, _digest([port, choice.generation])) != ref:
                abort(409)
            if call.command["id"] == "mesh.read":
                return dict(kind="mesh-inbox", ref=ref, inbox=_inbox(port))
        hub = current_app.config.get("cc_hub")
        now = time.time()
        status = mesh_status_api.status_for(hub, port, now=now)
        nodes = mesh_status_api.nodes_for(hub, port, now=now) if status["available"] else None
        if (not manager.selection_is_current(port, choice.generation)
                or nodes and nodes["available"] and nodes["my_node_num"] != status["identity"]["num"]):
            abort(409, description="The node changed. Reopen Mesh and choose again.")
        return dict(kind="mesh-status", ref=ref, status=status, nodes=nodes)

    node.classify = history.classify = _classify
    return {"mesh.choose": choose, "mesh.refresh": node, "mesh.read": node, "mesh.history": history}
