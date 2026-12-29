"""Read retained upload outcomes without asking providers for account state."""

import hashlib
import re
from collections import Counter, defaultdict

from flask import abort, request

from src.core.uploads.ledger import (
    _LABEL_LIMIT,
    AUTH,
    DONE,
    DUPLICATE,
    NOTHING,
    PENDING,
    REJECTED,
    RETRY,
    UNCONFIRMED,
    WAITING,
)
from src.ui.web.uploads_api import SERVICES


def _classify(call):
    data = call.request
    if data["destination"] not in ("all", *SERVICES):
        abort(400, description="Choose a listed destination.")
    pair = data["nameHash"], data["sha256"]
    if any(pair) and not all(re.fullmatch("[0-9a-f]{64}", value) for value in pair):
        abort(400, description="Choose the file again to compare its name and contents.")
    return {"READ"}, set()


def _hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _original(ledger, prefixes, key, service, digest):
    # A version key may shorten a long name. Only the ledger can confirm its owner.
    version = re.fullmatch(r"(.*) \[[0-9a-f]{64}\]", key, re.DOTALL)
    if version and digest:
        for candidate in prefixes.get(version[1], ()):
            if candidate != key and ledger.match(candidate, service, digest)[0] == key:
                return candidate
    return key


def _snapshot(queue, data):
    # state() also describes accounts, which reads saved credentials.
    with queue._lock:
        ledger = queue._ledger
        entries = ledger.entries()
        incomplete = ledger.incomplete
        failures = queue._failures
        blocked = set(queue._blocked)
        jobs = set(queue._jobs)
        current = queue._current or {}
        busy = current.get("service")
        progress = {field: current[field] for field in ("done", "total")} if busy else None

    selected = data["destination"]
    destinations = SERVICES if selected == "all" else (selected,)
    prefixes = defaultdict(list)
    for key in entries:
        prefixes[key[:_LABEL_LIMIT - len(" []") - 64]].append(key)

    summary = {}
    receipts = []
    for service in destinations:
        counts = Counter()
        for key, by_service in entries.items():
            entry = by_service.get(service)
            if not entry:
                continue
            state = entry["state"]
            counts[state] += 1
            digest = entry.get("sha256")
            original = _original(ledger, prefixes, key, service, digest)
            name = re.split(r"[/\\]", original)[-1]
            comparison = None
            if data["nameHash"] and _hash(name) == data["nameHash"]:
                comparison = "unknown" if not digest else (
                    "match" if digest == data["sha256"] else "stale")
            receipts.append({
                "fileId": _hash(original), "destination": service,
                "sha256": digest, "comparison": comparison,
                "state": state, "time": entry["time"], "tries": entry["tries"],
                "sent": entry.get("sent"), "queued": (key, service) in jobs if state in WAITING else None,
            })
        summary[service] = {
            "waiting": sum(counts[state] for state in WAITING),
            "pending": counts[PENDING], "retry": counts[RETRY], "auth": counts[AUTH],
            "busy": service == busy, "progress": progress if service == busy else None,
            "held": service in blocked, "accepted": counts[DONE], "duplicate": counts[DUPLICATE],
            "sent": counts[DONE] + counts[DUPLICATE],
            "unconfirmed": counts[UNCONFIRMED],
            "refused": counts[REJECTED], "nothing": counts[NOTHING],
        }

    return {"destinations": summary, "ledger": {"receipts": receipts},
            "saveFailures": failures, "incomplete": incomplete,
            "withheld": ["names", "paths", "details", "references"],
            "unknownDestinations": sum(service not in SERVICES for row in entries.values()
                                       for service in row)}


def bind(services):
    def read(call):
        if request.get_json()["revision"] != call.document.revision:
            abort(409, description="The document changed. Reopen Sharing.")
        queue = services.field.service("uploads")
        if queue is None:
            abort(503, description="Upload history is unavailable. Reopen Sharing.")
        return _snapshot(queue, call.request)

    read.classify = _classify
    return {"sharing.receipts": read}
