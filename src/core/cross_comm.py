"""Shared targets, events and routing between devices."""

from __future__ import annotations

import copy
import logging
import re
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, replace
from typing import Any, Callable

from src.core.command_secrets import without_secrets
from src.core.field.security import keep_label
from src.models.target import Target, TargetType, normalize_target_key

log = logging.getLogger(__name__)


EventCallback = Callable[[str, dict[str, Any]], None]  # (topic, payload)


class EventBus:
    """Thread-safe bus with string topics. Matching callbacks run synchronously on the
    publisher's thread. ``*`` matches every topic.
    """

    def __init__(self) -> None:
        self._subscribers: dict[str, list[EventCallback]] = {}
        self._lock = threading.Lock()

    def subscribe(self, topic: str, callback: EventCallback) -> None:
        """Register *callback* for *topic* (use ``*`` for all)."""
        with self._lock:
            self._subscribers.setdefault(topic, []).append(callback)

    def unsubscribe(self, topic: str, callback: EventCallback) -> None:
        with self._lock:
            cbs = self._subscribers.get(topic, [])
            if callback in cbs:
                cbs.remove(callback)

    def publish(self, topic: str, payload: dict[str, Any] | None = None) -> None:
        payload = {} if payload is None else payload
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


# Rotating addresses and bursts of signals can exhaust memory. Evict the least recently seen
# target so new sightings remain visible.
_MAX_TARGETS = 5000
#: Published, besides ``target.updated``, when a board reports a target already in the list, with
#: that report's own values. ``target.updated`` also follows changes that are no report, such as
#: a dropped scan number, so only this and ``target.added`` stand for a sighting.
SEEN_AGAIN = "target.seen_again"
#: The least time between two records of a rule refused for the same target. A rule refused
#: because of what it would send is not tried again for the target within it either.
REFUSAL_QUIET_SECONDS = 60.0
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
    """Thread-safe targets keyed by ``type:mac``. Repeat sightings refresh last_seen and
    signal fields. The bus reports ``target.added`` for new entries and
    ``target.updated`` for sightings or scan index removal. ``target.removed`` covers
    manual removal and eviction of the stalest target at capacity. ``target.cleared``
    includes the count.
    """

    def __init__(self, bus: EventBus | None = None) -> None:
        self._targets: OrderedDict[str, Target] = OrderedDict()
        self._lock = threading.Lock()
        self.bus = bus or EventBus()
        self._dropped = 0  # targets that went because the list was full
        self._removed = False  # whether a person removed one since the list was last cleared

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
                # A BLE report belongs to one source. Carrying over RSSI or an address type
                # would attribute stale data to the new source. Keep the first sighting and any
                # known name.
                latest = replace(target, timestamp=existing.timestamp, ssid=target.ssid or existing.ssid)
                self._targets[target.key] = latest
                updated_payload = latest.to_dict()
                self._targets.move_to_end(target.key)
            elif existing and target.mac.startswith("idx:"):
                # A board can reuse a scan number for another network. Replace the whole
                # addressless row, even when the new name is empty.
                latest = (target if target.ssid != existing.ssid
                          else replace(target, timestamp=existing.timestamp))
                self._targets[target.key] = latest
                updated_payload = latest.to_dict()
                self._targets.move_to_end(target.key)
            elif existing:
                # Zero means unknown for channel and RSSI. Pass None to preserve a known value.
                existing.update_seen(
                    rssi=target.rssi if target.rssi else None,
                    channel=target.channel if target.channel else None,
                )
                if target.ssid:
                    existing.ssid = target.ssid
                # Some boards report security on a separate line after the address.
                existing.encryption = keep_label(existing.encryption, target.encryption)
                if target.vendor and (not existing.vendor or target.vendor.casefold() != "unknown"):
                    existing.vendor = target.vendor
                # A scan index belongs to the reporting device. Keep the pair together or a
                # reordered scan can point at a different network. Leave both alone if the new
                # report has no index.
                incoming_extra = getattr(target, "extra", None) or {}
                if incoming_extra.get("index") is not None:
                    existing.extra["index"] = incoming_extra["index"]
                    existing.device_source = target.device_source
                updated_payload = existing.to_dict()
                self._targets.move_to_end(target.key)
            else:
                # The least recently seen target stays at the front.
                if len(self._targets) >= _MAX_TARGETS:
                    _key, gone = self._targets.popitem(last=False)
                    self._dropped += 1
                    first_gone = self._dropped == 1
                self._targets[target.key] = target
        # Publish after unlocking. A subscriber that reads the pool would deadlock the reader.
        if first_gone:
            log.warning(TARGETS_FULL.format(_MAX_TARGETS))
        if gone is not None:
            self.bus.publish("target.removed", gone.to_dict())
        if updated_payload is not None:
            self.bus.publish("target.updated", updated_payload)
            self.bus.publish(SEEN_AGAIN, target.to_dict())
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
        # Subscribers may take the pool lock.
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


