"""Cross-device communication — shared target pool, event bus, and auto-routing."""

from __future__ import annotations

import copy
import logging
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, replace
from typing import Any, Callable

from src.core.command_secrets import without_secrets
from src.models.target import Target, TargetType, normalize_target_key

log = logging.getLogger(__name__)


# ── Event Bus ────────────────────────────────────────────────────────

EventCallback = Callable[[str, dict[str, Any]], None]  # (topic, payload)


class EventBus:
    """Thread-safe publish/subscribe event bus.

    Subscribers register callbacks for string topics.  Publishers
    fire events to a topic, and every matching subscriber is called
    synchronously in the publisher's thread.

    Wildcard ``*`` matches all topics.
    """

    def __init__(self) -> None:
        self._subscribers: dict[str, list[EventCallback]] = {}
        self._lock = threading.Lock()

    def subscribe(self, topic: str, callback: EventCallback) -> None:
        """Register *callback* for *topic* (use ``*`` for all)."""
        with self._lock:
            self._subscribers.setdefault(topic, []).append(callback)

    def unsubscribe(self, topic: str, callback: EventCallback) -> None:
        """Remove a previously registered callback."""
        with self._lock:
            cbs = self._subscribers.get(topic, [])
            if callback in cbs:
                cbs.remove(callback)

    def publish(self, topic: str, payload: dict[str, Any] | None = None) -> None:
        """Fire an event on *topic*."""
        payload = payload or {}
        with self._lock:
            specific = list(self._subscribers.get(topic, []))
            wildcard = list(self._subscribers.get("*", []))
        for cb in specific + wildcard:
            try:
                cb(topic, payload)
            except Exception:
                log.exception("EventBus callback error (topic=%s)", topic)

    @property
    def topics(self) -> list[str]:
        """Return all topics with at least one subscriber."""
        with self._lock:
            return [t for t, cbs in self._subscribers.items() if cbs]


# ── Target Pool ──────────────────────────────────────────────────────

# The most targets the list keeps. Rotating BLE and Wi-Fi addresses, or a flood of SubGHz signals,
# could otherwise grow it until memory runs out. The list is a view of what is around now, so a
# full list takes a new target in and lets the one seen longest ago go.
_MAX_TARGETS = 5000
TARGETS_FULL = ("The target list is full: it holds the {:,} targets seen most recently, and those "
                "seen longest ago go from it.")


def targets_went(state: dict[str, Any]) -> str | None:
    """What a person is told of the targets that went because the list was full, true of *state*
    as :meth:`TargetPool.state` gives it, or None while none went. Only a full list that no
    person took a target from since it was last cleared holds the targets seen most recently:
    any other says how many went."""
    dropped, limit = state["dropped"], state["limit"]
    if not dropped:
        return None
    if state["full"] and not state["removed_since_cleared"]:
        return (f"The list holds the {limit:,} target{'' if limit == 1 else 's'} seen most "
                f"recently. {dropped:,} seen longer ago {'has' if dropped == 1 else 'have'} gone "
                "from the list since it was last cleared.")
    return (f"Since the list was last cleared, {dropped:,} target{'' if dropped == 1 else 's'} "
            "seen longer ago went from it while it was full.")


