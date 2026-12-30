"""Preview, start and stop a survey by the saved scanner boards."""

from collections import Counter
from dataclasses import asdict, astuple, dataclass
from typing import Annotated, Literal

from src.core.qmnode import link, planner
from src.core.qmnode.run import OWNED_ELSEWHERE, STOPPED_STARTING

from ..kit.commands import (
    STOP,
    TX,
    Limit,
    Offer,
    Panel,
    Refused,
    Reply,
    Shown,
    Words,
)
from .scanner_nodes import _service, _subject

PROBES = "An active scan sends probe requests."
RUNNING = "A survey is running. Stop it before starting another."
NOTHING = "Tick a band or Bluetooth LE. A plan with neither scans nothing."
LATER = ("A saved board that becomes ready later is planned and started too, until the survey "
         "is stopped.")
RADIO_ONLY = "It takes the plan by radio. Start and Stop go by cable only."
BY_USB = "It may still be scanning. Stop it by USB on Scanner nodes."
STATES = {"run": "Sweeping", "starting": "Start sent, no answer yet", "idle": "Idle",
          "unsent": "Not started", "err": "The board refused its start",
          "unanswered": "No answer", "waiting": "No answer"}
NO_COUNTRY = {"01": "01 · no country: 1 to 11 and 36 to 64"}
BANDS = {"2.4": "2.4 GHz", "5": "5 GHz"}
DOC = ("document",)
RUN = ("Run", "Operate", "Survey")

plan = Panel("survey", "plan", "Survey plan", note=PROBES)
Country = Literal[*planner.countries()]


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Options:
    country: Annotated[Country, Words(NO_COUNTRY)]
    bands: Annotated[list[Annotated[Literal["2.4", "5"], Words(BANDS)]], Limit(high=2)]
    ble: Annotated[bool, Shown(label="Bluetooth LE")]


@dataclass(frozen=True)
class BoardPlan:
    id: str
    board: str
    route: str
    channels: str
    bluetooth: bool


@dataclass(frozen=True)
class Preview:
    says: Annotated[str, Shown(label="")]
    start: Offer | None
    boards: Annotated[list[BoardPlan], Shown(label="Planned boards", empty="")]


@dataclass(frozen=True)
class BoardState:
    id: str
    board: str
    route: str
    channels: str
    plan: str
    state: str


@dataclass(frozen=True)
class State:
    says: Annotated[str, Shown(label="")]
    # The panel's own Stop stands beside the form, so this one is not drawn a second time.
    stop: Annotated[Offer | None, Shown(hidden=True)]
    boards: Annotated[list[BoardState], Shown(empty="No saved board. Save one on Scanner nodes.")]


@dataclass(frozen=True)
class Status:
    status: Annotated[str, Shown(label="")]


@dataclass(frozen=True)
class Stopped:
    says: Annotated[str, Shown(label="")]
    unconfirmed: Annotated[list[str], Shown(tone="warning", empty="")]


def _busy(run):
    if not run.running():
        return ""
    # status() waits for the round in progress. A stop has to end that round, not wait for it.
    return OWNED_ELSEWHERE if run._session_id is not None else RUNNING


def _route(links, key):
    route = links.reach(key)
    if route is None:
        return "—"
    return f"Radio through hub {route['via']}" if route["via"] else f"Cable on {route['port']}"


def _radio_only(links, key):
    """Whether *key* is reached through a hub that passes no Start on, nor a Stop."""
    route = links.reach(key)
    return bool(route and route["via"]) and "START" not in link.RELAYED_COMMANDS


def _channels(channels):
    return ", ".join(map(str, channels or ())) or "—"


def _boards(count):
    return f"{count} board" if count == 1 else f"{count} boards"


def _none(call):
    links = _service(call, "qm_links")
    ready = any(node.saved and node.link_state == "ready" and links.reach(node.id)
                for node in _service(call, "node_registry").snapshot())
    return "No ready board can scan this choice." if ready else ""


def _classify(call, request):
    if not request.bands and not request.ble:
        raise Refused("invalid", NOTHING, field="bands")
    return {TX}, set()


def _planned(call, request):
    _classify(call, request)
    plans = _service(call, "scanners").preview(asdict(request))
    links = _service(call, "qm_links")
    names = {node.id: node.name for node in _service(call, "node_registry").snapshot()}
    return [BoardPlan(key, names.get(key, key),
                      _route(links, key) + (f". {RADIO_ONLY}" if _radio_only(links, key) else ""),
                      _channels(found.channels), found.ble)
            for key, found in plans.items()]


@plan.query("survey.state", label="Refresh", load="open", context=DOC,
            menu=("View", "Operate", "Survey"))
