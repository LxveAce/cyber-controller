"""Read a Meshtastic inbox and send a reviewed message through its live node."""

import re
from dataclasses import astuple, dataclass
from datetime import datetime, timezone
from typing import Annotated

from flask import current_app

from src.core.mesh_messages import ListChanged, MessageRefused, ReviewedNode
from src.protocols import meshtastic_proto as mp

from ..kit.commands import ERASES, TX, Key, Limit, Offer, Panel, Refused, Secret, Shown, Subject
from ..kit.providers import _digest, board_id

panel = Panel("messages", "meshradio", "Meshtastic board", note=(
    "Others on this channel may read a broadcast. An address selects a destination. "
    "Privacy and identity are unverified. Other app clients can see messages. "
    "This app keeps the latest 1,000 messages per port in memory until cleared or closed. "
    "Activity records can keep details of a send without its text."))
TOOLS = ("Tools", "Operate", "Messages")
EDIT = ("Edit", "Operate", "Messages")
DOC = ("document",)
Ref = Annotated[Key, re.compile("[0-9a-f]{32}"), Shown(hidden=True)]
STALE = "The selection changed. Choose the board and read messages again."


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Pick:
    ref: Ref
    message: Annotated[Key | None, re.compile("[0-9]+"), Shown(hidden=True)]


@dataclass(frozen=True)
class Choice:
    id: str
    board: str
    read: Offer


@dataclass(frozen=True)
class Boards:
    rows: Annotated[list[Choice], Shown(label="Boards", empty="No Meshtastic board or local list.")]


@dataclass(frozen=True)
class Target:
    id: str
    pick: Offer


@dataclass(frozen=True)
class Message:
    id: str
    text: Annotated[str | None, Shown(label="Message", width=24)]
    open: Offer | None
    remove: Offer | None
    utc: Annotated[str, Shown(label="UTC")]
    session: str
    direction: str
    sender: str
    to: str
    channel: int | None
    state: str
    signal: str


@dataclass(frozen=True)
class Inbox:
    port: str
    node: str
    session: Annotated[str, Shown(hidden=True)]
    status: str
    channels: str
    targets: Annotated[list[Target], Shown(hidden=True)]
    kept: int
    dropped: int
    full: Annotated[str | None, Shown(label="Full message", empty="Open a row to read it.")]
    rows: Annotated[list[Message], Shown(label="Local messages", empty="No messages kept.")]
    clear: Annotated[Offer | None, Shown(empty="")]


@dataclass(frozen=True)
class Send:
    board: Ref
    to: Ref
    channel: Annotated[int, Limit(low=0, high=mp.MAX_NUM_CHANNELS - 1), Shown(label="Channel number")]
    # Keep even single-character drafts out of shell slots and the raw review.
    text: Annotated[Secret, Limit(high=mp.MAX_TEXT_BYTES), Shown(label="Message")]


@dataclass(frozen=True)
class Outcome:
    id: Annotated[str, Shown(label="Message ID")]
    state: Annotated[str, Shown(hidden=True)]
    words: Annotated[str, Shown(hidden=True)]


@dataclass(frozen=True)
class Erase:
    board: Ref
    ref: Ref


@dataclass(frozen=True)
class Removed:
    count: Annotated[int, Shown(hidden=True)]
    status: Annotated[str, Shown(hidden=True)] = "Removed locally."


def _desk():
    return current_app.extensions["cc_mesh"]


def _key(call, *facts):
    return _digest([call.user, call.access.audience, call.document_id, call.revision, *facts])[:32]


def _ports(call):
    manager = call.services.field.device_manager
    ports = {}
    for device in manager.list_devices():
        choice = manager.stop_selection(device.port)
        if (choice and choice.firmware == "meshtastic"
                and board_id(device.port, choice.generation) in call.document.objects):
            ports[device.port] = choice.generation
    if call.access.role == "operator":
        for port in _desk().store.retained_ports():
            ports.setdefault(port, None)
    for port, generation in ports.items():
        yield _key(call, "list", port, generation), port, generation