# Restrict substitution to known placeholders. str.format would allow attribute traversal on
# untrusted input.
_PLACEHOLDER_RE = re.compile(r"\{(mac|ssid|channel)\}")
# A newline in a network name could inject another serial command.
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_MAC_RE = re.compile(r"^[0-9A-Fa-f:]{0,17}$")
_MAX_VALUE_LEN = 64


def _sanitize_value(value: Any, bound: int = _MAX_VALUE_LEN) -> str:
    """Strip control characters and cap length on an over-the-air value before it is
    interpolated into a serial command or kept."""
    s = str(value)
    s = _CTRL_RE.sub("", s)
    return s[:bound]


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


_STANDING, _PASSING = "standing", "passing"


class AutoRouter:
    """For each target event, call ``send_command`` for every matching enabled rule."""

    def __init__(
        self,
        bus: EventBus,
        send_command: Callable[[str, str], str | RouteUncertain | None],
        needs_confirm: Callable[[str, str], bool] | None = None,
        *,
        is_dangerous: Callable[[str, str], bool] | None = None,
        defer: bool = False,
    ) -> None:
        """
        Args:
            bus: EventBus whose sightings, ``target.added`` and :data:`SEEN_AGAIN`, are tested
                against every rule: a target can come into a rule's range after it was first
                seen.
            send_command: Callable(port, command) to execute matched rules. It may return a
                sentence saying why nothing was written or RouteUncertain when delivery is unknown.
            needs_confirm: Callable(port, text): would a person typing *text* to *port* have to
                confirm it first? With it, a fire is checked the way a typed command is (see
                :meth:`_refusal`). Without it, every match fires.
            is_dangerous: Callable(port, text): is *text* a dangerous command for *port*, whatever
                the person chose to be asked about? It judges the names that come from the air.
                Without it, *needs_confirm* does.
            defer: Hear nothing until :meth:`subscribe`.
        """
        self._bus = bus
        self._send = send_command
        self._needs_confirm = needs_confirm
        self._is_dangerous = is_dangerous or needs_confirm
        self._rules: list[RoutingRule] = []
        self._cooldowns: dict[tuple[str, str], float] = {}  # (rule.name, target_key) -> last_fire
        # Fires being tried now. Two radios can report one target at once, and only one of
        # them tries the rule.
        self._trying: set[tuple[str, str]] = set()
        # (rule.name, target_key, reason) -> when that refusal was last recorded, and its kind.
        self._refused: dict[tuple[str, str, str], tuple[float, str]] = {}
        self._lock = threading.Lock()

        from src.core.lifecycle import CallbackScope

        self._subscriptions = CallbackScope()
        if not defer:
            self.subscribe()

    def subscribe(self) -> None:
        """Start hearing sightings. The first can come before this returns, so an owner that
        answers for it, as the hub does, holds the router before it asks for this."""
        for topic in ("target.added", SEEN_AGAIN):
            self._subscriptions.register(
                lambda cb, topic=topic: self._bus.subscribe(topic, cb),
                lambda cb, topic=topic: self._bus.unsubscribe(topic, cb),
                self._on_target,
            )

    def close(self, timeout: float | None = 5.0) -> None:
        """Stop receiving shared target events and drain an in-flight route."""
        self._subscriptions.close(timeout)

    def fence(self) -> None:
        self._subscriptions.fence()

    def in_callback(self) -> bool:
        """Whether the calling thread is inside a route that a close would drain."""
        return self._subscriptions.in_callback()

    def add_rule(self, rule: RoutingRule) -> None:
        """Add *rule*. A rule already there under its name goes, with its cooldowns."""
        with self._lock:
            # Rules are turned off and removed by name, so two of one name would go together.
            self._rules = [*(r for r in self._rules if r.name != rule.name), rule]
            self._cooldowns = {k: t for k, t in self._cooldowns.items() if k[0] != rule.name}
            self._refused = {k: t for k, t in self._refused.items() if k[0] != rule.name}
        log.info("AutoRouter: added rule %r", rule.name)

    def remove_rule(self, name: str) -> bool:
        with self._lock:
            before = len(self._rules)
            self._rules = [r for r in self._rules if r.name != name]
            removed = len(self._rules) < before
            if removed:
                # Rule names can contain colons. Prefix matching would clear other rules'
                # cooldowns and let them fire early. Stale entries also distort eviction.
                self._cooldowns = {
                    k: t for k, t in self._cooldowns.items() if k[0] != name
                }
                self._refused = {k: t for k, t in self._refused.items() if k[0] != name}
            return removed

    def list_rules(self) -> list[RoutingRule]:
        with self._lock:
            return list(self._rules)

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
            # Reader threads publish synchronously, so the check and the claim are one step.
            with self._lock:
                last = self._cooldowns.get(cooldown_key)
                # A refusal is not checked here: its reason is only known once the rule is
                # tried, and a new reason must be recorded at once.
                if cooldown_key in self._trying or (
                        last is not None and now - last < rule.cooldown):
                    continue
                self._trying.add(cooldown_key)
            try:
                if self._try_rule(rule, payload, target_type, target_key, mac, ssid, channel):
                    self._stamp(cooldown_key, now)
            finally:
                with self._lock:
                    self._trying.discard(cooldown_key)

    def _refuse(self, rule: RoutingRule, target_key: str, reason: str, kind: str, *,
                publish: bool = True) -> bool:
        """Record that *rule* did not fire for *target_key*, unless the same refusal was recorded
        within :data:`REFUSAL_QUIET_SECONDS`: a board reports a target in range many times a
        minute, and the rules' history must keep room for what rules sent. *kind* is
        :data:`_STANDING` for a refusal of what the rule would send, which holds until the
        rule changes, or :data:`_PASSING` for one of the moment, such as a busy port, which is
        tried again on the next sighting. A refusal not *publish*ed is only logged by the
        caller. Gives whether it was recorded."""
        now = time.monotonic()
        key = (rule.name, target_key, reason)
        with self._lock:
            earlier = self._refused.get(key)
            if earlier is not None and earlier[1] == kind and (
                    now - earlier[0] < REFUSAL_QUIET_SECONDS):
                return False
            self._refused[key] = (now, kind)
            if len(self._refused) > 4096:
                self._refused = {k: t for k, t in self._refused.items()
                                 if now - t[0] < REFUSAL_QUIET_SECONDS}
        if publish:
            log.warning("AutoRouter: rule %r did not fire for %s: %s", rule.name, target_key,
                        reason)
            self._bus.publish("route.refused", {
                "rule": rule.name, "port": rule.device_port, "reason": reason})
        return True

    def _stamp(self, cooldown_key: tuple[str, str], now: float) -> None:
        """Start the cooldown of a fire that went out, or may have."""
        with self._lock:
            self._cooldowns[cooldown_key] = now
            self._refused = {k: t for k, t in self._refused.items() if k[:2] != cooldown_key}
            # Entries older than the longest cooldown have expired for every rule. Keeping
            # them would grow the map indefinitely.
            if len(self._cooldowns) > 4096:
                # Disabled rules retain their cooldowns. Excluding them could let a rule
                # fire too soon when re-enabled.
                cutoff = now - max((r.cooldown for r in self._rules), default=60.0)
                self._cooldowns = {k: t for k, t in self._cooldowns.items() if t >= cutoff}

    def _try_rule(self, rule: RoutingRule, payload: dict[str, Any], target_type: TargetType,
                  target_key: str, mac: str, ssid: str, channel: Any) -> bool:
        """Fire *rule* for one sighting. Gives whether its command went out or may have; a
        fire refused before it was written gives False and is tried again on the next."""
        # Some devices use the mac field for a frequency, UID or scan index. Only a MAC
        # placeholder requires an address. _safe_render still sanitizes every value.
        if "{mac}" in rule.command_template and mac and not _MAC_RE.match(str(mac)):
            if self._refuse(rule, target_key, "the target's address is not a MAC address",
                            _STANDING, publish=False):
                log.warning("AutoRouter: rejecting {mac} target with malformed MAC %r", mac)
            return False
        cmd = _safe_render(rule.command_template, mac, ssid, channel)
        refusal = self._refusal(rule, ssid, cmd)
        if refusal:
            self._refuse(rule, target_key, refusal, _STANDING)
            return False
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
            self._refuse(rule, target_key, unsent, _PASSING)
            return False
        # A name from the air can forge a sighting. Rules still run unattended, so record
        # the source with each event.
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
            return True
        self._bus.publish("route.fired", {
            "rule": rule.name, "port": rule.device_port, "source": source,
            "target": {"type": kind, "key": key},
            "words": (
                f"Rule '{rule.name}' sent its command to {rule.device_port} for a target that "
                f"{source or 'a board'} reported. A board that prints the names "
                "other devices send can be made to print such a row by a device nearby, so "
                "that target may not be there. "
                f"Target as reported: {kind} {key}")})
        return True

    def _refusal(self, rule: RoutingRule, ssid: str, cmd: str) -> str:
        """Why this fire must not go out, or ``""``.

        The name a device reports can be anything a stranger chose, so it is checked on its own,
        as if it had been typed, before it counts as part of a command: no rule confirms it, and
        neither does turning warnings off. Nor may it make a harmless command dangerous, as a
        name that reads as a flag can. The finished command is then checked too, and a dangerous
        one goes out only from a rule the operator armed for that, or with warnings off.
        """
        dangerous, ask = self._is_dangerous, self._needs_confirm
        port = rule.device_port
        if "{ssid}" in rule.command_template and dangerous and (
                dangerous(port, _sanitize_value(ssid))
                or dangerous(port, cmd) and not dangerous(port, rule.command_template)):
            return "the target's name reads as a dangerous command"
        if ask and not rule.confirmed and ask(port, cmd):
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
        # Zero means unknown and would outrank every real RSSI. It can't satisfy an explicit
        # proximity limit. The default floor of -100 allows unknown readings.
        if rssi == 0:
            return rule.min_rssi <= -100
        if rssi < rule.min_rssi:
            return False
        return True


