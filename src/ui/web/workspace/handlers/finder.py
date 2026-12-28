"""Follow one radio by its signal from the Evidence page. Finder listens to what other parts of
the app report. It starts no radio and sends nothing."""

import logging
import re
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from functools import lru_cache
from typing import Annotated, Literal

from src.core import oui, safety
from src.core.alerts.finder import WORDS, Following, Radio
from src.core.redaction import Known, redact

from ..kit.commands import READ, STOP, Limit, Offer, Panel, Refused, Reply, Shown, Text

log = logging.getLogger(__name__)

finder = Panel("evidence", "finder", "Finder", above="history", note=(
    "Follow a device you own or have permission to test. Finder only listens. It sends nothing."))
PLACE = ("Tools", "Analyze", "Evidence", "Finder")
STEP_DB = 4
SOURCELESS = ("Finder starts no radio. Start Passive survey on this page, start a drive, "
              "or open a scanner node's port.")
VIEWER = ("Only an operator can start or stop a hunt here. STOP ALL ends it for everyone. "
          "Only an operator sees device names and addresses.")
HIDDEN = "(hidden)"
NOT_AN_ADDRESS = "Enter 12 hex digits, such as A4:C1:38:0B:22:7F."
NO_HUNT = "No hunt is running."
ADDRESS = re.compile(r"[0-9a-f]{2}([:-]?)[0-9a-f]{2}(?:\1[0-9a-f]{2}){4}|(?:[0-9a-f]{4}\.){2}[0-9a-f]{4}",
                     re.IGNORECASE)
KINDS = {"wifi": "Wi-Fi", "bluetooth": "Bluetooth"}

Condition = Literal["Running", "Idle", "Off", "Failed"]


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Choice:
    kind: Literal["Wi-Fi", "Bluetooth"]
    address: Annotated[Text, Limit(low=1, high=64)]
    type: Annotated[Literal["public", "random"] | None, Shown(hidden=True)]


@dataclass(frozen=True)
class Meter:
    name: Annotated[str, Shown(empty="No name")]
    address: str
    kind: Annotated[str, Shown(empty="Not heard yet")]
    since: str
    level: Annotated[str | None, Shown(empty="No reading.")]
    smoothed: Annotated[int | None, Shown(unit="dBm", empty="No reading.")]
    last: Annotated[int | None, Shown(label="Last reading", unit="dBm", empty="No reading.")]
    peak: Annotated[int | None, Shown(unit="dBm", empty="No reading.")]
    trend: Annotated[str | None, Shown(empty="Not enough readings yet.")]
    scale: str


@dataclass(frozen=True)
class Near:
    id: str
    address: str
    start: Offer
    name: str
    maker: str
    kind: str
    channel: int | None
    signal: Annotated[int, Shown(unit="dBm")]
    reading: Annotated[int, Shown(unit="s")]
    heard: Annotated[int, Shown(unit="s")]
    source: str


@dataclass(frozen=True)
class Source:
    id: str
    source: str
    meter: str
    state: Annotated[Condition | None, Shown(empty="Not reported")]
    readings: int | None
    rate: Annotated[float | None, Shown(unit="/s")]
    signal: Annotated[int | None, Shown(unit="dBm")]
    heard: Annotated[int | None, Shown(unit="s")]
    reason: str


@dataclass(frozen=True)
class Reading:
    says: Annotated[str, Shown(label="Status")]
    meter: Annotated[Meter | None, Shown(empty="No reading.")]
    nearby: Annotated[list[Near], Shown(label="Heard in the last minute",
                                        empty="Devices heard are listed here while no hunt runs.")]
    sources: list[Source]


def _engine(call):
    field = call.services.field
    found = field.service("finder")
    if found is None:
        raise Refused("unavailable", field.service_error("finder") or "Finder is unavailable.")
    return found


@finder.action("finder.stop", STOP, label="Stop", menu=PLACE, context=("document",),
               roles=("operator",))
def stop(call, request: Empty) -> Empty:
    _engine(call).stop()
    return Empty()


def _hunting(look):
    if look.radio is None:
        raise Refused("missing", NO_HUNT)
    return Empty()


@finder.query("finder.reset", label="Reset peak", menu=PLACE, context=("document",),
              roles=("operator",))
def reset(call, request: Empty) -> Empty:
    return _hunting(_engine(call).mark_reset())


def _scaled(call, step):
    engine = _engine(call)
    engine.trim_scale(step)
    return _hunting(engine.look())