def _port(call, ref):
    for key, port, generation in _ports(call):
        if key == ref:
            return port, generation
    raise Refused("stale", STALE)


@panel.query("mesh.boards", label="Choose board", menu=TOOLS, context=DOC)
def boards(call, request: Empty) -> Boards:
    return Boards([Choice(port, port if gen is not None else port + " (local removal only)",
                          read.offer(ref=ref, message=None))
                   for ref, port, gen in _ports(call)])


def _live(port, generation):
    hub = current_app.config.get("cc_hub")
    backend = hub.mesh_backend(port) if generation is not None and hub else None
    if backend is None:
        return None, {}, "No identified Meshtastic node. Connect and identify the board."
    node = backend.snapshot()
    status = node["config_status"]
    if node.get("retired") or status["resync_required"]:
        return None, {}, "Reconnect the board to recover its settings."
    if status["state"] != "ready" or not status["inventory_confirmed"]:
        return None, {}, "Waiting for the board to report settings and peers."
    if type(node["my_node_num"]) is not int:
        return None, {}, "Waiting for the board to report its address."
    reviewed = ReviewedNode.capture(generation, backend, node)
    if not reviewed.channels:
        return reviewed, {}, "No active channels."
    peers = {None: "Everyone on this channel"}
    for peer in node["nodes"]:
        num = peer["num"]
        if mp.MIN_NODE_NUM <= num < mp.BROADCAST_NUM and num != reviewed.number:
            peers[num] = mp.node_id_str(num)
    return reviewed, peers, "A write to the board does not confirm delivery."


def _channel(name):
    return "".join(c if c.isprintable() else " " for c in name).strip() or "Unnamed"


def _targets(call, ref, reviewed, peers):
    if not reviewed or call.access.role != "operator":
        return []
    identity = astuple(reviewed)
    return [Target(label, send.select(board=ref, to=_key(call, "send", ref, identity, num),
                                      label=label)) for num, label in peers.items()]