#: The most characters kept of a sentence the app said: a refusal's reason, a fire's words.
_MAX_WORDS_LEN = 2000
_OF_A_TARGET = (("source", ("device_source",), _MAX_VALUE_LEN),
                ("type", ("target_type",), _MAX_VALUE_LEN), ("key", ("mac",), _MAX_VALUE_LEN),
                ("name", ("ssid",), _MAX_VALUE_LEN), ("rssi", ("rssi",), None))
_OF_A_RULE = (("rule", ("rule",), _MAX_VALUE_LEN), ("port", ("port",), _MAX_VALUE_LEN))
_OF_ITS_TARGET = (("source", ("source",), _MAX_VALUE_LEN),
                  ("type", ("target", "type"), _MAX_VALUE_LEN),
                  ("key", ("target", "key"), _MAX_VALUE_LEN))
_REASON = ("reason", ("reason",), _MAX_WORDS_LEN)
_WORDS = ("words", ("words",), _MAX_WORDS_LEN)
#: What a record of each topic keeps: each field, the keys that reach it in what was published,
#: and the most characters of its text, or None for a whole number. Nothing else is kept: the
#: names and words in a payload come from the air, a board or a person.
_KEPT_OF = {
    "target.added": _OF_A_TARGET,
    "target.updated": _OF_A_TARGET,
    "target.removed": _OF_A_TARGET,
    "target.cleared": (("count", ("count",), None),),
    "route.refused": (*_OF_A_RULE, _REASON),
    "route.fired": (*_OF_A_RULE, *_OF_ITS_TARGET, _WORDS),
    "route.uncertain": (*_OF_A_RULE, *_OF_ITS_TARGET, _REASON, _WORDS),
}


