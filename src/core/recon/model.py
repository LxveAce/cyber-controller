from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from datetime import datetime, timezone
from functools import lru_cache
from types import UnionType
from typing import get_args, get_origin, get_type_hints

SCAN_ID_RE = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{4}")
MAX_SCRIPT_DEPTH = 32
MAX_SCRIPT_CONTAINERS = 65


@dataclass
class Address:
    addr: str = ""
    type: str = ""
    vendor: str = ""


@dataclass
class Hostname:
    name: str = ""
    type: str = ""


@dataclass
class Script:
    id: str = ""
    output: str = ""
    data: dict[str, object] | list[object] | None = None


@dataclass
class Service:
    name: str = ""
    product: str = ""
    version: str = ""
    extrainfo: str = ""
    ostype: str = ""
    hostname: str = ""
    devicetype: str = ""
    tunnel: str = ""
    method: str = ""
    conf: int | None = None
    cpe: list[str] = field(default_factory=list)


@dataclass
class Port:
    protocol: str = ""
    port: int | None = None
    state: str = ""
    reason: str = ""
    reason_ttl: int | None = None
    service: Service | None = None
    scripts: list[Script] = field(default_factory=list)


@dataclass
class ExtraPorts:
    state: str = ""
    count: int | None = None
    reasons: list[dict[str, str | int | None]] = field(default_factory=list)


@dataclass
class OsClass:
    type: str = ""
    vendor: str = ""
    family: str = ""
    gen: str = ""
    accuracy: int | None = None
    cpe: list[str] = field(default_factory=list)


@dataclass
class OsMatch:
    name: str = ""
    accuracy: int | None = None
    classes: list[OsClass] = field(default_factory=list)


@dataclass
class Hop:
    ttl: int | None = None
    addr: str = ""
    rtt_ms: float | None = None
    host: str = ""


@dataclass
class Trace:
    proto: str = ""
    port: int | None = None
    hops: list[Hop] = field(default_factory=list)


@dataclass
class Host:
    status: str = "unknown"
    reason: str = ""
    addresses: list[Address] = field(default_factory=list)
    hostnames: list[Hostname] = field(default_factory=list)
    ports: list[Port] = field(default_factory=list)
    extraports: list[ExtraPorts] = field(default_factory=list)
    os_matches: list[OsMatch] = field(default_factory=list)
    os_fingerprint: str = ""
    uptime_s: int | None = None
    last_boot: str = ""
    distance: int | None = None
    trace: Trace | None = None
    scripts: list[Script] = field(default_factory=list)
    started_at: int | None = None
    ended_at: int | None = None

    @property
    def key(self) -> str:
        for address in self.addresses:
            if address.type in {"ipv4", "ipv6"}:
                return address.addr
        for address in self.addresses:
            if address.type == "mac":
                return address.addr
        return self.hostnames[0].name if self.hostnames else ""


@dataclass
class Scan:
    id: str = ""
    engine: str = "import"
    label: str = ""
    command: str = ""
    targets: list[str] = field(default_factory=list)
    state: str = "running"
    started_at: str | None = None
    finished_at: str | None = None
    elapsed_s: float | None = None
    scanner: str = ""
    message: str = ""
    hosts_up: int | None = None
    hosts_down: int | None = None
    hosts_total: int | None = None
    warnings: list[str] = field(default_factory=list)
    pre_scripts: list[Script] = field(default_factory=list)
    post_scripts: list[Script] = field(default_factory=list)
    hosts: list[Host] = field(default_factory=list)
    #: False for a scan that ended and whose result could not be written: the app holds it in
    #: memory, and *problem* says why.
    saved: bool = True
    problem: str = ""


def new_scan_id(now: datetime, rand: bytes) -> str:
    if len(rand) < 2:
        raise ValueError("A scan ID needs at least two random bytes.")
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc).strftime("%Y%m%d-%H%M%S-") + rand[:2].hex()


def scan_to_json(scan: Scan) -> dict:
    return {"format": 1, **asdict(scan)}


@lru_cache
def _field_types(cls: type) -> dict:
    return get_type_hints(cls)


def _validate_script_data(value):
    # This bounds stored containers, not the original XML nesting lost in conversion.
    pending = [(value, 1)]
    while pending:
        item, depth = pending.pop()
        if isinstance(item, (dict, list)):
            if depth > MAX_SCRIPT_CONTAINERS:
                raise ValueError(
                    f"Saved script data is nested deeper than {MAX_SCRIPT_CONTAINERS} containers.",
                )
            children = item.values() if isinstance(item, dict) else item
            pending.extend((child, depth + 1) for child in children)


def _decode(annotation, value):
    origin = get_origin(annotation)
    if origin is UnionType:
        for choice in get_args(annotation):
            try:
                return _decode(choice, value)
            except ValueError:
                pass
    elif is_dataclass(annotation) and isinstance(value, dict):
        if annotation is Script:
            _validate_script_data(value.get("data"))
        return annotation(**{
            item.name: _decode(_field_types(annotation)[item.name], value[item.name])
            for item in fields(annotation) if item.name in value
        })
    elif origin is list and isinstance(value, list):
        return [_decode(get_args(annotation)[0], item) for item in value]
    elif origin is dict and isinstance(value, dict):
        key_type, item_type = get_args(annotation)
        return {_decode(key_type, key): _decode(item_type, item) for key, item in value.items()}
    elif annotation is float and type(value) in {float, int}:
        try:
            number = float(value)
        except OverflowError as error:
            raise ValueError("The saved scan contains a number outside its range.") from error
        if math.isfinite(number):
            return number
    elif annotation in {str, int, bool, type(None)} and type(value) is annotation:
        return value
    elif annotation is object:
        if value is None or type(value) in {str, int, bool}:
            return value
        if isinstance(value, float) and math.isfinite(value):
            return value
        if isinstance(value, list):
            return [_decode(object, item) for item in value]
        if isinstance(value, dict):
            return {_decode(str, key): _decode(object, item) for key, item in value.items()}
    raise ValueError("The saved scan contains a field with the wrong type.")


def scan_from_json(data) -> Scan:
    if not isinstance(data, dict):
        raise ValueError("The saved scan must be a JSON object.")
    if type(data.get("format")) is not int or data["format"] != 1:
        raise ValueError("This saved scan format is not supported.")
    return _decode(Scan, data)