def _message(call, ref, row, session, offline):
    operator = call.access.role == "operator"
    mid = row["id"]
    action = remove.offer(board=ref, ref=_key(call, "remove", ref, mid)) if operator else None
    if offline:
        return Message(mid, None, None, action, "", "", "", "", "", None, "", "")
    when = datetime.fromtimestamp(row["at"], timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    signal = ", ".join(f"{row[key]} {unit}" for key, unit in (("rx_rssi", "dBm"), ("rx_snr", "dB"))
                       if row.get(key) is not None)
    detail = read.offer(ref=ref, message=mid, label="Open") if operator else None
    return Message(mid, row["text"] if operator else None, detail, action, when,
                   "Current" if row["session_id"] == session else "Earlier",
                   row["direction"], row.get("from_id", "Local"), row["to_id"], row["channel"],
                   row.get("state", "received"), signal)


@panel.query("mesh.read", label="Read messages", menu=TOOLS, context=DOC, load="open")
def read(call, request: Pick) -> Inbox:
    ref = request.ref
    port, generation = _port(call, ref)
    reviewed, peers, status = _live(port, generation)
    version, kept = _desk().store.snapshot(port)
    session = reviewed.session if reviewed else ""
    rows = []
    for row in reversed(kept["messages"]):
        try:
            rows.append(_message(call, ref, row, session, generation is None))
        except (KeyError, OSError, ValueError, OverflowError, TypeError):
            rows.append(Message(row["id"], None, None, None, "", "", "", "", "", None, "Unreadable", ""))
    full = next((row.text for row in rows if row.id == request.message), None)
    if request.message and full is None:
        status = "Message unavailable. Read the list again."
    action = None
    if call.access.role == "operator" and (rows or kept["dropped"]):
        action = clear.offer(board=ref, ref=_key(call, "clear", ref, version))
    channels = ", ".join(f"#{i} {_channel(name)}" for i, _, name in reviewed.channels) if reviewed else ""
    return Inbox(port, mp.node_id_str(reviewed.number) if reviewed else "", session, status, channels,
                 _targets(call, ref, reviewed, peers), kept["kept"], kept["dropped"], full, rows, action)


def _destination(call, request):
    port, generation = _port(call, request.board)
    reviewed, peers, status = _live(port, generation)
    if not peers:
        raise Refused("conflict", status)
    identity = astuple(reviewed)
    for num, name in peers.items():
        if _key(call, "send", request.board, identity, num) == request.to:
            break
    else:
        raise Refused("stale", STALE)
    for index, _, channel in reviewed.channels:
        if index == request.channel:
            return port, reviewed, num, name, _channel(channel)
    raise Refused("invalid", "Choose a listed channel number.", field="channel")


def _subjects(call, request):
    port, _, _, _, _ = _destination(call, request)
    return (Subject("mesh", port, (("selection", request.to),)),)


def _review(call, request):
    port, board, _, name, channel = _destination(call, request)
    try:
        size = len(request.text.encode("utf-8"))
    except UnicodeError:
        raise Refused("invalid", "Enter valid UTF-8 text.", field="text") from None
    if size > mp.MAX_TEXT_BYTES or not request.text.strip():
        raise Refused("invalid", "Enter a nonblank message of up to 233 UTF-8 bytes.", field="text")
    return (f"Transmit {size}/{mp.MAX_TEXT_BYTES} bytes from Meshtastic {port} "
            f"{mp.node_id_str(board.number)} on #{request.channel} {channel} to {name}? "
            "Delivery is unconfirmed.")


@panel.action("mesh.send", TX, label="Send message", menu=TOOLS, context=DOC,
              fixed=True, subjects=_subjects, review=_review)
def send(call, request: Send) -> Outcome:
    desk = _desk()
    if desk.limited():
        raise Refused("rate", "Too many messages. Try again later.")
    port, reviewed, num, _, _ = _destination(call, request)
    try:
        sent = desk.transmit(port, str(request.text), channel=request.channel, to=num,
                             reviewed=reviewed, stopped=call.stopped)
    except MessageRefused as error:
        raise Refused("conflict", str(error)) from None
    words = ("Written to the board. Delivery is unconfirmed." if sent["state"] == "sent"
             else "Write uncertain. The app cannot tell whether the message reached the board.")
    return Outcome(sent["message"]["id"], sent["state"], words)


def _selection(call, request):
    port, _ = _port(call, request.board)
    version, kept = _desk().store.snapshot(port)
    if call.command["id"] == "mesh.clear":
        if request.ref == _key(call, "clear", request.board, version):
            return port, version, (f"Clear all {kept['kept']} local messages across sessions on {port} "
                                   "and reset drop history?")
    else:
        for row in kept["messages"]:
            mid = row["id"]
            if request.ref == _key(call, "remove", request.board, mid):
                return port, mid, f"Remove local message {mid} from {port}?"
    raise Refused("stale", STALE)


def _local(call, request):
    port, identity, _ = _selection(call, request)
    return (Subject(call.command["id"], port, (("selection", str(identity)),)),)


def _question(call, request):
    return _selection(call, request)[2] + " Other devices and recordings stay unchanged."


@panel.action("mesh.remove", ERASES, label="Remove", menu=EDIT, context=DOC,
              subjects=_local, review=_question)
def remove(call, request: Erase) -> Removed:
    port, mid, _ = _selection(call, request)
    if not _desk().store.delete(port, mid):
        raise Refused("stale", STALE)
    return Removed(1)


@panel.action("mesh.clear", ERASES, label="Clear local list", menu=EDIT, context=DOC,
              subjects=_local, review=_question)
def clear(call, request: Erase) -> Removed:
    port, version, _ = _selection(call, request)
    try:
        return Removed(_desk().clear(port, version))
    except ListChanged as error:
        raise Refused("stale", str(error)) from None
