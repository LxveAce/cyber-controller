"""Scanner identity, health and membership snapshots."""

from dataclasses import dataclass

from .codec import (
    Record, boolean, checked, choice, epoch, integer, mapping, note, optional,
    pattern, rssi, sequence, structure, text,
)

_node_id = pattern(r"[a-f0-9]{12}")
_country = pattern(r"[A-Z]{2}|01")
_ack = structure(result=text, detail=note, at=epoch)
_led = structure(kind=text, gpio=optional(integer), active_low=boolean)


@dataclass(frozen=True)
class NodeHealth(Record):
    uptime_ms: int = checked(integer)
    sweeps: int = checked(integer)
    last_sweep_ms: int | None = checked(optional(integer))
    networks: int = checked(integer)
    devices: int = checked(integer)
    board_dropped: int = checked(integer)
    seq_lost: int = checked(integer)
    bad_lines: int = checked(integer)
    late: int = checked(integer)
    plan_version: int | None = checked(optional(integer))
    plan_state: str = checked(pattern(r"none|sent|accepted|rejected:[a-zA-Z0-9_]{1,55}"))
    free_heap: int | None = checked(optional(integer))
    run_state: str = checked(choice("idle", "run"))
    last_note: str = checked(note)
    last_acks: dict = checked(mapping(_ack))


@dataclass(frozen=True)
class ScannerNode(Record):
    id: str = checked(_node_id)
    name: str = checked(lambda v: text(v, 16))
    board: str = checked(choice("c3", "c5", "c5-8mb", "stamp-c5", "c6", "s3", "", "unknown"))
    firmware: str = checked(text)
    protocol: str = checked(text)
    chip: str = checked(text)
    flash_mb: int | None = checked(optional(integer))
    psram_mb: int | None = checked(optional(integer))
    capabilities: tuple[str, ...] = checked(sequence(text))
    country: str = checked(lambda v: "" if v == "" else _country(v))
    saved: bool = checked(boolean)
    ble_enabled: bool = checked(boolean)
    led: dict | None = checked(optional(_led))
    wireless: bool = checked(boolean)
    is_hub: bool = checked(boolean)
    link_state: str = checked(choice(
        "found", "connecting", "ready", "lost", "unplugged", "updating", "unsupported",
    ))
    port: str = checked(text)
    via: str = checked(text)
    hops: int | None = checked(optional(integer))
    link_rssi: int | None = checked(optional(rssi))
    last_heard_at: float | None = checked(optional(epoch))
    role: str = checked(choice("usb", "hub", "air"))
    health: NodeHealth = checked(NodeHealth.from_json)

    @classmethod
    def from_json(cls, d: dict) -> "ScannerNode":
        node = super().from_json(d)
        awaiting_identity = (node.saved and node.last_heard_at is None
                             and node.link_state in ("unplugged", "lost"))
        if not awaiting_identity and (not node.country or node.board in ("", "unknown")):
            raise ValueError("expected a scanner board and country")
        return node


@dataclass(frozen=True)
class NodePlan(Record):
    version: int = checked(integer)
    country: str = checked(_country)
    mask24: int = checked(integer)
    mask5: int = checked(integer)
    active_min_ms: int = checked(integer)
    active_max_ms: int = checked(integer)
    passive_ms: int = checked(integer)
    ble: bool = checked(boolean)
    channels: tuple[int, ...] = checked(sequence(lambda v: integer(v, 1, 233)))


@dataclass(frozen=True)
class HubMember(Record):
    id: str = checked(_node_id)
    state: str = checked(choice("pending", "admitted", "lost", "removed"))
    age_ms: int | None = checked(optional(integer))
    rssi: int | None = checked(optional(rssi))
    via: str = checked(text)
    hops: int | None = checked(optional(integer))
    foreign: bool = checked(boolean)
    requested_at: float | None = checked(optional(epoch))