def state(call, request: Empty) -> Reply[State]:
    links = _service(call, "qm_links")
    run = _service(call, "scanners")
    said = run.status()
    # The boards of an earlier run, or one that left the list, that have not confirmed a stop.
    left = [key for key in said["unstopped"] if not said["running"] or key not in said["nodes"]]
    names, boards = {}, []
    for node in _service(call, "node_registry").snapshot():
        names[node.id] = node.name
        row = said["nodes"].get(node.id) or ({"run_state": "unanswered"} if node.id in left else None)
        if not node.saved and row is None:
            continue
        health = node.health
        kind, _, detail = health.plan_state.partition(":")
        words = "No plan" if kind == "none" else f"Plan {health.plan_version} " + (
            f"refused: {detail}" if kind == "rejected" else kind)
        doing = STATES.get(row["run_state"], row["run_state"]) if row else "—"
        if row and row["run_state"] == "unsent" and _radio_only(links, node.id):
            doing += f". {RADIO_ONLY}"
        boards.append(BoardState(node.id, node.name, _route(links, node.id),
                                 _channels(run.channels(node.id)), words, doing))
    boards += [BoardState(key, key, _route(links, key), "—", "—", STATES["unanswered"])
               for key in left if key not in names]
    owned = said["session_id"] is not None
    owed = f" No confirmed stop from {', '.join(names.get(key, key) for key in left)}." if left else ""
    if left and not owned:
        owed += " Stop run asks again."
    if not said["running"]:
        return Reply(State("Idle." + owed, None, boards))
    sweeping = sum(row["run_state"] == "run" for row in said["nodes"].values())
    says = OWNED_ELSEWHERE if owned else (
        f"Running. {sweeping} of {len(said['nodes'])} boards sweeping.")
    end = stop.offer(blocked=OWNED_ELSEWHERE if owned else "") if call.access.role == "operator" else None
    return Reply(State(says + owed, end, boards), again=2)


@plan.query("survey.preview", label="Preview", load="edit", context=DOC,
            menu=("Tools", "Operate", "Survey"))
def preview(call, request: Options) -> Preview:
    rows = _planned(call, request)
    says = f"{_boards(len(rows))} planned." if rows else (
        f"{_none(call) or 'No saved board is ready.'} A survey started now waits for one.")
    begin = None
    if call.access.role == "operator":
        begin = start.offer(**asdict(request), blocked=_busy(_service(call, "scanners")))
    return Preview(says, begin, rows)


def _subjects(call, request):
    return (_subject("survey", request.country, asdict(request),
                     *map(astuple, _planned(call, request))),)


def _review(call, request):
    if busy := _busy(_service(call, "scanners")):
        raise Refused("conflict", busy)
    links = _service(call, "qm_links")
    rows = _planned(call, request)
    chosen = [BANDS[band] for band in request.bands] + ["Bluetooth LE"] * request.ble
    lines = [f"Country {NO_COUNTRY.get(request.country, request.country)}. {', '.join(chosen)}."]
    lines += [f"{row.board} ({row.id}). {row.route.rstrip('.')}. Channels {row.channels}. "
              f"Bluetooth {'on' if row.bluetooth else 'off'}." for row in rows] or [
                  _none(call) or "No board is ready now."]
    lines.append(PROBES)
    lines += [f"Stop cannot reach {row.board} from here." for row in rows
              if _radio_only(links, row.id)]
    return "\n".join([*lines, LATER])


@plan.action("survey.start", TX, label="Start run", context=DOC,
             menu_path=(*RUN, "Start run"), classify=_classify, subjects=_subjects, review=_review)
def start(call, request: Options) -> Status:
    with call.services.field.starting() as ready:
        if not ready:
            raise Refused("closed", "The application is closing.")
        run = _service(call, "scanners")
        if busy := _busy(run):
            raise Refused("conflict", busy)
        planned = _planned(call, request)
        said = run.start(None, asdict(request), stopped=call.stopped)
    if not said["ok"]:
        # Lines went out before that stop, so this is not a start that sent nothing.
        if said["reason"] == STOPPED_STARTING:
            return Status(STOPPED_STARTING)
        raise Refused("conflict", said["reason"])
    counts = Counter(STATES.get(row["run_state"], row["run_state"]) for row in said["nodes"].values())
    # The run keeps no state for a board whose plan it could not write.
    counts.update(STATES["unsent"] for row in planned if row.id not in said["nodes"])
    return Status("Survey started. " + (" ".join(f"{words}: {count}." for words, count in counts.items())
                                        or "It waits for a saved board."))


@plan.action("survey.stop", STOP, label="Stop run", context=DOC, menu=RUN)
def stop(call, request: Empty) -> Stopped:
    run = _service(call, "scanners")
    busy = _busy(run)
    if busy == OWNED_ELSEWHERE:
        raise Refused("conflict", busy)
    # A board that did not confirm the last stop is asked again.
    if not busy and not run.status()["unstopped"]:
        return Stopped("No survey was running.", [])
    said = run.stop()
    links = _service(call, "qm_links")
    names = {node.id: node.name for node in _service(call, "node_registry").snapshot()}
    confirmed, unconfirmed = len(said["confirmed"]), []
    for key in said["unstopped"]:
        # A board can leave the list while it scans.
        name = names.get(key, key)
        heard = (f"Stop cannot reach {name} through its hub." if _radio_only(links, key)
                 else f"{name} answered with an error."
                 if said["nodes"].get(key, {}).get("run_state") == "err"
                 else f"No answer from {name}.")
        unconfirmed.append(f"{heard} {BY_USB}")
    return Stopped(f"Survey stopped. {_boards(confirmed) if confirmed else 'No board'} confirmed.",
                   unconfirmed)
