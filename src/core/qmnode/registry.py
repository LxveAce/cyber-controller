"""Saved scanner preferences and the last reports from each board."""

import re
import secrets
import time
from copy import deepcopy
from dataclasses import dataclass, field, replace
from threading import RLock

from src.config import settings

from ..field.codec import integer
from ..field.node import NodeHealth, ScannerNode
from ..field.source import SourceRef
from . import wire
from .feed import filter_reason

_LIMITS = {"wired": 8, "wireless": 17, "total": 20}
_ID = re.compile(r"[0-9a-f]{12}")
_PLAN_FIELD = re.compile(r"[a-zA-Z0-9_]{1,55}")
_LIGHTS = {
    "c3": {"ws2812,8", "gpio,8,1"},
    "c5": {"gpio,27,1", "ws2812,27", "gpio,28"},
    "c6": {"gpio,15,1", "ws2812,8"},
    "s3": {"gpio,21,1", "ws2812,48", "ws2812,38"},
}
_BOARDS = {*_LIGHTS, "c5-8mb", "stamp-c5"}
_REFERENCE_FIRMWARE = "1.3.0"


def _version(value):
    if not isinstance(value, str) or len(value) > 64:
        return None
    epoch, _, body = value.strip().rpartition(":")
    release, dash, revision = body.lower().removeprefix("v").partition("-")
    if not epoch:
        epoch = "0"
    if not dash:
        revision = "0"
    if not epoch.isdecimal() or not all(re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", p) for p in (release, revision)):
        return None
    return int(epoch), tuple(map(int, release.split("."))), tuple(map(int, revision.split(".")))


def _name(value):
    if not isinstance(value, str) or "\0" in value:
        raise ValueError("Invalid node name")
    return " ".join(value.split())[:16].rstrip()


def light_choices(board: str) -> tuple[str, ...]:
    family = "c5" if board in ("c5-8mb", "stamp-c5") else board
    return ("none", *sorted(_LIGHTS[family])) if family in _LIGHTS else ()


def light_warning(board: str, light: str) -> str:
    if board == "stamp-c5" and light == "gpio,28":
        return ("GPIO 28 is the pairing button on this board. "
                "With this light the button no longer opens pairing.")
    return ""


def _light(value, board=""):
    if isinstance(value, str):
        if value == "none":
            value = {"kind": "none"}
        elif re.fullmatch(r"(gpio|ws2812),[0-9]{1,2}(,[01])?", value):
            kind, pin, *polarity = value.split(",")
            value = {"kind": kind, "gpio": int(pin), "active_low": polarity == ["1"]}
        else:
            raise ValueError("Invalid node light")
    if not isinstance(value, dict) or type(value.get("active_low", False)) is not bool:
        raise ValueError("Invalid node light")
    kind, pin, low = value.get("kind"), value.get("gpio"), value.get("active_low", False)
    if kind == "none" and pin is None and not low:
        return {"kind": "none", "gpio": None, "active_low": False}
    options = light_choices(board) if board else set.union(*_LIGHTS.values())
    if kind not in ("gpio", "ws2812") or type(pin) is not int or not 0 <= pin <= 48:
        raise ValueError("Invalid node light")
    if f"{kind},{pin}" + (",1" if low else "") not in options:
        raise ValueError("This board does not support that light")
    return {"kind": kind, "gpio": pin, "active_low": low}


def _check_room(entries, wireless):
    if len(entries) >= _LIMITS["total"]:
        raise ValueError("At most 20 nodes can be saved")
    group = "wireless" if wireless else "wired"
    if sum(e.get("wireless", False) == wireless for e in entries.values()) >= _LIMITS[group]:
        raise ValueError(f"At most {_LIMITS[group]} {group} nodes can be saved")


def _preferences(rows):
    entries = {}
    hub = last = None
    if not isinstance(rows, list):
        return entries
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = row.get("id")
        if not isinstance(key, str) or not _ID.fullmatch(key) or key in entries:
            continue
        wireless = row.get("wireless") is True
        try:
            _check_room(entries, wireless)
            name = _name(row.get("name", ""))
        except ValueError:
            continue
        entry = {"id": key, "name": name, "ble": row.get("ble") is True}
        if row.get("led") is not None:
            try:
                entry["led"] = _light(row["led"])
            except ValueError:
                pass
        if wireless:
            entry["wireless"] = True
        elif row.get("hub") is True and not hub:
            hub = key
            entry["hub"] = True
        elif row.get("last_hub") is True and not last:
            last = key
        entries[key] = entry
    if hub or last:
        entries[hub or last]["last_hub"] = True
    return entries


def _health():
    return NodeHealth(
        uptime_ms=0, sweeps=0, last_sweep_ms=None, networks=0, devices=0,
        board_dropped=0, seq_lost=0, bad_lines=0, late=0, plan_version=None,
        plan_state="none", free_heap=None, run_state="idle", last_note="", last_acks={},
    )


@dataclass
class _Delivery:
    lines: dict[str, int] = field(default_factory=lambda: dict.fromkeys(wire.LINE_KINDS, 0))
    sightings: int = 0
    replays: int = 0
    invalid_signal: int = 0
    invalid_time: int = 0
    last_heard: float | None = None
    member: wire.Member | None = None
    route_heard: float | None = None
    cluster: wire.Cluster | None = None
    ended: float | None = None


@dataclass
class _Link:
    port: str
    hello: wire.Hello | None = None
    health: NodeHealth = field(default_factory=_health)
    expected: int | None = None
    heard: float | None = None
    activity: float = 0.0
    wireless: bool = False
    via: str = ""
    hops: int | None = None
    rssi: int | None = None
    state: str = "found"
    delivery: _Delivery = field(default_factory=_Delivery)

    def stats(self, now):
        d, h = self.delivery, self.health
        if d.ended is not None:
            now = d.ended

        def age(when):
            return None if when is None else max(0, round((now - when) * 1000))

        return {
            "lines": d.lines.copy(),
            "age_ms": age(d.last_heard),
            "via": self.via, "hops": self.hops, "route_age_ms": age(d.route_heard),
            "frames": d.member.frames if d.member else None,
            "retries": d.member.resent if d.member else None,
            "hub_relayed": d.cluster.relayed if d.cluster else None,
            "hub_dropped": d.cluster.dropped if d.cluster else None,
            "board_suppressed": None,  # Protocol 1 reports drops only.
            "sightings": d.sightings, "replays": d.replays,
            "seq_lost": h.seq_lost, "bad_lines": h.bad_lines,
            "host_filtered": h.late + d.invalid_signal + d.invalid_time,
            "late": h.late, "invalid_signal": d.invalid_signal, "invalid_time": d.invalid_time,
        }

    def forget_plan(self):
        self.health = replace(self.health, plan_version=None, plan_state="none")

    def report(self, record, at, *, parent_state=None) -> bool:
        h = self.health
        state = self.state if parent_state is None else parent_state
        if self.expected is not None and not isinstance(record, wire.Hello):
            gap, restart = wire.seq_gap(self.expected, record.seq)
            if restart and isinstance(record, (
                wire.WifiSeen, wire.BleSeen, wire.Member, wire.Cluster,
            )):
                self.delivery.replays += 1
                return False
            if restart and record.seq != ((self.expected - 1) & 0xFFFFFFFF):
                h = replace(_health(), seq_lost=h.seq_lost, bad_lines=h.bad_lines,
                            late=h.late, last_note="Node restarted")
                self.delivery.cluster = None
                state = "found"
            elif gap:
                h = replace(h, seq_lost=h.seq_lost + gap)
        self.heard, self.activity = at, time.monotonic()
        self.delivery.last_heard = self.activity
        self.state = state
        if isinstance(record, wire.Hello):
            self.hello = record
            self.health = replace(h, plan_version=_reported_version(h, record), run_state=record.state)
            return True
        self.expected = (record.seq + 1) & 0xFFFFFFFF
        if isinstance(record, wire.Status):
            h = replace(
                h, uptime_ms=record.uptime_ms, sweeps=record.sweeps,
                last_sweep_ms=record.last_sweep_ms, networks=record.networks,
                devices=record.devices, board_dropped=record.dropped,
                plan_version=_reported_version(h, record), free_heap=record.free_heap, run_state=record.state,
            )
        elif isinstance(record, wire.Ack):
            self.state = "ready"
            h = _acknowledged(h, record, at)
        elif isinstance(record, wire.Note):
            h = replace(h, last_note=record.text)
        elif isinstance(record, wire.Cluster):
            self.delivery.cluster = record
        elif isinstance(record, (wire.WifiSeen, wire.BleSeen)):
            self.delivery.sightings += 1
            match filter_reason(record, self.wireless, at):
                case "late":
                    h = replace(h, late=h.late + 1)
                case "invalid_signal":
                    self.delivery.invalid_signal += 1
                case "invalid_time":
                    self.delivery.invalid_time += 1
        self.health = h
        return True

    def snapshot(self, key, entry):
        identity = self.hello
        wireless = self.wireless if self.port else entry.get("wireless", self.wireless)
        hub = entry.get("hub", False) and not wireless
        state = self.state
        if not self.port and state != "updating":
            state = "lost" if wireless else "unplugged"
        elif self.port and time.monotonic() - self.activity >= (30 if wireless else 35):
            state = "lost"
        elif identity and (identity.protocol != 1 or identity.board not in _BOARDS):
            state = "unsupported"
        elif not identity or (state == "found" and entry):
            state = "connecting"
        online = state not in ("lost", "unplugged", "updating")
        health = deepcopy(self.health)
        if not online:
            health = replace(health, run_state="idle")
        elif entry.get("ble") and identity and "ble" not in identity.capabilities and not health.last_note:
            health = replace(health, last_note="Bluetooth unavailable")
        return ScannerNode(
            id=key, name=entry.get("name") or key[8:].upper(),
            board=identity.board if identity else "", firmware=identity.firmware if identity else "",
            protocol=str(identity.protocol) if identity else "", chip=identity.chip if identity else "",
            flash_mb=identity.flash_mb if identity else None,
            psram_mb=identity.psram_mb if identity else None,
            capabilities=identity.capabilities if identity else (),
            country=identity.country if identity else "", saved=bool(entry),
            ble_enabled=entry.get("ble", False), led=deepcopy(entry.get("led")),
            wireless=wireless, is_hub=hub, link_state=state, port=self.port if online else "",
            via=self.via if online else "", hops=self.hops if online else None,
            link_rssi=self.rssi if online else None, last_heard_at=self.heard,
            role="air" if wireless else "hub" if hub else "usb", health=health,
        )


def _reported_version(health, record):
    # A board can still report the previous plan while the new one is pending or rejected.
    if health.plan_state != "none":
        return health.plan_version
    return record.plan_version or None


def _acknowledged(health, record, at):
    ack = {"result": record.result, "detail": record.detail, "at": at}
    health = replace(health, last_acks={**health.last_acks, record.command: ack})
    if record.command == "PLAN":
        if record.ok:
            version = health.plan_version
            if re.fullmatch(r"[0-9]{1,10}", record.detail):
                version = int(record.detail)
            return replace(health, plan_state="accepted", plan_version=version)
        reason = record.detail if _PLAN_FIELD.fullmatch(record.detail) else "unknown"
        return replace(health, plan_state=f"rejected:{reason}")
    if record.ok and record.command in ("START", "STOP"):
        return replace(health, run_state="run" if record.command == "START" else "idle")
    return health


@dataclass(frozen=True)
class Slots:
    total: int
    wired: int
    wireless: int
    total_limit: int = _LIMITS["total"]
    wired_limit: int = _LIMITS["wired"]
    wireless_limit: int = _LIMITS["wireless"]


@dataclass(frozen=True)
class Removal:
    id: str
    name: str
    mark: str


class Superseded(ValueError):
    """The removal named in a review can no longer be undone."""


class NodeRegistry:
    def __init__(self, load_settings, patch_settings):
        self._lock = RLock()
        self._patch = patch_settings
        self._load = load_settings
        self._saved = self._boards()
        self._seen: dict[str, _Link] = {}
        self._ports: dict[str, _Link] = {}
        self._removal: Removal | None = None
        self._removed_row: dict | None = None

    def _boards(self, *, editing=False):
        view = self._load()
        if editing and isinstance(view, settings.UnconfirmedSettings):
            raise ValueError(view.message)
        scanners = view.get("scanners")
        return _preferences(scanners.get("nodes") if isinstance(scanners, dict) else None)

    def limits(self) -> dict:
        return _LIMITS.copy()

    def slots(self) -> Slots:
        with self._lock:
            total = len(self._saved)
            wireless = sum(row.get("wireless", False) for row in self._saved.values())
            return Slots(total, total - wireless, wireless)

    def saved_row(self, node_id: str) -> dict | None:
        with self._lock:
            return deepcopy(self._saved.get(node_id))

    def set_plan_state(self, node_id: str, version: int, state: str) -> None:
        with self._lock:
            link = self._seen.get(node_id)
            if not link or not link.port or link.state == "lost":
                return
            if state not in ("sent", "accepted") and not (
                isinstance(state, str) and state.startswith("rejected:")
                and _PLAN_FIELD.fullmatch(state.removeprefix("rejected:"))
            ):
                raise ValueError("Invalid plan state")
            link.health = replace(link.health, plan_version=integer(version), plan_state=state)

    def set_hub(self, node_id: str | None) -> None:
        with self._lock, settings._WRITE_LOCK:
            self._saved = self._boards(editing=True)
            entries = {key: row.copy() for key, row in self._saved.items()}
            for row in entries.values():
                row.pop("hub", None)
                if node_id is not None:
                    row.pop("last_hub", None)
            if node_id is not None:
                link = self._seen.get(node_id)
                if entries.get(node_id, {}).get("wireless") or (link and link.wireless):
                    raise ValueError("A wireless node cannot be the hub")
                if node_id not in entries:
                    if not link or not link.port:
                        raise ValueError("Expected a known wired node")
                    _check_room(entries, False)
                    entries[node_id] = {"id": node_id, "name": "", "ble": False}
                entries[node_id].update(hub=True, last_hub=True)
            if entries != self._saved:
                self._persist(entries)

    def last_hub(self) -> str | None:
        with self._lock:
            return next((key for key, row in self._saved.items() if row.get("last_hub")), None)

    def firmware_status(self, node_id, available=_REFERENCE_FIRMWARE) -> str:
        """Compare locally with the reference node release or a supplied build."""
        with self._lock:
            link = self._seen.get(node_id)
            hello = link.hello if link else None
        if not hello:
            return "unknown"
        if hello.firmware in ("jcmk", "jcmk6g", "piglet"):
            return "foreign"
        if hello.protocol != 1:
            return "older" if hello.protocol < 1 else "newer"
        installed, target = _version(hello.firmware), _version(available)
        if installed is None or target is None:
            return "unknown"
        if installed == target:
            return "current"
        return "older" if installed < target else "newer"

    def saved(self) -> list[ScannerNode]:
        with self._lock:
            nodes = [(self._seen.get(key) or _Link("")).snapshot(key, row)
                     for key, row in self._saved.items()]
            if any(n.is_hub and n.link_state == "ready" for n in nodes):
                return nodes
            for index, node in enumerate(nodes):
                if node.wireless and node.link_state == "lost" and not node.health.last_note:
                    nodes[index] = replace(node, health=replace(node.health, last_note="No hub connected"))
            return nodes

    def found(self) -> list[ScannerNode]:
        with self._lock:
            nodes = [link.snapshot(key, {}) for key, link in self._seen.items() if key not in self._saved]
            return [node for node in nodes if node.link_state not in ("lost", "unplugged")]

    def snapshot(self, *, stats=None) -> list[ScannerNode]:
        """Read optional delivery counters under the same lock as the board identities."""
        with self._lock:
            nodes = self.found() + self.saved()
            if stats is not None:
                now = time.monotonic()
                for node in nodes:
                    if link := self._seen.get(node.id):
                        stats[node.id] = link.stats(now)
            return nodes

    def _persist(self, entries):
        self._patch({"scanners": {"nodes": deepcopy(list(entries.values()))}})
        self._saved = entries
        if self._removal and self._removal.id in entries:
            # Keep only the mark to explain a stale Undo after a save or restore.
            self._removed_row = None

    def save(self, node_id, *, name, ble, led):
        if not isinstance(node_id, str) or not _ID.fullmatch(node_id):
            raise ValueError("Expected a twelve-digit lowercase hex node ID")
        if type(ble) is not bool:
            raise ValueError("Bluetooth must be enabled or disabled")
        with self._lock, settings._WRITE_LOCK:
            self._saved = self._boards(editing=True)
            link = self._seen.get(node_id)
            row = self._saved.get(node_id, {}).copy()
            if not row:
                wireless = bool(link and link.wireless)
                _check_room(self._saved, wireless)
                if wireless:
                    row["wireless"] = True
            row.update(id=node_id, name=_name(name), ble=ble)
            if led is None:
                row.pop("led", None)
            else:
                row["led"] = _light(led, link.hello.board if link and link.hello else "")
            self._persist({**self._saved, node_id: row})

    def set_light(self, node_id, light) -> None:
        with self._lock, settings._WRITE_LOCK:
            entries = self._boards(editing=True)
            if node_id not in entries:
                raise ValueError("That board is no longer saved.")
            link = self._seen.get(node_id)
            board = link.hello.board if link and link.hello else ""
            entries[node_id]["led"] = _light(light, board)
            self._persist(entries)

    def remove(self, node_id):
        with self._lock, settings._WRITE_LOCK:
            self._saved = self._boards(editing=True)
            if node_id in self._saved:
                row = self._saved[node_id]
                removal = Removal(node_id, row["name"], secrets.token_hex(8))
                self._persist({key: value for key, value in self._saved.items() if key != node_id})
                self._removal, self._removed_row = removal, row

    def removal(self) -> Removal | None:
        with self._lock:
            return self._removal if self._removed_row else None

    def removed_row(self, mark: str) -> dict:
        with self._lock:
            if self._removal is None:
                raise Superseded("Nothing to undo.")
            if self._removal.mark != mark:
                raise Superseded("Another board was removed since. Nothing was restored.")
            if self._removed_row is None or self._removal.id in self._saved:
                raise Superseded("That board is saved again. Nothing was restored.")
            return deepcopy(self._removed_row)

    def restore(self, mark: str) -> None:
        with self._lock, settings._WRITE_LOCK:
            self._saved = self._boards(editing=True)
            row = self.removed_row(mark)
            _check_room(self._saved, row.get("wireless", False))
            if self.last_hub():
                row.pop("hub", None)
                row.pop("last_hub", None)
            self._persist({**self._saved, row["id"]: row})

    def count_line(self, port: str, kind: wire.LineKind, origin: str = "") -> None:
        with self._lock:
            if port not in self._ports:
                self._ports[port] = _Link(port)
            link = self._ports[port]
            if origin:
                # A valid report can precede the parser callback for a new child.
                child = (self._child(port, link, origin) if kind == "known"
                         else self._seen.get(origin))
                if child and child.wireless and child.port == port:
                    link = child
            link.delivery.lines[kind] += 1

    def lines(self, port: str) -> dict[str, int]:
        with self._lock:
            link = self._ports.get(port)
            return link.delivery.lines.copy() if link else dict.fromkeys(wire.LINE_KINDS, 0)

    def apply(self, port: str, record: wire.WireRecord | wire.Frame, received_at: float) -> SourceRef | None:
        """Return the sighting origin, including the route for a relayed report."""
        with self._lock:
            if port not in self._ports:
                self._ports[port] = _Link(port)
            link = self._ports[port]
            if isinstance(record, wire.Frame):
                try:
                    record = wire.decode(record)
                except ValueError:
                    child = self._seen.get(record.relay_origin)
                    if child and child.wireless and child.port == port:
                        link = child
                    link.health = replace(link.health, bad_lines=link.health.bad_lines + 1)
                    return None
            if isinstance(record, wire.Hello):
                if link.hello and link.hello.node_id != record.node_id:
                    self.disconnect(port)
                    link = self._ports[port] = _Link(port)
                self._seen[record.node_id] = link
            if isinstance(record, wire.Relayed):
                child = self._child(port, link, record.origin)
                if child is None:
                    return None
                if not child.report(record.record, received_at, parent_state=link.state):
                    return None
                link.activity = time.monotonic()
                return SourceRef("qm_node", record.origin, via=child.via, hops=child.hops, air=True)
            if not link.report(record, received_at):
                return None
            if isinstance(record, wire.Member):
                child = self._child(port, link, record.node_id, lost=record.link == "lost")
                if child:
                    child.delivery.member = record
                    child.delivery.route_heard = None
                    child.activity = time.monotonic()
                    if record.heard_ms is not None:
                        age = record.heard_ms / 1000
                        child.activity -= age
                        child.delivery.route_heard = child.activity
                        previous = child.delivery.last_heard
                        if previous is None or child.activity > previous:
                            child.delivery.last_heard = child.activity
                            child.heard = received_at - age
                    child.state = {"lost": "lost", "new": "connecting", "up": link.state}[record.link]
                    if child.state == "lost":
                        child.forget_plan()
                    child.via = record.via or link.hello.node_id
                    child.hops = record.hops
                    child.rssi = record.rssi if record.rssi is not None and -127 <= record.rssi <= 0 else None
            if link.hello:
                return SourceRef("qm_node", link.hello.node_id)
            return None

    def _child(self, port, parent, key, *, lost=False):
        if not parent.hello:
            return None
        child = self._seen.get(key)
        if child and not child.wireless and child.port:
            return None
        if not child or child.port != port or (child.state == "lost" and not lost):
            child = self._seen[key] = _Link(port, wireless=True, via=parent.hello.node_id)
        return child

    def disconnect(self, port, *, updating=False):
        with self._lock:
            self._ports.pop(port, None)
            for link in self._seen.values():
                if link.port == port:
                    link.delivery.ended = time.monotonic()
                    link.port = ""
                    link.forget_plan()
                    if updating and not link.wireless:
                        link.state = "updating"

    def cancel_all(self):
        pass

    def close(self):
        with self._lock:
            for port in tuple(self._ports):
                self.disconnect(port)


def build(ctx):
    return NodeRegistry(ctx.load_settings, ctx.patch_settings)
