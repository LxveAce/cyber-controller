"""Read the current listening session without changing the sender's queue or airtime."""

import time
from collections import Counter
from dataclasses import dataclass
from threading import Lock
from uuid import uuid4
from weakref import ref

from flask import abort, current_app, request, session

from src.core.field.files import LiveRing

_WINDOW = 30
_PENDING = {"queued", "sending"}


@dataclass
class _Receipt:
    completed: float | None = None
    ambiguous: bool = False
    distinct: int = 0
    late: int = 0
    duplicates: int = 0
    last_seq: int = 0


class History:
    """Retain only timing, counters and recent identities between reads."""

    def __init__(self, listener, sender, hub):
        self.listener = listener
        self.sender = sender
        self.feed = None
        self.session = None
        self.received = LiveRing(200)
        self.receipts = {}
        self.unsubscribe = hub.subscribe("mesh_packet", self._heard)

    def _heard(self, packet):
        wire = packet.decoded.get("id")
        if not wire or packet.kind != "Message":
            return
        now = time.monotonic()
        sender, listener = self.sender, self.listener
        with sender._lock, listener._lock:
            feed = listener._feed
            if not listener.running() or packet.seq != feed.received:
                return
            # The hub also carries replays. Only count the listener's own newest event.
            latest = feed.packets.since(packet.seq - 1).rows
            if (not latest or latest[0]["time_utc"] != packet.time_utc
                    or latest[0]["decoded"] != packet.decoded
                    or latest[0]["network"] != packet.network):
                return
            if "relay" not in packet.decoded:
                self._remember(feed, packet.network + "-" + wire)
                return
            if not packet.decoded["relay"] or not self.feed or self.feed() is not feed:
                return
            link = sender._wire.get((packet.network, wire))
            if not link or link["id"] in self.excluded:
                return
            receipt = self.receipts.get(link["id"])
            if not receipt or receipt.completed is None:
                self._sync(sender.messages())
                receipt = self.receipts.get(link["id"])
            if not receipt or packet.seq <= receipt.last_seq:
                return
            message = sender._messages.get(link["id"])
            if not message or message["state"] != "heard":
                return
            receipt.last_seq = packet.seq
            # The sender has already counted distinct peers for this wire ID.
            if message["repeats"] == receipt.distinct:
                receipt.duplicates += 1
            else:
                receipt.distinct = message["repeats"]
                if receipt.completed is not None and now - receipt.completed >= _WINDOW:
                    receipt.late += 1

    def _remember(self, feed, key):
        if not any(old == key for _, old in self.received.items()):
            self.received.add((ref(feed), key))

    def _sync(self, messages):
        active = [m for m in messages if m.id not in self.excluded]
        self.receipts = {m.id: self.receipts.get(m.id, _Receipt()) for m in active}
        # Only the last charged completion has a clock reading. Never backdate earlier rows.
        last = next((m for m in reversed(active) if m.state not in _PENDING), None)
        if last and last.state in ("sent", "heard"):
            self.receipts[last.id].completed = self.sender._last_group
        for key, count in Counter(self.listener._sent.items()).items():
            if count > 1:
                link = self.sender._wire.get(key)
                if link and link["id"] in self.receipts:
                    self.receipts[link["id"]].ambiguous = True
        return active

    def _outgoing(self, message, now):
        receipt = self.receipts[message.id]
        status = "unknown"
        elapsed = None
        if message.state in _PENDING:
            status = "pending"
            elapsed = max(0, int(now - self.sender._pending[4][0]))
        elif message.state in ("sent", "heard"):
            if receipt.completed is not None:
                elapsed = max(0, int(now - receipt.completed))
            if not receipt.ambiguous and receipt.distinct == message.repeats:
                if message.repeats:
                    status = "heard"
                elif elapsed is not None:
                    status = "no_repeat" if elapsed >= _WINDOW else "waiting"
        known = status != "unknown"
        state = "sent" if not known and message.state == "heard" else message.state
        return dict(text=message.text, time_utc=message.time_utc, network=message.network,
                    state=state, detail=message.detail if state == "failed" else "",
                    elapsed_s=elapsed, repeat_status=status, delivery="unconfirmed",
                    repeats=message.repeats if known else None,
                    late_repeats=receipt.late if known and elapsed is not None else None,
                    duplicates=receipt.duplicates if known else None)

    def read(self):
        sender, listener = self.sender, self.listener
        # Permission checks also take the sender lock before the listener lock.
        with sender._lock, listener._lock:
            if not listener.running():
                self.feed = self.session = None
                self.receipts = {}
                return dict(kind="chat-history", phase="stopped", chat_session=None,
                            rows=[], outgoing=[], dropped=0)

            feed = listener._feed
            messages = sender.messages()
            if not self.feed or self.feed() is not feed:
                self.feed = ref(feed)
                self.session = uuid4().hex
                self.receipts = {}
                self.hidden = {key for previous, key in self.received.items()
                               if previous() is not feed}
                # The sender retains completed rows across sessions without tagging them.
                self.excluded = {m.id for m in messages if m.state not in _PENDING}
                self.retired = sender._messages.retired

            active = self._sync(messages)
            now = time.monotonic()
            outgoing = [self._outgoing(m, now) for m in reversed(active)]
            page = listener.chat()
            rows = []
            for row in page.rows:
                if row["id"] not in self.hidden:
                    self._remember(feed, row["id"])
                    rows.append({k: row[k] for k in ("sender", "network", "text", "time_utc")})
            retired = sender._messages.retired - self.retired
            old_retired = len(self.excluded) - (len(messages) - len(active))
            return dict(kind="chat-history", phase="listening", chat_session=self.session,
                        rows=rows, outgoing=outgoing, read_at=time.time(),
                        dropped=page.dropped + retired - old_retired)


def bind(services):
    history = None
    lock = Lock()

    def read(call):
        nonlocal history
        event = request.get_json()
        key = request.headers.get("X-Workspace-Document", session.get("workspace_last"))
        if key != call.document_id or event["revision"] != call.document.revision:
            abort(409, description="The document changed. Reopen Messages.")
        snapshot = current_app.view_functions["workspace.commands"]().get_json()
        if event["registryRevision"] != snapshot["revision"]:
            abort(409, description="The command list changed. Reopen Messages.")
        field = services.field
        listener = field.service("lora")
        sender = field.service("lora_sender")
        if listener is None or sender is None:
            abort(503, description="Chat unavailable. Check the LoRa listener.")
        with lock:
            if history is None or history.listener is not listener or history.sender is not sender:
                if history:
                    history.unsubscribe()
                history = History(listener, sender, field.hub)
            return history.read()

    return {"messages.history": read}
