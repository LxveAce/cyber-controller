"""Compare stored nodes with registered links without requesting a board reply."""

import time

from werkzeug.exceptions import ServiceUnavailable

from src.core.node_link import NodeLink
from src.ui.qt.link_strip import LINK_STALE_S

from .wire_reports import _report


def _attachment(manager, row):
    link = manager.get_connection(row["port"])
    if not isinstance(link, NodeLink):
        return None
    evidence = {"node_id": link.node_id}
    if link.node_id != row["node_id"]:
        return evidence
    gateway = manager.get_connection(link.gateway_port)
    if gateway is not None and link.uses_gateway(gateway):
        simulated = bool(getattr(gateway, "simulated", False))
        evidence.update(gateway_port=link.gateway_port, simulated=simulated,
                        verified=not simulated and row.get("verified") is True and link.verified)
    return evidence


def _last_report(manager, relay):
    port = relay["port"]
    with manager.firmware_choice(port):
        device = manager.get_device(port)
        if device is None or not manager.selection_is_current(port, relay["generation"]):
            return None
        link = device.link
        stamp = device.link_ts
        if not stamp:
            return None
        age = time.monotonic() - stamp
        return dict(age_s=round(age, 1), stale=age > LINK_STALE_S,
                    dropped_evt=link.get("dropped_evt"), dropped_conout=link.get("dropped_conout"))


def bind(services):
    status = _report("api_nodes_status", "/api/nodes-status")
    choices = _report("api_relay_choices", "/api/device/relayed-firmware")

    def compare(call):
        nodes = status(call)
        result = {"nodes": nodes, "attachments": {}, "relays": None}
        if not nodes["unlocked"]:
            return result
        manager = services.field.device_manager
        result["attachments"] = {
            row["port"]: _attachment(manager, row) for row in nodes["rows"] if row["attached"]
        }
        try:
            relays = choices(call)["relays"]
        except ServiceUnavailable:
            return result
        result["relays"] = [dict(relay, last_link=_last_report(manager, relay)) for relay in relays]
        return result

    return {"nodes.gateways": compare}