class TargetPool:
    """Thread-safe shared collection of discovered wireless targets.

    Targets are keyed by their :attr:`Target.key` (``type:mac``).
    Adding a duplicate key updates the existing entry's last_seen
    and signal fields instead of creating a new one.

    An :class:`EventBus` broadcasts ``target.added`` for a new target,
    ``target.updated`` for one seen again or whose scan index was taken off,
    ``target.removed`` for one that left the list (a person removed it,
    or the list was full and it was the one seen longest ago), and
    ``target.cleared`` with the count when the list is cleared.
    """

    def __init__(self, bus: EventBus | None = None) -> None:
        self._targets: OrderedDict[str, Target] = OrderedDict()
        self._lock = threading.Lock()
        self.bus = bus or EventBus()
        self._dropped = 0  # targets that went because the list was full
        self._removed = False  # whether a person removed one since the list was last cleared

    # ── Accessors ────────────────────────────────────────────────────

    @property
    def count(self) -> int:
        with self._lock:
            return len(self._targets)

    def all(self) -> list[Target]:
        """Return a snapshot of all targets."""
        with self._lock:
            return list(self._targets.values())

    def by_type(self, tt: TargetType) -> list[Target]:
        with self._lock:
            return [t for t in self._targets.values() if t.target_type == tt]

    def get(self, key: str) -> Target | None:
        with self._lock:
            return self._targets.get(normalize_target_key(key))

    def state(self) -> dict[str, Any]:
        """How many targets the list holds, its limit, how many went because it was full,
        whether it is full, and whether a person removed one since it was last cleared."""
        with self._lock:
            count, dropped, removed = len(self._targets), self._dropped, self._removed
        return {"count": count, "limit": _MAX_TARGETS, "dropped": dropped,
                "full": count >= _MAX_TARGETS, "removed_since_cleared": removed}

    # ── Mutation ─────────────────────────────────────────────────────

    def add(self, target: Target) -> bool:
        """Add or update a target. A new target at the limit takes the place of the one seen
        longest ago.

        Returns:
            True if this is a new target, False if updated.
        """
        updated_payload: dict | None = None
        gone: Target | None = None
        first_gone = False
        if target.target_type is TargetType.BLE:
            # Keep pool storage independent of the parser/caller's mutable metadata. Later BLE reports
            # replace this record, so a reader holding an earlier row keeps its coherent source/signal/time.
            target = replace(target, extra=copy.deepcopy(target.extra))
        with self._lock:
            existing = self._targets.get(target.key)
            if existing and target.target_type is TargetType.BLE:
                # BLE has no AP/client index ownership pair to preserve. Adopt this incoming report as a
                # whole, including unknown RSSI (0) and any omitted latest-only metadata. Never attribute an
                # old signal/address type/index to a new reporting source. First-seen and a known name remain.
                latest = replace(target, timestamp=existing.timestamp, ssid=target.ssid or existing.ssid)
                self._targets[target.key] = latest
                updated_payload = latest.to_dict()
                self._targets.move_to_end(target.key)
            elif existing and target.mac.startswith("idx:"):
                # A target with no address, kept by the number a board gave it, is what the board
                # last listed at that number, whole: its name also when it is empty, its run and
                # its doubt. A name an earlier row gave is never shown beside a number the board
                # now holds for another network, and another name is first seen now.
                latest = (target if target.ssid != existing.ssid
                          else replace(target, timestamp=existing.timestamp))
                self._targets[target.key] = latest
                updated_payload = latest.to_dict()
                self._targets.move_to_end(target.key)
            elif existing:
                # Don't let a re-observation that omits a field clobber a known value: channel/rssi 0 is
                # the unknown-sentinel everywhere, so pass None (a no-op in update_seen) when it's 0.
                existing.update_seen(
                    rssi=target.rssi if target.rssi else None,
                    channel=target.channel if target.channel else None,
                )
                # Latest-wins on a non-empty SSID (never clobber a known SSID with an empty one).
                if target.ssid:
                    existing.ssid = target.ssid
                # A board may print an access point's security on a later line than its address
                # (a GhostESP C5 or C6), so a later sighting fills or corrects it. One that is
                # empty or the board's word for not knowing only fills an empty field.
                for field in ("encryption", "vendor"):
                    later = getattr(target, field)
                    if later and (not getattr(existing, field) or later.casefold() != "unknown"):
                        setattr(existing, field, later)
                # A per-device scan index (extra['index']) is only meaningful paired with the device
                # whose current scan produced it. On a re-observation that carries an index, refresh
                # BOTH the index and device_source together — otherwise a reordered rescan strands a
                # stale ordinal that an {index}-based action (BW16 AT+DEAUTHIDX) would then fire at a
                # DIFFERENT AP. If the new observation has no index, leave the pair untouched (don't
                # orphan a prior index under a later non-index source).
                incoming_extra = getattr(target, "extra", None) or {}
                if incoming_extra.get("index") is not None:
                    existing.extra["index"] = incoming_extra["index"]
                    existing.device_source = target.device_source
                updated_payload = existing.to_dict()
                self._targets.move_to_end(target.key)
            else:
                # The dict stays in the order last seen (move_to_end on every sighting, a new key
                # at the end), so the one seen longest ago is at the front.
                if len(self._targets) >= _MAX_TARGETS:
                    _key, gone = self._targets.popitem(last=False)
                    self._dropped += 1
                    first_gone = self._dropped == 1
                self._targets[target.key] = target
        # Publish OUTSIDE the lock: the non-reentrant pool lock must not be held across subscriber
        # callbacks, or a blocking subscriber that reads the pool would deadlock the reader thread.
        if first_gone:
            log.warning(TARGETS_FULL.format(_MAX_TARGETS))
        if gone is not None:
            self.bus.publish("target.removed", gone.to_dict())
        if updated_payload is not None:
            self.bus.publish("target.updated", updated_payload)
            return False
        self.bus.publish("target.added", target.to_dict())
        return True

    def remove(self, key: str) -> Target | None:
        with self._lock:
            t = self._targets.pop(normalize_target_key(key), None)
            if t is not None:
                self._removed = True
        if t:
            self.bus.publish("target.removed", t.to_dict())
        return t

    def clear(self) -> int:
        """Remove all targets, the count of those that went and the mark of a person's remove,
        return the count removed."""
        with self._lock:
            n = len(self._targets)
            self._targets.clear()
            self._dropped = 0
            self._removed = False
        self.bus.publish("target.cleared", {"count": n})
        return n

    def invalidate_index(self, device_source: str, target_type: TargetType | None = None) -> int:
        """Drop the per-device scan ``extra['index']`` from every target found by *device_source*
        (optionally only of *target_type*); return the count cleared.

        Called when that device's on-device scan list is cleared (`clearlist`/`reboot`): the parser
        ordinal restarts at 0, but a pool target seen BEFORE the clear and not re-seen after keeps a
        stale ordinal that maps to a DIFFERENT on-device row — so an {index}-based action (Deauth
        AP `select ap {index}`) fires at the WRONG AP. Clearing the index makes the resolver drop
        the {index} action until the target is re-seen (re-assigning a correct ordinal via add)."""
        changed: list[dict] = []
        with self._lock:
            for t in self._targets.values():
                if getattr(t, "device_source", None) != device_source:
                    continue
                if target_type is not None and t.target_type != target_type:
                    continue
                if (getattr(t, "extra", None) or {}).get("index") is not None:
                    t.extra.pop("index", None)
                    changed.append(t.to_dict())
        # Publish OUTSIDE the lock (same discipline as add()): a subscriber that reads the pool must
        # not deadlock the caller thread.
        for payload in changed:
            self.bus.publish("target.updated", payload)
        return len(changed)

    def mark_doubt(self, device_source: str, run: int, doubt: list[dict]) -> None:
        """Give *doubt* as ``extra['doubt']`` to every target whose newest row came in the scan
        *run* of *device_source* (only an access point's row has a run) and that still holds
        its number. A number is dropped when that board's list starts again or another parser
        takes the port, and a parser counts its runs from one, so a target with no number may
        be of another run of the same count."""
        changed: list[dict] = []
        with self._lock:
            for t in self._targets.values():
                if (t.device_source == device_source and t.extra.get("run") == run
                        and t.extra.get("index") is not None and t.extra.get("doubt") != doubt):
                    t.extra["doubt"] = doubt
                    changed.append(t.to_dict())
        for payload in changed:
            self.bus.publish("target.updated", payload)


