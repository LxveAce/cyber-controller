"""Membership and person-initiated controls for a wired scanner hub."""

from __future__ import annotations

import re
import secrets
import time
from threading import RLock

from src.core import safety, stop_gate
from src.core.device_manager import Origin
from src.core.field.node import HubMember
from src.core.node_provision import VaultLockedError
from src.core.qmnode import wire
from src.core.qmnode.link import ANSWER_S, RELAYED_COMMANDS
from src.core.qmnode.partners import FORMATS, Partners
from src.core.stop_order import Admission
from src.protocols.quartermaster_node import NAME

_ID = re.compile(r"[0-9a-f]{12}\Z")
_NOTE = "boards in a hub talk to each other by radio"
_LOCKED = "unlock the access gate first"


class Hub:
    def __init__(self, links, registry, vault, audit):
        self._links = links
        self._registry_ref = registry
        self._vault = vault
        self._audit = audit
        self._lock = RLock()
        self._hub_id = ""
        self._port = ""
        self._candidates = {}
        self._reported = {}
        self._accepted = set()
        self._identified = set()
        self._cluster = None
        self._partners = Partners()
        self._unsubscribe = links.on_record(self._on_record) if links is not None else None

    def _registry(self):
        return self._registry_ref() if callable(self._registry_ref) else self._registry_ref

    def _on_record(self, port, source, record, received_at):
        with self._lock:
            if (not self._hub_id and isinstance(record, wire.Cluster) and source is not None
                    and source.id == self._registry().last_hub()):
                reach = self._links.reach(source.id)
                if reach and reach["port"] == port and reach["state"] == "ready" and not reach["via"]:
                    self._hub_id, self._port = source.id, port
            if port != self._port or not self._hub_id or source is None:
                return
            if isinstance(record, wire.Relayed):
                if record.origin != source.id:
                    return
                member = self._reported.get(record.origin)
                if record.origin in self._partners.foreign or isinstance(record.record, wire.Hello):
                    linked = member is not None and member.link == "up" and self._hub_reach() is not None
                    if self._partners.relay(record.origin, record.record, self._hub_id, linked, received_at):
                        self._identified.discard(record.origin)
                        return
                if isinstance(record.record, wire.Hello) and member is not None:
                    self._identified.add(record.origin)
                    if record.origin in self._accepted:
                        self._save_member(record.origin)
                return
            if source.id != self._hub_id:
                return
            if isinstance(record, wire.Ack) and record.ok and record.command in ("USB", "UNPAIR"):
                self._clear_hub()
                return
            if isinstance(record, wire.Cluster):
                self._cluster = record
                self._reported.clear()
            elif isinstance(record, wire.Candidate):
                self._candidates[record.node_id] = (received_at, record.firmware)
            elif isinstance(record, wire.Member):
                self._reported[record.node_id] = record
                if record.link != "up":
                    self._partners.lost(record.node_id)
                if record.node_id in self._accepted and record.node_id in self._identified and record.link != "lost":
                    self._save_member(record.node_id)

    def _clear_hub(self):
        self._registry().set_hub(None)
        self._partners.disconnect()
        self._hub_id = ""
        self._port = ""
        self._reported.clear()
        self._candidates.clear()
        self._accepted.clear()
        self._identified.clear()
        self._cluster = None

    def _save_member(self, node_id):
        registry = self._registry()
        if any(node.id == node_id and node.saved for node in registry.saved()):
            self._accepted.discard(node_id)
            return
        try:
            registry.save(node_id, name="", ble=False, led=None)
        except ValueError:
            return
        self._accepted.discard(node_id)

    def _hub_reach(self):
        if not self._hub_id or self._links is None:
            return None
        reach = self._links.reach(self._hub_id)
        return reach if reach and reach["port"] == self._port and not reach["via"] and reach["state"] == "ready" else None

    def _remembered_state(self, node_id):
        if not node_id or self._hub_reach() is not None:
            return ""
        reach = self._links.reach(node_id) if self._links is not None else None
        if not reach or reach["state"] != "ready" or reach["via"]:
            return "hub_not_linked"
        return "hub_role_unconfirmed"

    @staticmethod
    def _confirm(confirmed):
        return {"ok": False, "error": "confirm_required", "level": "notice",
                "reasons": [_NOTE], "notes": []} if not confirmed else None

    @staticmethod
    def _result(ticket):
        state = ticket.wait(ANSWER_S)
        return {"ok": state == "ok", "state": state, "detail": ticket.detail,
                "passed_on": ticket.passed_on}

    def _record(self, action, result, *, node_id=None, user=None):
        if self._links is None:
            return
        try:
            self._links.record("qm_node_control", node=node_id or self._hub_id,
                               control=action, user=user, result=result)
        except Exception:
            pass

    def make(self, port, *, confirmed=False, user: str | None = None,
             stopped: Admission | None = None):
        if (question := self._confirm(confirmed)) is not None:
            return question
        if self._links is None:
            return {"ok": False, "reason": "Scanner node links are not available."}
        link = next((row for row in self._links.links() if row["port"] == port and row["state"] == "ready"), None)
        if not link or not _ID.fullmatch(link["node_id"]):
            return {"ok": False, "reason": "A ready wired board is required."}
        node_id = link["node_id"]
        if self._links.reach(node_id)["via"]:
            return {"ok": False, "reason": "A wireless board cannot be the hub."}
        try:
            vault = self._vault()
            keys = vault.get("qm_hub_keys", {})
            if not isinstance(keys, dict):
                keys = {}
            key = keys.get(node_id)
            if not isinstance(key, str) or not re.fullmatch(r"[0-9a-fA-F]{32}", key) or int(key, 16) == 0:
                key = "0" * 32
                while int(key, 16) == 0:
                    key = secrets.token_bytes(16).hex()
                vault.set("qm_hub_keys", {**keys, node_id: key})
        except VaultLockedError:
            return {"ok": False, "reason": _LOCKED}
        ticket = self._links.send(node_id, "HUB", "6", key, origin=Origin.PERSON, stopped=stopped)
        result = self._result(ticket)
        if result["ok"]:
            with self._lock:
                self._registry().set_hub(node_id)
                self._partners.disconnect()
                self._hub_id, self._port = node_id, port
                self._reported.clear()
                self._candidates.clear()
                self._accepted.clear()
                self._identified.clear()
                self._cluster = None
        self._record("hub_make", result["state"], node_id=node_id, user=user)
        return result

    def pair(self, seconds=60, *, confirmed=False, user: str | None = None,
             stopped: Admission | None = None):
        if (question := self._confirm(confirmed)) is not None:
            return question
        if type(seconds) is not int or not 0 <= seconds <= 600:
            return {"ok": False, "reason": "Pairing lasts from 0 to 600 seconds."}
        try:
            self._vault()
        except VaultLockedError:
            return {"ok": False, "reason": _LOCKED}
        if self._hub_reach() is None:
            return {"ok": False, "reason": "No ready hub is connected."}
        # No seconds closes the pairing, which no stop holds back.
        result = self._result(self._links.send(self._hub_id, "PAIR", str(seconds), origin=Origin.PERSON,
                                               stopped=stopped if seconds else None))
        self._record("hub_pair_close" if seconds == 0 else "hub_pair", result["state"], user=user)
        return result

    def admit(self, node_id, *, confirmed=False, user: str | None = None,
              stopped: Admission | None = None):
        if (question := self._confirm(confirmed)) is not None:
            return question
        with self._lock:
            candidate = self._candidates.get(node_id)
            if not isinstance(node_id, str) or not _ID.fullmatch(node_id) or not candidate or time.time() - candidate[0] > 30:
                return {"ok": False, "reason": "A fresh pairing request is required."}
        if self._hub_reach() is None:
            return {"ok": False, "reason": "No ready hub is connected."}
        result = self._result(self._links.send(self._hub_id, "ADMIT", node_id, origin=Origin.PERSON,
                                               stopped=stopped))
        if result["ok"]:
            with self._lock:
                self._accepted.add(node_id)
                member = self._reported.get(node_id)
                if member is not None and member.link != "lost" and node_id in self._identified:
                    self._save_member(node_id)
        self._record("hub_admit", result["state"], user=user)
        return result

    def forget(self, node_id, *, confirmed, user: str | None = None):
        if not confirmed:
            return {"ok": False, "error": "confirm_required", "level": "notice",
                    "reasons": ["The hub may be unreachable or its membership may differ from the saved list."], "notes": []}
        if not isinstance(node_id, str) or not _ID.fullmatch(node_id) or self._hub_reach() is None:
            return {"ok": False, "reason": "A ready hub and a valid member are required."}
        result = self._result(self._links.send(self._hub_id, "FORGET", node_id, origin=Origin.PERSON))
        if result["ok"]:
            with self._lock:
                self._reported.pop(node_id, None)
                self._partners.lost(node_id)
                self._accepted.discard(node_id)
                self._candidates.pop(node_id, None)
        self._record("hub_forget", result["state"], user=user)
        return result

    def unpair(self, node_id, *, confirmed=False, user: str | None = None):
        if not confirmed:
            return {"ok": False, "error": "confirm_required", "level": "notice",
                    "reasons": ["Clearing this board's pairing makes it rejoin before it can work by radio."],
                    "notes": []}
        if not isinstance(node_id, str) or not _ID.fullmatch(node_id) or self._links is None:
            return {"ok": False, "reason": "A valid linked board is required."}
        reach = self._links.reach(node_id)
        if reach is not None and reach["via"]:
            return {"ok": False, "reason": "Plug the board in or hold its pairing button; UNPAIR cannot be relayed."}
        if reach is None or reach["state"] != "ready":
            return {"ok": False, "reason": "The board must be linked by its own port and ready."}
        result = self._result(self._links.send(node_id, "UNPAIR", origin=Origin.PERSON))
        if result["ok"] and node_id == self._hub_id:
            with self._lock:
                self._clear_hub()
        self._record("hub_unpair", result["state"], node_id=node_id, user=user)
        return result

    def to(self, child_id, command, *args, confirmed=False, user: str | None = None,
           stopped: Admission | None = None):
        if command not in RELAYED_COMMANDS:
            return {"ok": False, "reason": "The hub does not pass that command on."}
        danger = safety.command_danger("#" + command, NAME)
        if (danger or command == "REBOOT") and not confirmed:
            reasons = [safety.lab_only_warning_text("#" + command, danger)] if danger else []
            if command == "REBOOT":
                reasons.append("A restart ends the child's current sweep.")
            return {"ok": False, "error": "confirm_required", "level": danger or "notice",
                    "reasons": reasons, "notes": []}
        if (self._hub_reach() is None or child_id not in self._reported
                or not any(node.id == child_id and node.saved for node in self._registry().saved())):
            return {"ok": False, "reason": "The child is not admitted by a ready hub."}
        result = self._result(self._links.send(child_id, command, *args, origin=Origin.PERSON,
                                               stopped=stopped))
        self._record("hub_relay", result["state"], node_id=child_id, user=user)
        return result

    def members(self) -> list[HubMember]:
        with self._lock:
            registry = self._registry()
            remembered = registry.last_hub()
            saved = {node.id: node for node in registry.saved() if node.wireless}
            ids = set(saved) | set(self._reported) | set(self._candidates)
            rows = []
            for node_id in sorted(ids):
                member = self._reported.get(node_id)
                candidate = self._candidates.get(node_id)
                node = saved.get(node_id)
                state = "admitted" if node and member and member.link == "up" else "lost" if node else "pending"
                rows.append(HubMember(id=node_id, state=state,
                                      age_ms=member.heard_ms if member else None,
                                      rssi=member.rssi if member and member.rssi is not None and -127 <= member.rssi <= 0 else None,
                                      via=member.via or self._hub_id if member else self._hub_id,
                                      hops=member.hops if member else None,
                                      foreign=node_id in self._partners.foreign or bool(candidate and candidate[1] in FORMATS),
                                      requested_at=candidate[0] if candidate else None))
            if self._remembered_state(remembered) == "hub_not_linked":
                rows.append(HubMember(id=remembered, state="lost", age_ms=None, rssi=None,
                                      via="", hops=None, foreign=False, requested_at=None))
            return rows

    def discrepancies(self) -> list[dict]:
        with self._lock:
            registry = self._registry()
            saved = {node.id for node in registry.saved() if node.wireless}
            reported = set(self._reported)
            remembered = registry.last_hub()
            state = self._remembered_state(remembered)
            reason = ("The remembered hub is not linked." if state == "hub_not_linked"
                      else "The linked board has not reported a hub role.")
            rows = [{"id": remembered, "kind": state, "reason": reason}] if state else []
            rows.extend({"id": key, "kind": "missing_from_hub"} for key in sorted(saved - reported))
            rows.extend({"id": key, "kind": "not_saved_here"} for key in sorted(reported - saved))
            return rows

    def foreign_source(self, origin):
        with self._lock:
            return origin in self._partners.foreign

    def partner_status(self):
        with self._lock:
            state = self._partners.status(self._hub_reach() is not None)
            nodes = {node.id: node for node in self._registry().snapshot() if node.wireless}
            state["remembered"] = [{"id": node.id, "label": node.name}
                                   for node in nodes.values() if node.saved]
            for row in state["receivers"]:
                node = nodes.get(row["origin"])
                row["bad_lines"] = node.health.bad_lines if node else None
            return state

    def partner_subjects(self):
        with self._lock:
            return (f"partner-session:{self._partners.revision}",)

    def start_partners(self, mode, label, subjects, *, stopped: Admission | None = None):
        with self._lock:
            if subjects != self.partner_subjects():
                raise ValueError("Partner session changed. Refresh and review it again.")
            with stop_gate.beginning(stopped) as late:
                if late:
                    raise ValueError(safety.STOPPED_FIRST.format("partner session"))
                self._partners.start(mode, label)
            return self.partner_status()

    def stop_partners(self):
        with self._lock:
            self.cancel_all()
            return self.partner_status()

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        return self._partners.active

    def cancel_all(self):
        with self._lock:
            self._partners.stop()

    def close(self):
        self.cancel_all()
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None


def build(ctx):
    return Hub(ctx.service("qm_links"), lambda: ctx.service("node_registry"), ctx.vault, ctx.audit)
