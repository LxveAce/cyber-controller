"""Read Meshtastic status from CrossCommHub.mesh_snapshot without opening, probing or writing a
connection. The hub supplies a backend and connection state for each connected, identified
board.

Show readings only for a bound, admitted node with ready configuration. The hub must confirm its
own config request. A managed owner uses its bootstrap rules. Otherwise return available=false
with a reason and message. This alone cannot establish that the board was unplugged.

Match the validated integer num to my_node_num. Never substitute a neighbour or a value that
merely compares equal. Report identity, power (101 means external power), region, preset and
counts of known and directly heard neighbours. Use the app's clock for freshness. The node has
no signal reading for itself and its own clock reads zero without network time.

Status omits neighbour identities and channels. Only nodes_for lists nodes and active channels,
and only when available. Strip positions before mapping. Never return position, altitude, keys
or raw snapshots.
"""
from __future__ import annotations

import math
from typing import Any, Callable, Dict, Optional, Tuple

from src.core.mesh_metrics import node_to_readings
from src.core.metrics import ReadingKind
from src.protocols.meshtastic_proto import node_id_str
from src.protocols.meshtastic_ref import (
    hardware_model_name,
    modem_preset_name,
    region_name,
    role_name,
)


# Even a known field can hold a list or a non-finite number. Keep malformed values
# out of the mapper and the response, including booleans in numeric fields.

