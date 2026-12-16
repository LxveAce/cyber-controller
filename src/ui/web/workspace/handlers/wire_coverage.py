"""Compare offline intervals against a single scanner registry snapshot."""

import re
from dataclasses import asdict

from flask import abort, request

from src.core.toolkit import node_coverage as coverage

from ..kit.registry import MAX_INTEGER


def _interval(kind, line):
    sensor, *fields = line.split()
    if not re.fullmatch(r"[0-9a-fA-F]{12}", sensor):
        raise ValueError
    sensor = sensor.lower()
    if kind == "downtime":
        start, end = fields
        return coverage.ReceiverDowntime(sensor, float(start), float(end))
    if kind == "assignments":
        role, channel, start, end = fields
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,32}", role):
            raise ValueError
        row = coverage.ChannelAssignment(sensor, role, int(channel), float(start), float(end))
    else:
        channel, start, end, *flags = fields
        if flags and flags != ["reset"]:
            raise ValueError
        row = coverage.ObservationWindow(sensor, int(channel), float(start), float(end), not flags)
    if row.channel > MAX_INTEGER:
        raise ValueError
    return row


def _intervals(kind, text):
    rows = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            rows.append(_interval(kind, line))
        except ValueError:
            abort(400, description=f"Check {kind} on line {number}. "
                  "Use the listed columns and increasing times in seconds.")
    return tuple(rows)


def _receivers(registry):
    stats = {}
    for node in registry.snapshot(stats=stats):
        counters = stats.get(node.id, {})
        health = node.health
        reported = health and health.last_sweep_ms is not None
        yield {
            "id": node.id, "role": node.role, "link_state": node.link_state,
            "last_heard_at": node.last_heard_at,
            "board_dropped": health.board_dropped if reported else None,
            "seq_lost": counters.get("seq_lost"), "hub_dropped": counters.get("hub_dropped"),
            "bad_lines": counters.get("bad_lines"), "host_filtered": counters.get("host_filtered"),
        }


def bind(services):
    def classify(call):
        for kind, text in call.request.items():
            if sum(bool(line.strip()) for line in text.splitlines()) > 128:
                abort(400, description=f"Use at most 128 rows for {kind}.")
            if not re.fullmatch(r"[a-zA-Z0-9_.+\s-]*", text):
                abort(400, description=f"Use spaces between the values in {kind}.")
        return {"READ"}, set()

    def read(call):
        if request.get_json()["revision"] != call.document.revision:
            abort(409, description="The scanner document changed. Reopen it before comparing.")
        plans = _intervals("assignments", call.request["assignments"])
        reports = _intervals("observations", call.request["observations"])
        outages = _intervals("downtime", call.request["downtime"])
        registry = services.field.service("node_registry")
        if registry is None:
            abort(503, description="The scanner registry is unavailable.")
        receivers = list(_receivers(registry))
        known = {node["id"] for node in receivers}
        missing = {row.sensor for row in (*plans, *reports, *outages)} - known
        observed = tuple(row for row in reports if row.sensor in known)
        slices = coverage.compare_node_coverage(plans, observed, outages)
        return {
            "receivers": receivers, "missing": sorted(missing),
            "withheld": len(reports) - len(observed),
            "slices": [asdict(row) for row in slices],
        }

    read.classify = classify
    return {"scanners.coverage": read}