# ── Auto Router ──────────────────────────────────────────────────────

@dataclass
class RoutingRule:
    """A rule that routes targets matching criteria to a device command.

    Attributes:
        name: Rule identifier.
        target_type: Target type to match (None = any).
        ssid_pattern: Substring match on SSID (empty = any).
        min_rssi: Minimum RSSI to qualify.
        device_port: Device port to route the command to.
        command_template: Command string with ``{mac}`` / ``{ssid}`` / ``{channel}`` placeholders.
        enabled: Whether the rule is active.
        cooldown: Minimum seconds between firings for the same target.
        confirmed: The operator armed this rule knowing its command is dangerous. A rule fires
            with nobody there to ask, so only such a rule may send a dangerous command.
    """

    name: str
    target_type: TargetType | None = None
    ssid_pattern: str = ""
    min_rssi: int = -100
    device_port: str = ""
    command_template: str = ""
    enabled: bool = True
    cooldown: float = 30.0
    confirmed: bool = False


# Only these placeholders are ever substituted into a routing command template. Using an
# explicit regex sub (NOT str.format) is the fix for a format-string injection: str.format on
# attacker-influenced data allows '{mac.__class__.__init__.__globals__[...]}' object traversal.
_PLACEHOLDER_RE = re.compile(r"\{(mac|ssid|channel)\}")
# Control chars (incl. newline) must never reach the serial command — a crafted SSID like
# "foo\nreboot" could otherwise inject extra commands (defense-in-depth with SerialConnection.write).
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_MAC_RE = re.compile(r"^[0-9A-Fa-f:]{0,17}$")
_MAX_VALUE_LEN = 64


