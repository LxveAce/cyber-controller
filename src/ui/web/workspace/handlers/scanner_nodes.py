"""Local scanner board connections and delivery diagnostics."""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated

from flask import current_app

from src.core.qmnode import controls, registry
from src.core.qmnode.link import NO_ROUTE
from src.ui.web.scanners_api import firmware

from ..kit.commands import (
    ERASES,
    STOP,
    TX,
    WRITES,
    Key,
    Limit,
    Need,
    Offer,
    Panel,
    Refused,
    Reply,
    Secret,
    Shown,
    Subject,
    Text,
    Uncertain,
)
from ..kit.dispatch import fixed_view

boards = Panel("scanner-nodes", "boards", "Boards and ports", above="node-stats")
files = Panel("scanner-nodes", "scanner-files", "Check scanner firmware", above="node-stats",
              note="Check a local folder against the expected builds. This does not install firmware "
              "or verify what is on a board. First installation in Firmware jobs erases settings.")
MENU = ("Tools", "Devices", "Scanner nodes")
RUN = ("Run", "Devices", "Scanner nodes")
LOCAL = (Need("local", "Local access required."),)
BOARD = re.compile("[0-9a-f]{12}")
HIDDEN = Shown(hidden=True)
UNAVAILABLE = "Scanner service unavailable."
NOT_READY = "Wait for the board to be ready."
WIRED_STOP = "Connect the board by USB to stop it. A hub cannot relay Stop."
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
    pick: Annotated[Offer, HIDDEN]


@dataclass(frozen=True)
class Line:
    id: str
    kind: str
    count: int
    meaning: str


@dataclass(frozen=True)
class LightRow:
    id: str
    light: Offer
    setting: str


@dataclass(frozen=True)
class Detail:
    board: str
    identify: Annotated[Offer | None, Shown(empty="")]
    stop: Annotated[Offer | None, Shown(empty="")]
    restart: Annotated[Offer | None, Shown(empty="")]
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
    lights: list[LightRow]
    bluetooth: Offer
    remove: Annotated[Offer | None, Shown(empty="Not saved.")]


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
    removed: Annotated[str | None, Shown(empty="")]
    undo: Annotated[Offer | None, Shown(empty="")]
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
                    _rejected(stats.get("lines", {})), node.health.seq_lost,
                    save.select(id=node.id, label=f"{node.name} ({node.id})"))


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
    blocked = "" if node.link_state == "ready" else NOT_READY
    return Detail(node.id,
                  identify.offer(id=node.id, blocked=blocked) if operator else None,
                  stop.offer(id=node.id, blocked=WIRED_STOP if node.via else blocked) if operator else None,
                  restart.offer(id=node.id, blocked=blocked) if operator else None,
                  node.board or UNKNOWN, node.chip or UNKNOWN, node.flash_mb, node.psram_mb,
                  node.firmware or UNKNOWN, state, node.country or UNKNOWN, _channels(call, node.id),
                  health.sweeps if reported else None, health.networks if reported else None,
                  health.devices if reported else None, health.free_heap, health.last_note or "—",
                  lines, _lights(node), _bluetooth_offer(node),
                  remove.offer(id=node.id) if node.saved else None)


@dataclass(frozen=True)
class Board:
    id: Annotated[Key, BOARD, HIDDEN]


@dataclass(frozen=True)
class Save(Board):
    name: Annotated[Text | None, Limit(high=16)]


@dataclass(frozen=True)
class Light(Board):
    light: Annotated[Key, re.compile("none|(gpio|ws2812),[0-9]{1,2}(,1)?"), HIDDEN]


@dataclass(frozen=True)
class Bluetooth(Board):
    state: Annotated[Key, re.compile("on|off"), HIDDEN]


@dataclass(frozen=True)
class Restore:
    mark: Annotated[Key, re.compile("[0-9a-f]{16}"), HIDDEN]


def _node(call, request):
    nodes = _service(call, "node_registry")
    for node in nodes.snapshot():
        if node.id == request.id:
            return nodes, node
    raise Refused("missing", "That board is no longer listed.")


def _subject(kind, key, *facts):
    data = json.dumps(facts, sort_keys=True).encode()
    return Subject(kind, key, (("digest", hashlib.sha256(data).hexdigest()),))


def _board_subjects(call, request):
    nodes, node = _node(call, request)
    links = _service(call, "qm_links")
    route = links.reach(node.id)
    opened = next(((row["opened_at"], row["restarts"]) for row in links.links()
                   if route and row["port"] == route["port"]), None)
    return (_subject("board", node.id, nodes.saved_row(node.id), node.board, route, opened),)


def _checked(call, request):
    if _board_subjects(call, request)[0].encode() not in call.subjects:
        raise Refused("stale", "That board changed. Check the selection and try again.")
    return _node(call, request)


def _control_target(call, request):
    links = _service(call, "qm_links")
    route = links.reach(request.id)
    if not route or route["state"] != "ready":
        raise Refused("conflict", NO_ROUTE)
    if call.command["id"] == "scanners.stop":
        if route["via"]:
            raise Refused("conflict", WIRED_STOP)
    else:
        _, node = _checked(call, request)
        if node.link_state != "ready" or node.port != route["port"] or node.via != route["via"]:
            raise Refused("conflict", NOT_READY)
    return links, route


