"""Local scanner board connections and delivery diagnostics."""

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated

from flask import current_app

from src.ui.web.scanners_api import firmware

from ..kit.commands import WRITES, Key, Need, Offer, Panel, Refused, Reply, Shown

boards = Panel("scanner-nodes", "boards", "Boards and ports", above="node-stats")
MENU = ("Tools", "Devices", "Scanner nodes")
LOCAL = (Need("local", "Local access required."),)
BOARD = re.compile("[0-9a-f]{12}")
HIDDEN = Shown(hidden=True)
UNAVAILABLE = "Scanner service unavailable."
WAITING = ("save", "remove", "light", "identify", "stop", "restart", "make", "admit", "pair",
           "close-pairing", "check", "unpair", "forget", "folder")
BLOCKED = "Not available in this build. No installed handler."
KINDS = {
    "text": "Other text, such as a board's start messages.",
    "damaged": "A bad cable, a wrong speed or a cut line.",
    "unknown": "Newer firmware than this app.",
    "unusable": "Firmware that writes this line another way.",
    "known": "Read.",
}
EXTRA = {
    "late": ("Late", "Arrived too late to use."),
    "invalid_signal": ("No signal", "Signal strength outside the valid range."),
    "invalid_time": ("Invalid time", "The board reported an unusable time."),
    "replays": ("Replays", "Already received."),
    "held_back": ("Held back", "Received before the board was ready."),
}
UNKNOWN = "Not known"
NOT_REPORTED = Shown(empty="Not reported")


@dataclass(frozen=True)
class ListBoards:
    board: Annotated[Key | None, BOARD, HIDDEN]


@dataclass(frozen=True)
class Port:
    port: Annotated[Key, re.compile("[ -~]{1,200}"), HIDDEN]


@dataclass(frozen=True)
class Status:
    status: str


@dataclass(frozen=True)
class PortRow:
    id: str
    port: str
    act: Annotated[Offer, Shown(label="Action")]
    state: str
    usb: Annotated[str, Shown(label="USB")]
    board: str
    opened: str
    last_heard: str
    rejected: int
    other_text: int


@dataclass(frozen=True)
class BoardRow:
    id: str
    name: str
    details: Offer
    board_id: Annotated[str, Shown(label="Board ID")]
    group: str
    link: str
    port_or_hub: str
    model: str
    firmware: str
    last_heard: str
    sightings: int
    rejected: int
    lost: int


@dataclass(frozen=True)
class Line:
    id: str
    kind: str
    count: int
    meaning: str


@dataclass(frozen=True)
class Waiting:
    id: str
    control: Offer


@dataclass(frozen=True)
class Detail:
    model: str
    chip: str
    flash: Annotated[int | None, Shown(unit="MB", empty=UNKNOWN)]
    psram: Annotated[int | None, Shown(label="PSRAM", unit="MB", empty=UNKNOWN)]
    firmware: str
    firmware_state: str
    country: str
    assigned_channels: str
    sweeps: Annotated[int | None, NOT_REPORTED]
    networks: Annotated[int | None, NOT_REPORTED]
    devices: Annotated[int | None, NOT_REPORTED]
    free_memory: Annotated[int | None, Shown(unit="bytes", empty="Not reported")]
    last_note: str
    lines: list[Line]
    waiting: Annotated[list[Waiting], Shown(label=BLOCKED, empty="")]


@dataclass(frozen=True)
class ClosedLink:
    id: str
    port: str
    board: str
    when: str
    reason: str


@dataclass(frozen=True)
class Fleet:
    says: Annotated[str, Shown(label="Status")]
    ports: Annotated[list[PortRow], Shown(empty="No scanner board found. Connect one by USB. "
                                           "It is listed here in a few seconds. "
                                           "A new board needs scanner firmware first.")]
    firmware: Annotated[str | None, Shown(view="scanner-firmware", label="", empty="")]
    others: Annotated[str | None, Shown(label="Other ports", empty="")]
    boards: list[BoardRow]
    detail: Annotated[Detail | None, Shown(label="Details", empty="Press Details in a row.")]
    closed: Annotated[list[ClosedLink], Shown(label="Closed links")]


def _service(call, name):
    field = call.services.field
    service = field.service(name)
    if service is None:
        raise Refused("unavailable", field.service_error(name) or UNAVAILABLE)
    return service


def _when(at):
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC") if at else "—"


def _rejected(lines):
    return sum(lines.get(key, 0) for key in ("damaged", "unusable", "unknown"))


def _port_row(registry, port, candidate, link):
    state = "Port in use." if candidate.get("in_use") else "Closed"
    if link:
        state = ("Not released. Press Close again." if link["state"] == "closing"
                 else link["state"].capitalize())
    usb = {"native": "Board's own USB", "bridge": "Serial adapter"}.get(candidate.get("usb"), UNKNOWN)
    counts = registry.lines(port)
    return PortRow(port, port, (close_port if link else open_port).offer(port=port), state,
                   usb, link.get("node_id") or "—", _when(link.get("opened_at")),
                   _when(link.get("last_heard_at")), _rejected(counts), counts["text"])


def _board_row(node, selected, stats):
    group = "Found" if not node.saved else "Saved" if node.port else "Offline"
    link = "Not supported" if node.link_state == "unsupported" else node.link_state.capitalize()
    return BoardRow(node.id, node.name,
                    listing.select(board=node.id, label="Details", current=node.id == selected),
                    node.id, group, link, node.via or node.port or "—", node.board or UNKNOWN,
                    node.firmware or UNKNOWN, _when(node.last_heard_at), stats.get("sightings", 0),
                    _rejected(stats.get("lines", {})), node.health.seq_lost)


