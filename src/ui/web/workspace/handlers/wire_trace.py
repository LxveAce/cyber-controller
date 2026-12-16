"""Read saved console records alongside the authorized Inventory snapshot."""

import json
from dataclasses import asdict

from flask import abort

from src.core.redaction import Known
from src.core.toolkit import serial_trace
from src.ui.web.workspace.kit.registry import _unique_keys

_RECEIPTS = {"", "all", "definitely_not_written", "delivery_uncertain", "host_write_complete"}


def _records(capture):
    rows = json.loads(capture, object_pairs_hook=_unique_keys)
    if not isinstance(rows, list):
        raise ValueError
    lines = 0
    for row in rows:
        if not isinstance(row, dict) or any(
            type(value) is int and abs(value) > 2**53 - 1 for value in row.values()
        ):
            raise ValueError
        if "disposition" in row:
            yield serial_trace.Receipt(**row)
        else:
            row["data"] = bytes.fromhex(row["data"])
            lines += row["data"].count(b"\n")
            if lines > 1024:
                raise ValueError
            yield serial_trace.Block(**row)


def _connections(services, call):
    table = call.document.table
    if table is None:
        # Pane documents carry only the authorized device identities.
        inventory = services.document(call.user, "inventory", {})
        if inventory is None or inventory.table is None:
            abort(403)
        table = inventory.table
    allowed = set(call.document.objects)
    rows = [{"port": row["port"], "connected": row["connected"]}
            for row in table.rows if row["id"] in allowed]
    if len(rows) != len(allowed):
        abort(409)
    return rows


def _classify(call):
    # The capture is data for the decoder. Both filters apply only to redacted spans.
    request = call.request
    if (request["receipt"] not in _RECEIPTS or len(request["term"]) > 256
            or len(request["capture"].encode("utf-8")) > 48 * 1024):
        abort(400)
    return {"READ"}, set()


def bind(services):
    def read(call):
        connections = _connections(services, call)
        request = call.request
        term, receipt = request["term"], request["receipt"]
        try:
            records = list(_records(request["capture"]))
            known = Known(ports=tuple(row["port"] for row in connections))
            spans = serial_trace.decode(records, known=known)
            hits = set(serial_trace.search(spans, term)) if term else None
        except (KeyError, TypeError, ValueError, RecursionError):
            return {"error": "Check the trace format, record order and size.",
                    "selection": request["selection"]}
        matches = [
            index for index, span in enumerate(spans)
            if (hits is None or span in hits)
            and (not receipt or span.kind == "receipt" and receipt in ("all", span.disposition))
        ]
        return {"connections": connections, "spans": [asdict(span) for span in spans],
                "matches": matches, "selection": request["selection"]}

    read.classify = _classify
    return {"inventory.trace": read}