def _control_review(call, request):
    _, route = _control_target(call, request)
    how = (f"by radio through hub {route['via']}" if route["via"] else
           f"by cable on {route['port']}")
    if call.command["id"] == "scanners.identify":
        return f"Asks {request.id} {how} to blink its light for 5 seconds."
    return (f"Restarts {request.id} {how}. This ends any current sweep. "
            "The board reports nothing until it is started again.")


def _control(call, request, action):
    links, _ = _control_target(call, request)
    result = controls.request_control(links, request.id, action, {}, user=call.user,
                                      confirmed=action != "stop", stopped=call.stopped)
    if result["state"] in ("waiting", "unanswered"):
        raise Uncertain("No answer from the board. Check the log before trying again.")
    if not result["ok"]:
        raise Refused("conflict", result["outcome"])
    return Status("The board blinks its light for 5 seconds." if action == "identify" else result["outcome"])


@boards.action("scanners.identify", TX, label="Identify", menu_path=(*MENU, "Identify"),
               context=("document",), subjects=_board_subjects, review=_control_review)
def identify(call, request: Board) -> Status:
    return _control(call, request, "identify")


@boards.action("scanners.restart", WRITES, label="Restart", menu_path=(*RUN, "Restart"),
               context=("document",), subjects=_board_subjects, review=_control_review)
def restart(call, request: Board) -> Status:
    return _control(call, request, "restart")


@boards.action("scanners.stop", STOP, label="Stop", menu=RUN, context=("document",))
def stop(call, request: Board) -> Status:
    return _control(call, request, "stop")


def _change(action, *args, **options):
    try:
        return action(*args, **options)
    except registry.Superseded as error:
        code = "missing" if str(error) == "Nothing to undo." else "conflict"
        raise Refused(code, str(error)) from error
    except ValueError as error:
        raise Refused("conflict", str(error)) from error


def _name(request):
    name = " ".join((request.name or "").split())
    if "\0" in name:
        raise Refused("invalid", "Invalid node name", field="name")
    return name


def _check_save(call, request):
    _node(call, request)
    _name(request)
    return {WRITES}, set()


def _save_review(call, request):
    nodes, node = _checked(call, request)
    name = _name(request)
    text = (f"Saves {node.id} as {name}." if name else
            f"Saves {node.id} with no name. It shows as {node.id[-4:].upper()}.")
    room = nodes.slots()
    text += (f" Saved {room.total} of {room.total_limit}. Wired {room.wired} of {room.wired_limit}."
             f" Wireless {room.wireless} of {room.wireless_limit}.")
    for other in nodes.saved():
        if other.id != node.id and name and other.name.casefold() == name.casefold():
            text += f" Another board has this name: {other.id}."
    return text


@boards.action("scanners.save", WRITES, label="Save", menu=MENU, context=("document",),
               classify=_check_save, subjects=_board_subjects, review=_save_review)
def save(call, request: Save) -> Status:
    nodes, node = _checked(call, request)
    _change(nodes.save, node.id, name=_name(request), ble=node.ble_enabled, led=node.led)
    return Status("Board saved.")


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
    removal = registry.removal() if operator else None
    closed = [ClosedLink(f"{c['port']}-{c['at']}", c["port"], c["node_id"] or "—",
                         _when(c["at"]), c["reason"]) for c in reversed(links.closings())]
    return Reply(Fleet(says, ports, None if ports else "/work/devices/firmware?pane=jobs",
                       (f"{others} more ports are not listed: named another firmware, or on a USB "
                        "adapter no scanner board uses. See Devices.") if others else None,
                       rows, _removed(removal) if removal else None,
                       restore.offer(mark=removal.mark) if removal else None, detail, closed), again=2, expires=6)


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


def _light_name(value):
    if value == "none":
        return "No light"
    kind, pin, *_ = value.split(",")
    return f"{kind.upper()} {pin}"


def _lights(node):
    rows = []
    for key in registry.light_choices(node.board):
        saved = node.led == registry._light(key, node.board)
        offer = light.offer(id=node.id, light=key, label=_light_name(key),
                            blocked="" if node.link_state == "ready" else NOT_READY)
        rows.append(LightRow(key, offer, "Saved" if saved else ""))
    return rows


def _check_light(call, request):
    _, node = _node(call, request)
    if request.light not in registry.light_choices(node.board):
        raise Refused("invalid", "This board does not support that light")
    if node.link_state != "ready":
        raise Refused("conflict", NOT_READY)
    return {TX, WRITES}, set()


def _light_review(call, request):
    _, node = _checked(call, request)
    route = _service(call, "qm_links").reach(node.id)
    if not route:
        raise Refused("conflict", NO_ROUTE)
    how = (f"by radio through hub {route['via']}" if route["via"] else
           f"by cable on {route['port']}")
    words = f"Sends the light setting to {node.name} {how}."
    if not node.saved:
        words += " It is kept on the board alone."
    warning = registry.light_warning(node.board, request.light)
    return words + (" " + warning if warning else "")