@finder.query("finder.colder", label="Meter colder", menu=PLACE, context=("document",),
              roles=("operator",))
def colder(call, request: Empty) -> Empty:
    return _scaled(call, -STEP_DB)


@finder.query("finder.hotter", label="Meter hotter", menu=PLACE, context=("document",),
              roles=("operator",))
def hotter(call, request: Empty) -> Empty:
    return _scaled(call, STEP_DB)


def _address(text):
    if not ADDRESS.fullmatch(text.strip()):
        raise Refused("invalid", NOT_AN_ADDRESS, field="address")
    digits = re.sub(r"[^0-9A-F]", "", text.upper())
    return ":".join(digits[at:at + 2] for at in range(0, 12, 2))


@finder.query("finder.start", label="Start at address", classify=lambda call, request: ({READ}, set()),
              menu=PLACE, context=("document",), roles=("operator",))
def start(call, request: Choice) -> Empty:
    kind = "wifi" if request.kind == "Wi-Fi" else "bluetooth"
    radio = Radio(kind, request.type or "" if kind == "bluetooth" else "", _address(request.address))
    engine = _engine(call)
    # The dispatcher enters this guard for reviewed commands alone.
    with call.services.field.starting() as ready:
        if not ready:
            raise Refused("unavailable", "The application is closing.")
        if call.stopped():
            raise Refused("conflict", safety.STOPPED_FIRST.format("hunt"))
        try:
            engine.begin(radio)
        except Following as other:
            raise Refused("conflict", f"Finder is following {other.radio.address}. Stop it first.") from None
    return Empty()


@lru_cache(2048)
def _clean(text):
    """A device's name and a receiver's reason are anyone's text. The page asks each second, and
    most of them come again unchanged."""
    return redact(text, Known()).text


def _masked(look):
    """What a viewer gets of a hunt: the readings, and nothing that tells whose device it is."""
    return replace(look, name=look.name and HIDDEN, radio=look.radio and replace(look.radio, address=HIDDEN))