def _sanitize_value(value: Any) -> str:
    """Strip control characters and cap length on an over-the-air value before it is
    interpolated into a serial command."""
    s = str(value)
    s = _CTRL_RE.sub("", s)
    return s[:_MAX_VALUE_LEN]


def _safe_render(template: str, mac: str, ssid: str, channel: Any) -> str:
    """Render a routing command template by substituting ONLY the fixed {mac}/{ssid}/{channel}
    placeholders with sanitized values — no str.format, so no attribute/format-string traversal."""
    values = {
        "mac": _sanitize_value(mac),
        "ssid": _sanitize_value(ssid),
        "channel": str(int(channel)) if str(channel).lstrip("-").isdigit() else "",
    }
    return _PLACEHOLDER_RE.sub(lambda m: values.get(m.group(1), ""), template)


@dataclass(frozen=True)
class RouteUncertain:
    reason: str


class AutoRouter:
    """Rules engine that routes targets to device commands.

    When a target arrives (via :class:`EventBus`), the router evaluates
    all enabled rules and invokes a ``send_command`` callback for each
    match.
    """

    def __init__(
        self,
        bus: EventBus,
        send_command: Callable[[str, str], str | RouteUncertain | None],
        needs_confirm: Callable[[str, str], bool] | None = None,
    ) -> None:
        """
        Args:
            bus: EventBus to subscribe to ``target.added`` events.
            send_command: Callable(port, command) to execute matched rules. It may return a
                sentence saying why nothing was written or RouteUncertain when delivery is unknown.
            needs_confirm: Callable(port, text): would a person typing *text* to *port* have to
                confirm it first? With it, a fire is checked the way a typed command is (see
                :meth:`_refusal`). Without it, every match fires.
        """
        self._bus = bus
        self._send = send_command
        self._needs_confirm = needs_confirm
        self._rules: list[RoutingRule] = []
        self._cooldowns: dict[tuple[str, str], float] = {}  # (rule.name, target_key) -> last_fire
        self._lock = threading.Lock()

        from src.core.lifecycle import CallbackScope

        self._subscriptions = CallbackScope()
        self._subscriptions.register(
            lambda cb: self._bus.subscribe("target.added", cb),
            lambda cb: self._bus.unsubscribe("target.added", cb),
            self._on_target,
        )

    def close(self, timeout: float | None = 5.0) -> None:
        """Stop receiving shared target events and drain an in-flight route."""
        self._subscriptions.close(timeout)

    def fence(self) -> None:
        self._subscriptions.fence()

    # ── Rules ────────────────────────────────────────────────────────

    def add_rule(self, rule: RoutingRule) -> None:
        with self._lock:
            self._rules.append(rule)
        log.info("AutoRouter: added rule %r", rule.name)

    def remove_rule(self, name: str) -> bool:
        with self._lock:
            before = len(self._rules)
            self._rules = [r for r in self._rules if r.name != name]
            removed = len(self._rules) < before
            if removed:
                # Drop the removed rule's cooldown stamps so they neither linger as a slow leak
                # nor skew the size-cap eviction cutoff once the rule is gone. Keys are
                # (rule.name, target_key) TUPLES, so matching on k[0] is EXACT. A string "name:"
                # prefix (the old form) also matched a SIBLING rule whose name starts with
                # name + ":" — rule names are free-form and may contain colons — wiping that
                # sibling's cooldown and letting it re-fire its routed command (e.g. a deauth)
                # inside its own cooldown window.
                self._cooldowns = {
                    k: t for k, t in self._cooldowns.items() if k[0] != name
                }
            return removed

    def list_rules(self) -> list[RoutingRule]:
        with self._lock:
            return list(self._rules)

    # ── Internal ─────────────────────────────────────────────────────

    def _on_target(self, _topic: str, payload: dict[str, Any]) -> None:
        target_type = TargetType(payload.get("target_type", "ap"))
        mac = payload.get("mac", "")
        ssid = payload.get("ssid", "")
        rssi = payload.get("rssi", 0)
        channel = payload.get("channel", 0)
        target_key = f"{target_type.value}:{mac}"

        with self._lock:
            rules = [r for r in self._rules if r.enabled]

        now = time.monotonic()
        for rule in rules:
            if not self._matches(rule, target_type, ssid, rssi):
                continue
            cooldown_key = (rule.name, target_key)
            # Atomic check-and-stamp: _on_target runs in EACH device's serial reader thread
            # (target.added is published synchronously from TargetPool.add), so with several radios
            # connected two threads can see the same target at once. Doing the get/compare/set outside
            # the lock let both observe an expired cooldown and BOTH fire the routed command.
            with self._lock:
                last = self._cooldowns.get(cooldown_key, 0.0)
                if now - last < rule.cooldown:
                    continue  # exits the with-block -> lock released
                self._cooldowns[cooldown_key] = now
                # Bound growth (otherwise one entry per rule x target lives forever — a slow leak over a
                # long wardrive): drop entries older than the largest current cooldown. Such an entry is
                # already expired for its own rule, so evicting it can never enable a blocked fire.
                if len(self._cooldowns) > 4096:
                    # Cut off on the largest cooldown across ALL rules (self._rules), NOT the
                    # enabled-only `rules` snapshot: a DISABLED rule still owns its stamps and may
                    # have a larger window than any enabled rule, so keying off the enabled set may
                    # evict a still-active cooldown and let a re-enabled same-name rule fire early.
                    cutoff = now - max((r.cooldown for r in self._rules), default=60.0)
                    self._cooldowns = {k: t for k, t in self._cooldowns.items() if t >= cutoff}

            # Validate the MAC shape only when the rule actually interpolates it. Non-WiFi targets
            # legitimately carry a non-MAC identifier in `mac` (SubGHz frequency, NFC/RFID UID, a BW16
            # index key), and a rule whose template doesn't use {mac} must still route them — the old
            # unconditional gate silently dropped every non-WiFi target with a "malformed MAC" warning.
            # _safe_render already sanitizes every value, so this check only rejects a clearly-malformed
            # MAC before it lands in a {mac} slot.
            if "{mac}" in rule.command_template and mac and not _MAC_RE.match(str(mac)):
                log.warning("AutoRouter: rejecting {mac} target with malformed MAC %r", mac)
                continue
            cmd = _safe_render(rule.command_template, mac, ssid, channel)
            refusal = self._refusal(rule, ssid, cmd)
            if refusal:
                log.warning("AutoRouter: rule %r did not fire for %s: %s",
                            rule.name, target_key, refusal)
                self._bus.publish("route.refused", {
                    "rule": rule.name, "port": rule.device_port, "reason": refusal})
                continue
            # INFO reaches the log file and the recent-log buffer. The target key is a MAC for a
            # Wi-Fi target, and the rendered command carries the SSID, so both are at DEBUG only.
            log.info("AutoRouter: rule %r matched a target", rule.name)
            log.debug("AutoRouter: rule %r matched target %s -> %s", rule.name, target_key,
                      without_secrets(cmd)[0])
            try:
                unsent = self._send(rule.device_port, cmd)
            except Exception:
                log.exception("AutoRouter send_command raised; delivery is not known")
                unsent = RouteUncertain("the send raised")
            if isinstance(unsent, str) and unsent:
                self._bus.publish("route.refused", {
                    "rule": rule.name, "port": rule.device_port, "reason": unsent})
                continue
            # A rule fires with nobody there, at whatever matching target a board reports, and a
            # board that prints names from the air can be made to report one that is not there.
            # The fire is not held for that: it says where the target came from.
            source = payload.get("device_source", "")
            kind, key = _sanitize_value(target_type.value), _sanitize_value(mac)
            if isinstance(unsent, RouteUncertain):
                self._bus.publish("route.uncertain", {
                    "rule": rule.name, "port": rule.device_port, "source": source,
                    "target": {"type": kind, "key": key}, "reason": unsent.reason,
                    "words": (
                        f"Rule '{rule.name}' tried to send its command to {rule.device_port} for "
                        f"a target that {source or 'a board'} reported. The send raised, "
                        "so the command may have reached the board. A board that prints the names "
                        "other devices send can be made to print such a row by a device nearby, so "
                        "that target may not be there. "
                        f"Target as reported: {kind} {key}")})
                continue
            self._bus.publish("route.fired", {
                "rule": rule.name, "port": rule.device_port, "source": source,
                "target": {"type": kind, "key": key},
                "words": (
                    f"Rule '{rule.name}' sent its command to {rule.device_port} for a target that "
                    f"{source or 'a board'} reported. A board that prints the names "
                    "other devices send can be made to print such a row by a device nearby, so "
                    "that target may not be there. "
                    f"Target as reported: {kind} {key}")})

    def _refusal(self, rule: RoutingRule, ssid: str, cmd: str) -> str:
        """Why this fire must not go out, or ``""``.

        The name a device reports can be anything a stranger chose, so it is checked on its own,
        as if it had been typed, before it counts as part of a command: no rule confirms it. The
        finished command is then checked too, and a dangerous one goes out only from a rule the
        operator armed for that.
        """
        ask = self._needs_confirm
        if ask is None:
            return ""
        port = rule.device_port
        if "{ssid}" in rule.command_template and ask(port, _sanitize_value(ssid)):
            return "the target's name reads as a dangerous command"
        if not rule.confirmed and ask(port, cmd):
            return "the command is dangerous and the rule was not armed for it"
        return ""

    @staticmethod
    def _matches(
        rule: RoutingRule,
        target_type: TargetType,
        ssid: str,
        rssi: int,
    ) -> bool:
        if rule.target_type is not None and rule.target_type != target_type:
            return False
        if rule.ssid_pattern and rule.ssid_pattern.lower() not in ssid.lower():
            return False
        # RSSI 0 is the 'unknown' sentinel (a real reading is dBm, always negative). An unknown signal
        # can't be shown to satisfy an EXPLICIT proximity floor, so it must not slip past one: without this,
        # `0 < -45` is False and a "nearby/strong APs only" rule fires on out-of-range targets — an attack
        # (deauth/etc.) aimed wider than intended. The default -100 floor imposes no real requirement, so
        # unknown still matches there.
        if rssi == 0:
            return rule.min_rssi <= -100
        if rssi < rule.min_rssi:
            return False
        return True