#: Line breaks beyond the control characters, and surrogate code points that cannot be written
#: as UTF-8. The history takes these out. A command for a board keeps the line breaks because
#: they end no line there, and taking them out would change which network it names.
_HISTORY_EXCLUDED = re.compile(r"[\x85\u2028\u2029\ud800-\udfff]")


#: History runs on the board reader thread, where an untrusted name can fill a line. Scan at
#: most four times the field limit (8,000 characters at most). If filtering removes more than
#: three quarters, keep the shorter result.
_READ_OF_BOUND = 4


def _kept(payload: Any, path: tuple[str, ...], bound: int | None) -> str | int | None:
    """The value at *path* in *payload*, as a record keeps it: text with no control character,
    line break or surrogate code point, read no further than :data:`_READ_OF_BOUND` times *bound*
    and kept to *bound* characters, or with no *bound* a whole number. Anything else, and a
    value that is not there, is ``""`` or ``None``."""
    value = payload
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    if bound is None:
        return value if type(value) is int else None
    if type(value) is not str:
        return ""
    return _sanitize_value(_HISTORY_EXCLUDED.sub("", value[:_READ_OF_BOUND * bound]), bound)


#: How many records of the target list and of the rules are kept. They are kept apart because a
#: scan floods the first, and a rule's record is the one record of what it did with nobody there.
_TARGET_EVENTS, _RULE_EVENTS = 1000, 200
EVENTS_WENT = ("The event history keeps the newest {targets_kept:,} events of the target list and "
               "the newest {rules_kept:,} of the rules. Since the app started, {targets:,} older "
               "event{s} of the target list and {rules:,} of the rules have gone from it.")