def _utc(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%H:%M:%S UTC")


def _ago(look, stamp):
    return max(0, int(look.as_of - stamp))


def _kind(radio):
    stated = f", {radio.address_type} address" if radio.address_type else ""
    return KINDS.get(radio.kind, "") + stated


def _maker(radio):
    if radio.kind == "bluetooth" and radio.address_type != "public":
        return ""
    return oui.lookup_vendor(radio.address)


def _idle(look):
    said = ["Choose a device to follow."]
    if not look.nearby:
        said.append(f"Nothing heard since {_utc(look.since)}." if look.as_of - look.since < 60
                    else "Nothing heard in the last minute.")
        said.append(SOURCELESS)
    if look.crowded:
        said.append("Only the 500 heard last are listed.")
    if look.unaddressed:
        reports = "report" if look.unaddressed == 1 else "reports"
        said.append(f"{look.unaddressed} {reports} in the last minute gave no address and cannot be followed.")
    return " ".join(said)


def _says(look):
    if look.state == "idle":
        return _idle(look)
    if look.state == "waiting":
        return f"Waiting for a first reading from {look.radio.address}."
    ago = _ago(look, look.heard)
    return {
        "live": (f"Steady. host_ble:default heard the same reading again {ago} s ago." if look.repeated
                 else f"Heard {ago} s ago."),
        "coasting": f"Last heard {ago} s ago. The meter holds its last value.",
        "searching": (f"Not heard for {ago} s. This device changes its address, "
                      "so Finder looks for one like it."),
        "lost": f"Lost. Last heard {ago} s ago. Peak {_dbm(look.peak)} dBm.",
    }[look.state]


def _dbm(value):
    return None if value is None else round(value)


def _meter(look):
    if look.radio is None:
        return None
    held = look.level is not None
    return Meter(
        name=_clean(look.name), address=look.radio.address, kind=_kind(look.radio), since=_utc(look.started),
        level=f"{WORDS[look.level]}, {look.level + 1} of {len(WORDS)}" if held else None,
        smoothed=_dbm(look.smoothed), last=_dbm(look.raw), peak=_dbm(look.peak),
        trend=look.trend.capitalize() if held and look.trend != "--" else None,
        scale=f"{look.trim:+d} dB")


def _near(look):
    return [Near(
        id=near.radio.id, address=near.radio.address,
        start=start.offer(kind=KINDS[near.radio.kind], address=Text(near.radio.address),
                          type=near.radio.address_type or None, label="Start"),
        name=_clean(near.name), maker=_maker(near.radio), kind=_kind(near.radio), channel=near.channel,
        signal=_dbm(near.rssi), reading=_ago(look, near.at), heard=_ago(look, near.heard),
        source=near.source) for near in look.nearby]


def _bluetooth(service):
    status = service.status()
    failed = status["recovery"] in ("manual", "release_unconfirmed")
    state = "Failed" if failed else "Running" if status["running"] else "Idle"
    return {"host_ble:default": (state, status["reason"])}, state, ""


def _wifi(service):
    status = service.status()
    said = {f"host_wifi:{worker['interface']}": (
        ("Failed", worker["error"]) if worker["error"]
        else ("Running", worker["power_reason"] or worker["fallback"])) for worker in status["workers"]}
    return said, "Running" if status["running"] else "Idle", status["reason"]


def _deep(service):
    status = service.status()
    state = {"error": "Failed", "ready": "Running"}.get(status["state"], "Idle")
    said = {}
    for row in status["listeners"]:
        name = f"deepscan:{row['interface']}"
        if row["error"]:
            said[name] = "Failed", row["error"]
        else:
            said[name] = ("Running", "") if row["running"] else (state, status["reason"])
    return said, state, status["reason"]


def _boards(service):
    status = service.status()
    if not status["running"]:
        return {}, "Idle", status["reason"]
    ports = service.connected() if status["ports"] is None else status["ports"]
    return {f"board:{port}": ("Running", status["reason"]) for port in ports}, "Running", status["reason"]


def _nodes(service):
    said = {}
    for link in service.links():
        ready = link["running"] or link["state"] == "ready"
        name = f"qm_node:{link['node_id'] or link['port']}"
        said[name] = ("Running", "") if ready else ("Idle", f"The port is {link['state']}.")
        for board in link["relayed"]:
            # A hub reports its own state only, so a board behind it has none here.
            said.setdefault(f"qm_node:{board}", (None, f"Heard through {link['node_id']}."))
    return said, "Idle", ""


#: By the family a reading's source names: the service that listens, how to read its status and
#: where a person starts it.
PRODUCERS = {
    "host_ble": ("host_ble", _bluetooth, "Start a drive with Host Bluetooth."),
    "host_wifi": ("hostradio", _wifi, "Start a drive with Wi-Fi adapters."),
    "deepscan": ("deepscan", _deep, "Start a drive with Deep scan."),
    "board": ("boards", _boards, "Start Passive survey on this page or start a drive."),
    "qm_node": ("qm_links", _nodes, "Open a scanner node's port in Scanner nodes."),
}


def _asked(field, family):
    """What a producer says of its sources, by name, and what holds for one it does not name."""
    service, ask, where = PRODUCERS[family]
    try:
        found = field.loaded_service(service)
        said, state, reason = ask(found) if found is not None else ({}, "Off", "")
    except Exception:  # one unreadable status must not hide the other sources
        # The page asks each second, so the row says it and the log does not repeat it.
        log.debug("The status of %s could not be read", service, exc_info=True)
        return {}, ("Failed", "Status could not be read.")
    if said:
        state, reason = "Idle", ""
    known = {name: (state, _clean(why or "") or (where if state in ("Idle", "Off") else ""))
             for name, (state, why) in said.items()}
    return known, (state, _clean(reason or "") or (where if state in ("Idle", "Off") else ""))


def _sources(field, look):
    read = {source.name: source for source in look.sources}
    rows = {}
    for family in PRODUCERS:
        said, other = _asked(field, family)
        heard = {name: other for name in read if name.partition(":")[0] == family and name not in said}
        rows.update(said | heard or {family: other})
    rows.update({name: (None, "") for name in read if name not in rows})
    result = []
    for name, (state, reason) in rows.items():
        source = read.get(name)
        result.append(Source(
            id=name, source=name, meter="Leading" if source and source.leads else "", state=state,
            readings=source and source.total, rate=source and round(source.rate, 1),
            signal=source and _dbm(source.rssi), heard=source and _ago(look, source.heard), reason=reason))
    return result


@finder.query("finder.read", label="Refresh", load="open", menu=PLACE, context=("document",))
def read(call, request: Empty) -> Reply[Reading]:
    look = _engine(call).look()
    operator = call.access.role == "operator"
    if not operator:
        look = _masked(look)
    says = _says(look) if operator else f"{_says(look)} {VIEWER}"
    return Reply(Reading(says=says, meter=_meter(look), nearby=_near(look) if operator and look.radio is None else [],
                         sources=_sources(call.services.field, look)), again=1, expires=5)