@boards.action("scanners.light", TX, WRITES, label="Set light", menu=MENU, context=("document",),
               classify=_check_light, subjects=_board_subjects, review=_light_review)
def light(call, request: Light) -> Status:
    nodes, node = _checked(call, request)
    value = registry._light(request.light, node.board)
    result = controls.request_control(_service(call, "qm_links"), node.id, "light", value,
                                      confirmed=True, user=call.user, stopped=call.stopped)
    if result["state"] in ("waiting", "unanswered"):
        raise Uncertain("State unknown. Check the log before trying again.")
    if result["state"] != "ok":
        raise Refused("conflict", result["outcome"])
    if node.saved:
        try:
            nodes.set_light(node.id, value)
        except ValueError as error:
            raise Refused("conflict", f"The board saved its light. This computer did not. {error}") from error
    return Status(result["outcome"])


def _bluetooth_reason(node):
    if not node.saved:
        return "Save this board first."
    return "" if "ble" in node.capabilities else "This board reports no Bluetooth."


def _bluetooth_offer(node):
    state = "off" if node.ble_enabled else "on"
    return bluetooth.offer(id=node.id, state=state, label=f"Bluetooth {state}",
                           blocked=_bluetooth_reason(node))


def _check_bluetooth(call, request):
    _, node = _node(call, request)
    if reason := _bluetooth_reason(node):
        raise Refused("conflict", reason)
    return {WRITES}, set()


def _bluetooth_review(call, request):
    return ("Saved on this computer. A scan that asks for Bluetooth uses it from its next plan. "
            "Nothing is sent now.")


@boards.action("scanners.bluetooth", WRITES, label="Bluetooth", menu=MENU, context=("document",),
               classify=_check_bluetooth, subjects=_board_subjects, review=_bluetooth_review)
def bluetooth(call, request: Bluetooth) -> Status:
    nodes, node = _checked(call, request)
    row = nodes.saved_row(node.id)
    if row is None:
        raise Refused("conflict", "Save this board first.")
    _change(nodes.save, node.id, name=row["name"], ble=request.state == "on", led=row.get("led"))
    return Status(f"Bluetooth {request.state}.")


def _check_remove(call, request):
    _, node = _node(call, request)
    if not node.saved:
        raise Refused("conflict", "Not saved.")
    return {ERASES}, set()


def _remove_review(call, request):
    _, node = _checked(call, request)
    return (f"Removes the name, Bluetooth and light settings of {node.name} ({node.id}) from "
            "this computer. The board and its hub are not told. A board that is still linked "
            "moves to Found.")


@boards.action("scanners.remove", ERASES, label="Remove", menu=MENU, context=("document",),
               classify=_check_remove, subjects=_board_subjects, review=_remove_review)
def remove(call, request: Board) -> Status:
    nodes, node = _checked(call, request)
    _change(nodes.remove, node.id)
    return Status("Board removed.")


def _removed(removal):
    name = removal.name or removal.id[-4:].upper()
    return (f"{name} ({removal.id}). Undo is here for every operator until another board "
            "is removed or the app closes.")


def _removal(call, request):
    nodes = _service(call, "node_registry")
    row = _change(nodes.removed_row, request.mark)
    return row, nodes.last_hub() if row.get("last_hub") else None


def _check_restore(call, request):
    _removal(call, request)
    return {WRITES}, set()


def _restore_subjects(call, request):
    return (_subject("removal", request.mark, *_removal(call, request)),)


def _restore_review(call, request):
    row, hub = _removal(call, request)
    name = row["name"] or row["id"][-4:].upper()
    words = f"Saves {name} ({row['id']}) again with the settings it had."
    return words + (f" {hub} stays the hub." if hub else "")


@boards.action("scanners.restore", WRITES, label="Undo remove", menu=MENU, context=("document",),
               classify=_check_restore, subjects=_restore_subjects, review=_restore_review)
def restore(call, request: Restore) -> Status:
    _change(_service(call, "node_registry").restore, request.mark)
    return Status("Board restored.")


@dataclass(frozen=True)
class Folder:
    folder: Annotated[Secret, Limit(low=0), Shown(label="Full folder path on this computer")]


@dataclass(frozen=True)
class Firmware:
    version: str
    builds: str
    verification: str
    update: str
    folder: Annotated[str, HIDDEN] = "[withheld]"


@files.query("scanners.folder", label="Check folder", menu=MENU, context=("document",),
             roles=("operator",), needs=LOCAL, withheld=("folder",))
def folder(call, request: Folder) -> Firmware:
    response = fixed_view(current_app, "scanners_firmware_folder", "/api/scanners/firmware/folder",
                          body=json.dumps({"folder": request.folder}).encode())
    data = response.get_json()
    if response.status_code != 200:
        raise Refused("invalid", data.get("message") or "Could not check the folder.", field="folder")
    builds = ", ".join(build["chip"] for build in data["first"])
    return Firmware(data["version"], builds, data["verification"], data["update"]["why"])