def _events_went(targets: int, rules: int) -> str | None:
    """What a person is told of the records that went to make room, or None while none went."""
    if not targets and not rules:
        return None
    return EVENTS_WENT.format(targets_kept=_TARGET_EVENTS, rules_kept=_RULE_EVENTS,
                              targets=targets, s="" if targets == 1 else "s", rules=rules)


class _Newest:
    """The newest records of one kind, how many went to make room, and the number of the newest
    of those that went."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.records: deque[dict[str, Any]] = deque()
        self.dropped = 0
        self.gone = 0

    def keep(self, record: dict[str, Any]) -> None:
        if len(self.records) == self.limit:
            self.gone = self.records.popleft()["sequence"]
            self.dropped += 1
        self.records.append(record)

    def state(self, after: int) -> dict[str, int | bool]:
        return {"limit": self.limit, "dropped": self.dropped, "gap": after < self.gone}


class EventHistory:
    """What the target list and the routing rules did, kept in memory for a page to read.

    :meth:`record` is the bus's subscriber for :attr:`TOPICS`, so it runs on the publisher's
    thread, often a board's serial reader. It makes its record before it takes the lock, and the
    lock is held only to number the record and keep it, and by :meth:`read` to copy what is
    kept. Each record holds its ``sequence``, from 1, the ``at`` of *clock*, its ``topic`` and
    the fields :data:`_KEPT_OF` names for that topic.

    The newest records of the target list and those of the rules are kept apart, each up to its
    limit. A new record at the limit takes the place of the oldest of its kind, which is counted.
    """

    TOPICS = tuple(_KEPT_OF)

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._sequence = 0
        self._targets, self._rules = _Newest(_TARGET_EVENTS), _Newest(_RULE_EVENTS)

    def record(self, topic: str, payload: dict[str, Any]) -> None:
        record = {"sequence": 0, "at": self._clock(), "topic": topic}
        record.update((field, _kept(payload, path, bound))
                      for field, path, bound in _KEPT_OF[topic])
        kind = self._targets if topic.startswith("target.") else self._rules
        with self._lock:
            self._sequence += 1
            record["sequence"] = self._sequence
            kind.keep(record)

    def read(self, after: int) -> dict[str, Any]:
        """The records numbered above *after*, oldest first, ``latest``, the highest number
        given, and for each kind its limit, how many went (``dropped``) and whether one numbered
        above *after* went (``gap``). ``message`` says how many went, or is None."""
        with self._lock:
            latest = self._sequence
            held = [*self._targets.records, *self._rules.records]
            targets, rules = self._targets.state(after), self._rules.state(after)
        records = sorted((r for r in held if r["sequence"] > after),
                         key=lambda r: r["sequence"])
        return {"records": records, "latest": latest, "targets": targets, "rules": rules,
                "message": _events_went(targets["dropped"], rules["dropped"])}