def _finite_number(value: Any, *, minimum: Optional[float] = None, maximum: Optional[float] = None) -> Optional[float]:
    if type(value) not in (int, float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    if not math.isfinite(number):
        return None
    if minimum is not None and number < minimum:
        return None
    if maximum is not None and number > maximum:
        return None
    return number


def _whole_number(value: Any, *, minimum: int = 0, maximum: int = 0xFFFFFFFF) -> Optional[int]:
    number = _finite_number(value, minimum=minimum, maximum=maximum)
    return int(number) if number is not None and number.is_integer() else None


def _bounded_text(value: Any, *, limit: int = 256) -> Optional[str]:
    return value if type(value) is str and len(value) <= limit else None


def _epoch(value: Any) -> Optional[int]:
    """A finite epoch second as an int (floored); non-finite / bool / non-number -> None.
    Used for the app's last word from the node and the request time. Never raises."""
    number = _finite_number(value, minimum=0, maximum=0xFFFFFFFFFF)
    return int(number) if number is not None else None


def _node_id(value: Any) -> Optional[int]:
    """Accept only unsigned 32-bit ints, otherwise None. Validate both owner and row ids before
    comparing them. A bool or even an integral float could compare equal to an unrelated integer
    id and select the wrong row.
    """
    return value if type(value) is int and 0 <= value <= 0xFFFFFFFF else None

# Leave coordinates out so bad GPS data can't break a status read. MeshNode snapshots
# contain raw fields only. Use the reported name and look up hardware by model code.


class _AttrNode:
    """Give node_to_readings only the selected fields. Missing attributes return None."""

    __slots__ = ("_d",)

    def __init__(self, projected: Dict[str, Any]) -> None:
        self._d = projected

    def __getattr__(self, name: str) -> Any:
        return self._d.get(name)


def _project_node(row: Dict[str, Any]) -> Dict[str, Any]:
    """Keep only allowed fields and omit location. Accept bounded text and finite numbers in range.
    Treat malformed readings, including containers and booleans in numeric fields, as unknown
    without stringifying them.
    """
    out: Dict[str, Any] = {}
    out["num"] = _whole_number(row.get("num"))
    for key in ("node_id", "long_name", "short_name"):
        text = _bounded_text(row.get(key))
        if text is not None:
            out[key] = text
    out["battery"] = _whole_number(row.get("battery"), minimum=0, maximum=101)     # 0..100 %, 101 = external
    out["voltage"] = _finite_number(row.get("voltage"), minimum=0, maximum=100)
    out["hops_away"] = _whole_number(row.get("hops_away"), minimum=0, maximum=255)
    out["via_mqtt"] = row.get("via_mqtt") if type(row.get("via_mqtt")) is bool else False
    return out


_STILL_SENDING = "The node is still sending its settings and its node list."
_CONNECT_AGAIN = "Disconnect the node and connect it again."

_MESSAGES = {
    "no-mesh-node": "No Meshtastic node is connected and identified.",
    "port-required": "More than one Meshtastic node is connected. Choose one.",
    "not-a-mesh-port": "That port has no Meshtastic node the app has identified.",
    "provider-error": "The app could not read the node's state.",
    "transport-uncertain": "The connection to the node is not open.",
    "transport-retired": "The connection to the node has closed.",
    "owner-not-admitted": _STILL_SENDING,
    "inventory-not-ready": _STILL_SENDING,
    "resync-required": "The app lost part of what the node sent. " + _CONNECT_AGAIN,
    "settings-not-read": ("The app could not read the node's settings and its node list. "
                          + _CONNECT_AGAIN),
}


def _unavailable(reason: str, now: Any, transport: str = "unknown") -> Dict[str, Any]:
    return {"available": False, "reason": reason, "message": _MESSAGES[reason],
            "transport": transport, "read_at_epoch": _epoch(now)}


def _transport(td: Any) -> Tuple[str, bool]:
    """Return (summary, healthy) for _managed_status. A bound transport is healthy only without
    retirement, pending cleanup or input loss.
    """
    if not isinstance(td, dict):
        return ("unknown", False)
    if bool(td.get("input_lost")):
        return ("input-lost", False)
    if bool(td.get("retired")):
        return ("retired", False)
    if bool(td.get("cleanup_pending")):
        return ("cleanup-pending", False)
    if not bool(td.get("bound")):
        return ("unbound", False)
    return ("bound", True)


def _freshness(last_word: Optional[int], now: Optional[int]) -> Dict[str, Any]:
    """How long ago the app last heard from the node, all by the app's clock. The node's own
    last-heard is its clock, 0 when it has no time from the network, and is not read. Nothing
    heard yet, or a word after the read (a clock set back), is an unknown age, never 0."""
    known = last_word is not None and now is not None and last_word <= now
    return {"last_word_epoch": last_word, "age_s": now - last_word if known else "unknown",
            "read_at_epoch": now}


def _port_of(hub: Any, port: Optional[str], now: Any) -> Tuple[Optional[str], Optional[Dict]]:
    """The Meshtastic port asked for, or the only one, and ``None``; or ``None`` and the answer
    that says why there is none to show."""
    ports = hub.mesh_ports() if hub is not None else []
    if port is None:
        if not ports:
            return None, _unavailable("no-mesh-node", now)
        if len(ports) > 1:
            return None, {**_unavailable("port-required", now), "ports": ports}
        return ports[0], None
    if port not in ports:
        return None, _unavailable("not-a-mesh-port", now)
    return port, None


def status_for(hub: Any, port: Optional[str], *, now: Any) -> Dict[str, Any]:
    """Return status with the selected port. If omitted, use the only live Meshtastic port,
    report that none exist or list the choices. Never echo a port without a live node. The
    app may have no hub.
    """
    port, unavailable = _port_of(hub, port, now)
    if unavailable is not None:
        return unavailable
    return {**build_status(lambda: hub.mesh_snapshot(port), now=now), "port": port}


NODE_NOTES = (
    "snr_db is the signal of the last packet the node heard from that node, on its last hop.",
    "last_heard_epoch is by the node's own clock, and is none when the node has no time.",
)
_CHANNEL_ROLES = {1: "PRIMARY", 2: "SECONDARY"}


def nodes_for(hub: Any, port: Optional[str], *, now: Any) -> Dict[str, Any]:
    """The nodes and the active channels that the node on *port* told the app of, its own row
    among them. The port is chosen as for :func:`status_for`, and a node whose status is not
    available gives that status, with no list. No position, no altitude and no key."""
    port, unavailable = _port_of(hub, port, now)
    if unavailable is not None:
        return unavailable
    snap = hub.mesh_snapshot(port)
    status = build_status(lambda: snap, now=now)
    if not status["available"]:
        return {**status, "port": port}
    return {"available": True, "port": port, "my_node_num": snap["my_node_num"],
            "nodes": [_node(row) for row in snap["nodes"]],
            "channels": [{"index": row["index"], "name": _bounded_text(row["name"]),
                          "role": _CHANNEL_ROLES[row["role"]]}
                         for row in snap["channels"] if row["role"] in _CHANNEL_ROLES],
            "notes": list(NODE_NOTES)}


def _node(row: Dict[str, Any]) -> Dict[str, Any]:
    """A node as the list gives it. What the node's radio sent is held to what the status holds
    it to: a number that is finite and in its range, a name of bounded length, or none."""
    hw_model, role = row["hw_model"], row["role"]
    return {"num": row["num"], "node_id": _bounded_text(row["node_id"]),
            "long_name": _bounded_text(row["long_name"]),
            "short_name": _bounded_text(row["short_name"]),
            "hardware": None if hw_model is None else hardware_model_name(hw_model),
            "role": None if role is None else role_name(role),
            "hops_away": _whole_number(row["hops_away"], maximum=255),
            "via_mqtt": row["via_mqtt"], "snr_db": _finite_number(row["snr"]),
            "last_heard_epoch": _whole_number(row["last_heard"]) or None,
            "battery": _battery(_readings(row).get(ReadingKind.BATTERY)),
            "is_local": row["is_local"]}


def _readings(row: Dict[str, Any]) -> Dict[Any, Any]:
    """The readings of a row, by kind, from its allowed fields only."""
    return {r.kind: r for r in node_to_readings(_AttrNode(_project_node(row)))}


def build_status(provider: Callable[[], Any], *, now: Any) -> Dict[str, Any]:
    """Read a snapshot without raising. Report telemetry only for an admitted, config-ready owner
    on a healthy transport. Otherwise return available=false.
    """
    try:
        snap = provider()
    except Exception:  # noqa: BLE001 — a provider fault is an unavailable observation, not a handler crash
        return _unavailable("provider-error", now)
    if not isinstance(snap, dict):
        return _unavailable("provider-error", now)

    # Include transport status even if the readings are unavailable.
    transport, transport_healthy = _transport(snap.get("transport_status"))
    cfg = snap.get("config_status")
    if not isinstance(cfg, dict):
        cfg = {}
    # Lost input takes priority because the backend needs a new connection.
    # Check transport before reporting a failed settings read, which won't retry itself.
    if cfg.get("resync_required"):
        return _unavailable("resync-required", now, transport)
    if bool(snap.get("retired")):
        return _unavailable("transport-retired", now, transport)
    if not transport_healthy:
        return _unavailable("transport-uncertain", now, transport)
    if cfg.get("state") == "sync_failed":
        return _unavailable("settings-not-read", now, transport)
    # Check both IDs before comparing them. True and 1.0 would both match node 1.
    # Never substitute a neighbor for a missing owner.
    my_num = _node_id(snap.get("my_node_num"))
    if my_num is None:
        return _unavailable("owner-not-admitted", now, transport)
    nodes = snap.get("nodes")
    rows = nodes if isinstance(nodes, list) else []
    owner_row = next((r for r in rows if isinstance(r, dict) and _node_id(r.get("num")) == my_num), None)
    if owner_row is None:
        return _unavailable("owner-not-admitted", now, transport)
    # For a standalone hub, confirming its own config request admits the node.
    if "bootstrap_status" in snap:
        boot = snap["bootstrap_status"]
        admitted = isinstance(boot, dict) and bool(boot.get("publication_admitted"))
    else:
        admitted = cfg.get("inventory_confirmed") is True
    if not admitted:
        return _unavailable("owner-not-admitted", now, transport)
    config_ready = (bool(snap.get("config_complete")) and cfg.get("state") == "ready"
                    and not cfg.get("inventory_stale"))
    if not config_ready:
        return _unavailable("inventory-not-ready", now, transport)

    try:
        readings = _readings(owner_row)
    except Exception:  # noqa: BLE001 — a malformed selected value is unavailable, never a crash
        return _unavailable("provider-error", now, transport)

    return {
        "available": True,
        "identity": _identity(readings.get(ReadingKind.DEVICE_INFO), my_num, owner_row),
        "battery": _battery(readings.get(ReadingKind.BATTERY)),
        "mesh": _mesh(rows, my_num),
        "radio": _radio(snap.get("lora_config")),
        "freshness": _freshness(_epoch(snap.get("last_word_epoch")), _epoch(now)),
        "readiness": {"config_complete": True, "publication_admitted": True, "transport": transport},
    }


def _identity(reading: Any, my_num: int, owner_row: Dict[str, Any]) -> Dict[str, Any]:
    hw_model = _whole_number(owner_row.get("hw_model"))
    named = {"node_id": node_id_str(my_num),
             "hardware": None if hw_model is None else hardware_model_name(hw_model)}
    if reading is None:
        return {"num": my_num, "name": str(my_num), **named}
    extra = reading.extra if isinstance(reading.extra, dict) else {}
    return {"num": extra.get("num", my_num), "name": str(reading.label or reading.value or my_num),
            **named}


def _mesh(rows: list, my_num: int) -> Dict[str, int]:
    """How many other nodes the node knows, and how many of them it heard itself: no hop
    between, and not over the internet. Counts only, never which nodes."""
    others = [r for r in rows
              if isinstance(r, dict) and _node_id(r.get("num")) not in (None, my_num)]
    direct = [r for r in others if _whole_number(r.get("hops_away"), maximum=255) == 0
              and r.get("via_mqtt") is not True]
    return {"nodes_known": len(others), "heard_directly": len(direct)}


def _radio(lora: Any) -> Dict[str, Any]:
    """The node's region and modem preset by name, and ``custom`` when it runs modem settings
    of its own in place of a preset, which then has no name. All ``None`` when the node sent
    no LoRa settings."""
    if not isinstance(lora, dict):
        return {"region": None, "preset": None, "custom": None}
    region, preset = _whole_number(lora.get("region")), _whole_number(lora.get("modem_preset"))
    uses_preset = lora.get("use_preset") is True
    return {"region": None if region is None else region_name(region),
            "preset": None if preset is None or not uses_preset else modem_preset_name(preset),
            "custom": not uses_preset}


def _battery(reading: Any) -> Dict[str, Any]:
    if reading is None:
        return {"state": "unknown", "percent": None, "voltage": None}
    extra = reading.extra if isinstance(reading.extra, dict) else {}
    voltage = extra.get("voltage")
    if reading.value == "external":
        return {"state": "external", "percent": None, "voltage": voltage}
    return {"state": "percent", "percent": reading.value, "voltage": voltage}
