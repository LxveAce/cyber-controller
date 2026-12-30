"""Workspace controls for a wired scanner hub."""

import re
import time
from dataclasses import asdict, dataclass
from typing import Annotated

from src.core.qmnode import controls

from ..kit.commands import (
    ERASES,
    TX,
    WRITES,
    Key,
    Offer,
    Panel,
    Refused,
    Reply,
    Shown,
    Uncertain,
)
from .scanner_nodes import BOARD, HIDDEN, MENU, Board, Status, _service, _subject

RADIO = "Boards in a hub talk to each other by radio."
radio = Panel("scanner-nodes", "radio-hub", "Radio hub", above="node-stats",
              note=RADIO + " Live reports from third-party hubs and 6 GHz bridge status are unsupported. "
              "A foreign board label does not confirm compatibility or a live connection.")
Id = Annotated[Key, BOARD, HIDDEN]
Action = Annotated[Offer | None, Shown(empty="")]
DOCUMENT = ("document",)
CHANGED = "The hub, board or request changed. Refresh the hub and check the selection."


@dataclass(frozen=True)
class Refresh:
    pass


@dataclass(frozen=True)
class Make(Board):
    port: Annotated[Key, re.compile("[ -~]{1,200}"), HIDDEN]


@dataclass(frozen=True)
class Pair:
    hub: Id
    seconds: int


@dataclass(frozen=True)
class Member:
    hub: Id
    id: Id


@dataclass(frozen=True)
class Wired:
    id: str
    board: str
    port: str
    make: Action
    unpair: Action


@dataclass(frozen=True)
class Row:
    id: str
    board: str
    state: str
    admit: Action
    check: Action
    forget: Action
    signal: Annotated[int | None, Shown(unit="dBm", empty="Not reported")]


@dataclass(frozen=True)
class Hub:
    status: str
    pair: Action
    close_pairing: Action
    wired: Annotated[list[Wired], Shown(empty="Open a wired board in Boards and ports.")]
    members: Annotated[list[Row], Shown(label="Members and requests", empty="No members or requests.")]


def _member(member, hub, links, discrepancy):
    key = member.id
    state = [member.state.capitalize()]
    if discrepancy == "missing_from_hub":
        state.append("not reported by the hub")
    elif discrepancy == "not_saved_here":
        state.append("not saved here")
    if member.foreign:
        state.append("foreign firmware")
    fresh = member.requested_at is not None and 0 <= time.time() - member.requested_at <= 30
    if member.state == "pending":
        state.append("new request" if fresh else "no fresh request")
    route = links.reach(key)
    relayed = route and route["via"] == hub and route["state"] == "ready"
    return Row(key, key, ", ".join(state),
               admit.offer(hub=hub, id=key) if hub and fresh and member.state == "pending" else None,
               check.offer(hub=hub, id=key) if hub and relayed and member.state == "admitted" else None,
               forget.offer(hub=hub, id=key) if hub else None, member.rssi)


def _make_reason(nodes, key):
    saved = nodes.saved_row(key)
    if saved:
        return "This board is saved as wireless." if saved.get("wireless") else ""
    room = nodes.slots()
    if room.total >= room.total_limit or room.wired >= room.wired_limit:
        return "There is no room to save this wired board."
    return ""


class _State:
    """Draw choices and validate a press from the same live data."""

    def __init__(self, call):
        self.service = _service(call, "qm_hub")
        self.nodes = _service(call, "node_registry")
        links = _service(call, "qm_links")
        operator = call.access.role == "operator"
        ready = {node.id: node.port for node in self.nodes.snapshot()
                 if node.link_state == "ready" and not node.via}
        self.wired = {row["node_id"]: row for row in links.links()
                      if row["state"] == "ready" and ready.get(row["node_id"]) == row["port"]}
        self.remembered = key = self.nodes.last_hub()
        issues = {d["id"]: d for d in self.service.discrepancies()}
        active = (key and key in self.wired and key not in issues and self.service._hub_id == key
                  and self.service._port == self.wired[key]["port"])
        status = "No hub selected."
        if active:
            status = f"Hub {key} ready on {self.wired[key]['port']}."
        elif key:
            reason = issues.get(key, {}).get("reason", "The hub role is not confirmed.")
            status = f"Remembered hub {key}. {reason}"
        self.active = key if active and operator else None
        self.members = {m.id: m for m in self.service.members() if m.id != key}
        self.issues = {i: issue["kind"] for i, issue in issues.items()}
        self.view = Hub(status, pair.offer(hub=key, seconds=60) if self.active else None,
                        close_pairing.offer(hub=key, seconds=0) if self.active else None,
                        [Wired(i, i, row["port"],
                               make.offer(id=i, port=row["port"], blocked=_make_reason(self.nodes, i))
                               if operator and i != self.active else None,
                               unpair.offer(id=i) if operator else None)
                         for i, row in self.wired.items()],
                        [_member(m, self.active, links, self.issues.get(m.id))
                         for m in self.members.values()])

    def resolve(self, command, request):
        if isinstance(request, Board):
            key = request.id
            choices = [act for row in self.view.wired for act in (row.make, row.unpair)]
        elif isinstance(request, Pair):
            key = request.hub
            choices = [self.view.pair, self.view.close_pairing]
        else:
            key = request.hub
            choices = [act for row in self.view.members for act in (row.admit, row.check, row.forget)]
        fields = asdict(request)
        choice = next((act for act in choices if act and act.command == command and act.fixed == fields), None)
        if not choice:
            raise Refused("stale", CHANGED)
        if choice.blocked:
            raise Refused("conflict", choice.blocked)
        row = self.wired[key]
        facts = [row["port"], row["opened_at"], row["restarts"], self.remembered,
                 self.active, self.nodes.saved_row(key)]
        if isinstance(request, Member):
            member = self.members[request.id]
            # A repeat renews freshness in _member without changing who asked.
            facts.extend([member.id, member.state, member.via, member.foreign,
                          self.issues.get(member.id), self.nodes.saved_row(member.id)])
        return _subject("hub", key, *facts), row["port"]


