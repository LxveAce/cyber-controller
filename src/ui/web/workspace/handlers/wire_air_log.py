"""Summarize the retained LoRa feed in receive order."""

import re
import time
from collections import Counter

from flask import abort, current_app, request, session

from ..kit.registry import TYPES

_NUMBERS = {"seq", "time_utc", "freq_hz", "sf", "bw_hz", "rssi", "snr", "length", "hops"}
_LABELS = {"network", "kind", "node_id", "name"}


def _text(value):
    return value if isinstance(value, str) and value.strip() else None


def _metadata(row):
    if not isinstance(row, dict):
        return "[withheld]"
    fields = {}
    for key, value in row.items():
        label = key in _LABELS and isinstance(value, str)
        number = key in _NUMBERS and TYPES["number"](value)
        fields[key] = value if value is None or label or number else "[withheld]"
    return fields


def _history(page, now):
    sequences, events = set(), set()
    networks, kinds = Counter(), Counter()
    recent = []
    malformed = duplicates = missing = 0
    for index, row in enumerate(page.rows):
        if not isinstance(row, dict):
            malformed += 1
            continue
        seq = row.get("seq")
        network, kind = _text(row.get("network")), _text(row.get("kind"))
        if not TYPES["integer"](seq) or seq < 0 or not network or not kind:
            malformed += 1
            continue

        decoded = row.get("decoded")
        decoded = decoded if isinstance(decoded, dict) else {}
        node = _text(row.get("node_id"))
        event = _text(decoded.get("id"))
        identity = (network, node, event) if node and event else None
        repeated = seq in sequences or identity in events
        sequences.add(seq)
        if identity:
            events.add(identity)
        if repeated:
            duplicates += 1
            continue

        stamp = row.get("time_utc")
        age = int(now - stamp) if TYPES["number"](stamp) and 0 <= stamp <= now else None
        missing += age is None
        source = _text(row.get("name")) or node
        net_id = _text(decoded.get("net_id"))
        if not source and net_id and re.fullmatch("[a-fA-F0-9]{6}", net_id):
            source = net_id.upper()
        recent.append(dict(index=index, source=source, age=age))
        networks[network] += 1
        kinds[kind] += 1

    return dict(kind="lora-history", readAt=now,
                history=dict(rows=[_metadata(row) for row in page.rows],
                             next_cursor=page.next_cursor, dropped=page.dropped),
                summary=dict(recent=recent, networks=dict(networks), kinds=dict(kinds),
                             malformed=malformed, duplicates=duplicates, missingTime=missing))


def bind(services):
    def read(call):
        event = request.get_json()
        key = request.headers.get("X-Workspace-Document", session.get("workspace_last"))
        if key != call.document_id or event["revision"] != call.document.revision:
            abort(409, description="The document changed. Reopen LoRa packets.")
        snapshot = current_app.view_functions["workspace.commands"]().get_json()
        if event["registryRevision"] != snapshot["revision"]:
            abort(409, description="The command list changed. Reopen LoRa packets.")
        service = services.field.service("lora")
        if service is None:
            abort(503, description="LoRa history is unavailable.")
        return _history(service.packets(0, 500), time.time())

    return {"lora.history": read}