def _channels(call, key):
    field = call.services.field
    try:
        run = field.loaded_service("scanners")
    except RuntimeError as error:
        raise Refused("unavailable", field.service_error("scanners") or UNAVAILABLE) from error
    if not run or not run.running():
        return "Not assigned. No scan is running."
    channels = run.channels(key)
    return ", ".join(map(str, channels)) if channels else "Not assigned in this scan."


def _detail(call, registry, node, stats, link, operator):
    version = registry.firmware_status(node.id, firmware.offered()["version"])
    state = {"foreign": "Other firmware", "unknown": UNKNOWN}.get(version, version.capitalize())
    counts = stats.get("lines", {})
    lines = [Line(key, key.capitalize(), counts.get(key, 0), words) for key, words in KINDS.items()]
    for key, (name, meaning) in EXTRA.items():
        count = link.get(key, 0) if key == "held_back" and not node.wireless else stats.get(key, 0)
        lines.append(Line(key, name, count, meaning))
    health = node.health
    reported = health.last_sweep_ms is not None
    waiting = [Waiting(key, Offer("scanners." + key, {}, blocked=BLOCKED))
               for key in WAITING] if operator else []
    return Detail(node.board or UNKNOWN, node.chip or UNKNOWN, node.flash_mb, node.psram_mb,
                  node.firmware or UNKNOWN, state, node.country or UNKNOWN, _channels(call, node.id),
                  health.sweeps if reported else None, health.networks if reported else None,
                  health.devices if reported else None, health.free_heap, health.last_note or "—",
                  lines, waiting)


@boards.query("scanners.list", label="Refresh", load="open", context=("document",),
              menu=("View", "Devices", "Scanner nodes"))
def listing(call, request: ListBoards) -> Reply[Fleet]:
    registry = _service(call, "node_registry")
    links = _service(call, "qm_links")
    candidates = {row["port"]: row for row in links.candidates()}
    opened = {row["port"]: row for row in links.links()}
    ports = [_port_row(registry, port, candidates.get(port, {}), opened.get(port, {}))
             for port in dict.fromkeys((*candidates, *opened))]
    others = sum(device.port not in candidates and device.port not in opened
                 for device in call.services.field.device_manager.list_devices())
    stats = {}
    nodes = registry.snapshot(stats=stats)
    rows = [_board_row(node, request.board, stats.get(node.id, {})) for node in nodes]
    ready = sum(node.link_state == "ready" for node in nodes)
    says = f"{len(opened)} of {len(ports)} ports open. {ready} of {len(rows)} boards ready."
    operator = call.access.role == "operator"
    if not operator:
        says += " Only an operator can open or change a board."
    detail = None
    if request.board:
        node = next((n for n in nodes if n.id == request.board), None)
        if node is None:
            says += " That board is no longer listed."
        else:
            detail = _detail(call, registry, node, stats.get(node.id, {}), opened.get(node.port, {}),
                             operator)
    closed = [ClosedLink(f"{c['port']}-{c['at']}", c["port"], c["node_id"] or "—",
                         _when(c["at"]), c["reason"]) for c in reversed(links.closings())]
    return Reply(Fleet(says, ports, None if ports else "/work/devices/firmware?pane=jobs",
                       (f"{others} more ports are not listed: named another firmware, or on a USB "
                        "adapter no scanner board uses. See Devices.") if others else None,
                       rows, detail, closed), again=2, expires=6)


def _check_open(call, request):
    links = _service(call, "qm_links")
    if not any(c["port"] == request.port for c in links.candidates()):
        raise Refused("missing", f"{request.port} is no longer connected.")
    return {WRITES}, set()


def _open_review(call, request):
    return (f"Opens {request.port} and sends one line that asks who is there. "
            "A USB name does not prove that this is a scanner node.")


@boards.action("scanners.open", WRITES, label="Open", context=("document",), menu=MENU,
               needs=LOCAL, classify=_check_open, review=_open_review)
def open_port(call, request: Port) -> Status:
    port = str(request.port)
    with call.services.field.starting() as ready:
        if not ready:
            raise Refused("closed", "The application is closing.")
        hub = current_app.config.get("cc_hub")
        if not hub or not getattr(hub, "_busy", None):
            raise Refused("unavailable", UNAVAILABLE)
        if hub._busy(port):
            raise Refused("conflict", f"Port {port} is busy with a flash operation or another job.")
        _service(call, "node_registry")
        _service(call, "qm_hub")
        answer = _service(call, "qm_links").open_port(port, "scanners")
    if not answer["ok"]:
        raise Refused("conflict", answer["reason"])
    return Status(f"Opened {port}.")


def _link(call, request):
    for link in _service(call, "qm_links").links():
        if link["port"] == request.port:
            return link
    raise Refused("missing", f"{request.port} is no longer connected.")


def _check_close(call, request):
    _link(call, request)
    return {WRITES}, set()


def _close_review(call, request):
    words = f"Closes {request.port}."
    if _link(call, request)["running"]:
        words += " A scan is running on this board. Its reports stop. The scan itself goes on."
    return words


@boards.action("scanners.close", WRITES, label="Close", context=("document",), menu=MENU,
               needs=LOCAL, classify=_check_close, review=_close_review)
def close_port(call, request: Port) -> Status:
    answer = _service(call, "qm_links").close_port(str(request.port))
    if not answer["ok"]:
        raise Refused("conflict", answer["reason"])
    return Status(f"Closed {request.port}.")