@radio.query("scanners.hub", label="Refresh hub", menu=("View", "Devices", "Scanner nodes"),
             context=DOCUMENT, load="open")
def refresh(call, request: Refresh) -> Reply[Hub]:
    return Reply(_State(call).view, again=2, expires=6)


def _subjects(call, request):
    subject, _ = _State(call).resolve(call.command["id"], request)
    return (subject,)


def _checked(call, request):
    state = _State(call)
    subject, port = state.resolve(call.command["id"], request)
    if subject.encode() not in call.subjects:
        raise Refused("stale", CHANGED)
    return state, port


def _review(call, request):
    state, port = _checked(call, request)
    if isinstance(request, Make):
        previous = (f" It replaces {state.remembered}."
                    if state.remembered and state.remembered != request.id else "")
        return f"Makes {request.id} on {port} the hub and saves it here.{previous} {RADIO}"
    if isinstance(request, Board):
        return (f"Clears pairing on {request.id} on {port}. The board must rejoin before it can "
                "work by radio. This computer keeps its saved board settings.")
    hub = f"hub {request.hub} on {port}"
    if isinstance(request, Pair):
        if request.seconds:
            return f"Opens pairing on {hub} for 60 seconds. {RADIO}"
        return f"Closes pairing on {hub}. {RADIO}"
    if call.command["id"] == "scanners.admit":
        return f"Admits {request.id} to {hub}. Check the saved list after the board identifies itself. {RADIO}"
    if call.command["id"] == "scanners.check":
        return f"Asks {request.id} to identify itself through {hub}. {RADIO}"
    return (f"Asks {hub} to forget {request.id}. Its membership may differ from the saved list. "
            "This keeps the saved board here and does not clear pairing on that board.")


def _answer(result, message):
    if result.get("state") == "unsent":
        raise Refused("conflict", result.get("detail") or "The request was not sent. Check the link.")
    if result.get("state") in ("waiting", "unanswered"):
        raise Uncertain("No answer. Check the board and hub before trying again.")
    if not result["ok"]:
        if result.get("passed_on") is False:
            reason = controls._REFUSED.get(result.get("detail"), "The hub refused the request.")
            raise Refused("conflict", f"The hub did not pass it on. {reason}")
        raise Refused("conflict", result.get("reason") or "The board refused the request.")
    return Status(message)


@radio.action("scanners.make", TX, WRITES, label="Make hub", menu_path=(*MENU, "Make hub"),
              context=DOCUMENT, subjects=_subjects, review=_review)
def make(call, request: Make) -> Status:
    state, port = _checked(call, request)
    try:
        result = state.service.make(port, confirmed=True, user=call.user, stopped=call.stopped)
    except ValueError as error:
        raise Uncertain("Check the board. The hub could not be saved here.") from error
    return _answer(result, f"{request.id} is the hub.")


@radio.action("scanners.unpair", TX, ERASES, label="Unpair board", menu_path=(*MENU, "Unpair board"),
              context=DOCUMENT, subjects=_subjects, review=_review)
def unpair(call, request: Board) -> Status:
    state, _ = _checked(call, request)
    return _answer(state.service.unpair(request.id, confirmed=True, user=call.user), "Pairing cleared.")


@radio.action("scanners.pair", TX, label="Pair for 60 seconds", menu_path=(*MENU, "Pair for 60 seconds"),
              context=DOCUMENT, subjects=_subjects, review=_review)
def pair(call, request: Pair) -> Status:
    state, _ = _checked(call, request)
    return _answer(state.service.pair(60, confirmed=True, user=call.user, stopped=call.stopped),
                   "Pairing opened for 60 seconds.")


@radio.action("scanners.close-pairing", TX, label="Close pairing", menu_path=(*MENU, "Close pairing"),
              context=DOCUMENT, subjects=_subjects, review=_review)
def close_pairing(call, request: Pair) -> Status:
    state, _ = _checked(call, request)
    return _answer(state.service.pair(0, confirmed=True, user=call.user), "Pairing closed.")


@radio.action("scanners.admit", TX, WRITES, label="Admit", menu_path=(*MENU, "Admit"),
              context=DOCUMENT, subjects=_subjects, review=_review)
def admit(call, request: Member) -> Status:
    state, _ = _checked(call, request)
    return _answer(state.service.admit(request.id, confirmed=True, user=call.user, stopped=call.stopped),
                   "The hub accepted the request. Check the member list for the board.")


@radio.action("scanners.check", TX, label="Check board", menu_path=(*MENU, "Check board"),
              context=DOCUMENT, subjects=_subjects, review=_review)
def check(call, request: Member) -> Status:
    state, _ = _checked(call, request)
    return _answer(state.service.to(request.id, "HELLO", confirmed=True, user=call.user,
                                    stopped=call.stopped),
                   "The board answered.")


@radio.action("scanners.forget", TX, ERASES, label="Forget", menu_path=(*MENU, "Forget"),
              context=DOCUMENT, subjects=_subjects, review=_review)
def forget(call, request: Member) -> Status:
    state, _ = _checked(call, request)
    return _answer(state.service.forget(request.id, confirmed=True, user=call.user),
                   "The hub forgot the board.")
