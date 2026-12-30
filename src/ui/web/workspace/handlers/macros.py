"""Macros: the saved ones, recording a new one, and the runs of this session.

Every command asks the route the older page uses. It judges the macro, keeps the file, words the
refusal and writes the activity record. What this module adds is the review. A step can hold a
password, so a reply shows steps only when a macro is opened or imported.
"""

import hashlib
import hmac
import json
import re
import secrets
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Annotated, Literal
from urllib.parse import quote

from flask import current_app
from werkzeug.exceptions import HTTPException

from src.core.macro_catalog import (
    MAX_COMMAND,
    MAX_DESCRIPTION,
    MAX_EXPECTED,
    MAX_FILE_BYTES,
    MAX_NAME,
    MAX_PROTOCOL,
)
from src.core.macro_recorder import (
    MAX_DELAY_MS,
    MAX_STEPS,
    RUNS_KEPT,
    MacroRun,
    RunState,
    _numbers,
)
from src.security import secure_store
from src.ui.web import macro_api

from ..kit import staging
from ..kit.commands import (
    ERASES,
    STOP,
    WRITES,
    Board,
    FileRef,
    Key,
    Limit,
    Named,
    Need,
    Offer,
    Paged,
    Panel,
    Refused,
    Reply,
    Shown,
    Sift,
    Subject,
    Text,
    Uncertain,
    Words,
)
from ..kit.dispatch import fixed_view
from ..kit.listing import listed
from ..kit.web_context import STAGED

# The kit draws an offer only for a command of the same panel, and only a panel it draws can take
# a file or keep its replies out of Raw. So Open, Import and a finished recording are here and not
# with the editor.
library = Panel("macros", "library", "Saved macros")
editor = Panel("macros", "editor", "Editor", drawn="page")
runs = Panel("macros", "runs", "Runs", scope="macro-history", above="wire-macros", note=(
    f"The macros played since the app started, up to the last {RUNS_KEPT} that ended. The list "
    "is empty again after a restart."))

CONTEXT = ("document",)
MENU = ("Tools", "Operate", "Macros")
FILE = ("File", "Operate", "Macros")
EntryKey = Annotated[Key, re.compile(r"(plain|secure):[\w\-]{1,200}"), Shown(hidden=True)]
RevisionKey = Annotated[Key, re.compile(r"[0-9a-f]{64}"), Shown(hidden=True)]
# A 503 of these routes is the encrypted store held by another program, before any write.
REFUSALS = {400: "invalid", 401: "denied", 403: "denied", 404: "missing", 409: "conflict",
            413: "invalid", 422: "conflict", 423: "conflict", 429: "rate", 503: "unavailable"}
# A subject is logged. A plain digest there would let a reader test a guess at a password in a step.
_MARK = secrets.token_bytes(32)
KEPT = {
    "plain": "a plain file. Anyone who can read this account's files can read it, passwords included",
    "secure": "encrypted. It opens only while the access gate is unlocked",
}


@dataclass(frozen=True)
class Step:
    command: Annotated[Text, Limit(1, MAX_COMMAND)]
    delay_ms: Annotated[int, Named("delay_ms"), Limit(0, MAX_DELAY_MS)]
    expected_response: Annotated[Text | None, Named("expected_response"), Limit(high=MAX_EXPECTED)]


@dataclass(frozen=True)
class Draft:
    name: Annotated[Text, Limit(1, MAX_NAME)]
    description: Annotated[Text | None, Limit(high=MAX_DESCRIPTION)]
    device_protocol: Annotated[Text, Named("device_protocol"), Limit(high=MAX_PROTOCOL)]
    steps: Annotated[list[Step], Limit(1, MAX_STEPS)]


@dataclass(frozen=True)
class Ask:
    sift: Sift | None


@dataclass(frozen=True)
class OneMacro:
    entry: EntryKey
    # The revision a save made, set by that save's own offer. The reply is then the save's stored
    # copy, for the editor to compare with what it holds, and not a macro someone asked to open.
    saved: Annotated[Key | None, re.compile(r"[0-9a-f]{64}"), Shown(hidden=True)] = None


@dataclass(frozen=True)
class OneRevision:
    entry: EntryKey
    revision: RevisionKey


@dataclass(frozen=True)
class Import:
    file: Annotated[FileRef, Limit(high=MAX_FILE_BYTES), Shown(label="Import macro")]


@dataclass(frozen=True)
class Save:
    entry: EntryKey
    revision: RevisionKey
    macro: Draft


@dataclass(frozen=True)
class SaveNew:
    macro: Draft


@dataclass(frozen=True)
class Saved:
    id: str
    name: str
    steps: int
    firmware: Annotated[str, Shown(empty="Any")]
    inputs: Annotated[list[str], Shown(label="Asks for", empty="Nothing")]
    marks: Annotated[list[str], Shown(empty="None")]
    store: Annotated[Literal["plain", "secure"], Words({"plain": "Plain file", "secure": "Encrypted"}),
                     Shown(label="Stored as")]
    description: Annotated[str, Shown(empty="None")]
    open: Offer | None
    delete: Offer | None


@dataclass(frozen=True)
class Firmware:
    name: str
    label: str


@dataclass(frozen=True)
class Playable:
    id: str
    revision: str
    name: str
    inputs: list[str]


@dataclass(frozen=True)
class Library:
    store: Annotated[str, Shown(label="")]
    recording: Annotated[str | None, Shown(label="Recording", empty="Nothing is being recorded.")]
    macros: Annotated[Paged[Saved], Shown(label="Saved macros", empty="No macro is saved yet.")]
    warnings: Annotated[list[str], Shown(label="Macros that need a look", empty="", tone="warning")]
    skipped: Annotated[list[str], Shown(label="Files left out", empty="", tone="warning")]
    # The editor offers these. Reading them again for it would be a second list.
    firmwares: Annotated[list[Firmware], Shown(label="", view="macro-editor")]
    # Play chooses from every macro, whatever the table above is filtered to.
    playable: Annotated[list[Playable], Shown(label="", view="macro-play")]


@dataclass(frozen=True)
class SavedStep:
    command: str
    delay_ms: Annotated[int, Named("delay_ms")]
    expected_response: Annotated[str, Named("expected_response")]


@dataclass(frozen=True)
class Loaded:
    """A macro for the editor. One that was not saved yet has no entry."""
    entry: str | None
    revision: str | None
    name: str
    description: str
    device_protocol: Annotated[str, Named("device_protocol")]
    steps: list[SavedStep]
    notes: list[str]
    reading: bool = False


@dataclass(frozen=True)
class Opened:
    macro: Annotated[Loaded, Shown(label="Editor", view="macro-draft")]


@dataclass(frozen=True)
class Stored:
    entry: str
    revision: str
    open: Offer
    # A review shows the request without the fields the reply withholds. This name is the draft's.
    macro: Annotated[str, Shown(hidden=True)] = ""


@dataclass(frozen=True)
class RecordFrom:
    port: Annotated[Board, Shown(label="Record from")]


@dataclass(frozen=True)
class RecordingBoard:
    board: Annotated[str, Shown(hidden=True)]


@dataclass(frozen=True)
class NoInput:
    pass


@dataclass(frozen=True)
class StopAsked:
    said: Annotated[str, Shown(label="")]


@dataclass(frozen=True)
class RunRow:
    id: str
    macro: str
    board: str
    started: str
    state: str
    ending: Annotated[str, Shown(label="How it ended", empty="Not ended yet")]
    sent: Annotated[str, Shown(label="Steps sent", empty="None")]
    unsent: Annotated[str, Shown(label="Steps not sent", empty="None")]


@dataclass(frozen=True)
class RunsKept:
    runs: Annotated[list[RunRow], Shown(label="", empty="No macro was played yet.")]


@dataclass(frozen=True)
class Gone:
    entry: Annotated[str, Shown(hidden=True)]


def _refused(status: int, data: dict, within: str) -> Refused:
    words = data.get("message") or data.get("error") or "Refused."
    field = data.get("field")
    if field and (at := re.match(r"steps\[(\d+)\]", field)):
        words = f"Step {int(at[1]) + 1}: {words}"
    if field:
        field = within + re.sub(r"\[(\d+)\]", r".\1", field)
    return Refused(REFUSALS.get(status, "unavailable"), words, field=field)


def _ask(endpoint: str, path: str = "", *, body: bytes = b"", reads: bool = False,
         within: str = "", **given) -> dict:
    """The reply of one of the macro routes. When it fails and was not a read, what it had done
    is not known."""
    try:
        response = fixed_view(current_app, endpoint, "/api/macros" + quote(path), body=body, **given)
        status = response.status_code
        data = {} if status == 204 else response.get_json(silent=True)
    except HTTPException:
        raise
    except Exception:
        raise Uncertain() from None
    if not isinstance(data, dict):
        raise Uncertain()
    if 200 <= status < 300:
        return data
    if reads or status in REFUSALS:
        raise _refused(status, data, within)
    raise Uncertain()


def _macro(entry: str) -> dict:
    return _ask("api_macro", f"/{entry}", reads=True, entry_id=entry)


def _wire(draft: Draft) -> dict:
    data = asdict(draft)
    data["description"] = data["description"] or ""
    for step in data["steps"]:
        step["expected_response"] = step["expected_response"] or ""
    return data


def _mark(text: str) -> str:
    return hmac.new(_MARK, text.encode(), hashlib.sha256).hexdigest()


def _count(number: int, what: str) -> str:
    return f"{number} {what}" + ("" if number == 1 else "s")


def _loaded(macro: dict, notes: list[str], entry: str | None = None,
            revision: str | None = None, reading: bool = False) -> Opened:
    return Opened(Loaded(entry, revision, macro["name"], macro["description"],
                         macro["device_protocol"], [SavedStep(**step) for step in macro["steps"]],
                         notes, reading))


def _kept(entry: dict) -> Stored:
    return Stored(entry["id"], entry["revision"],
                  open_macro.offer(entry=entry["id"], saved=entry["revision"]))


def _writes(call, request):
    return {WRITES}, set()


def _entry_subjects(call, request):
    return (Subject("macro", request.entry, (("revision", _mark(request.revision)),)),)


def _save_review(call, request):
    store = request.entry.split(":")[0]
    return (f"Replaces the macro you opened with “{request.macro.name.strip()}”, "
            f"{_count(len(request.macro.steps), 'step')}.\nIt stays {KEPT[store]}.")


@editor.action("macros.save", WRITES, label="Save", menu=FILE, context=CONTEXT, withheld=("macro",),
               classify=_writes, subjects=_entry_subjects, review=_save_review)
def save(call, request: Save) -> Stored:
    body = json.dumps({"macro": _wire(request.macro), "revision": request.revision}).encode()
    return _kept(_ask("api_macro_replace", f"/{request.entry}", body=body, within="macro.",
                      entry_id=request.entry)["entry"])


def _draft_subject(request, store: str) -> Subject:
    return Subject("macro-draft", _mark(json.dumps(_wire(request.macro), sort_keys=True)),
                   (("store", store),))


def _draft_subjects(call, request):
    return (_draft_subject(request, "secure" if secure_store.enabled() else "plain"),)


def _decided(call, request) -> str:
    """The store this decision is bound to. The setting may have changed since it was read."""
    return next(store for store in KEPT if _draft_subject(request, store).encode() in call.subjects)


def _copy_review(call, request):
    store = _decided(call, request)
    if store == "secure" and not secure_store.opened():
        raise Refused("conflict", macro_api.LOCKED)
    kept = KEPT["secure"] if store == "secure" else "as " + KEPT["plain"]
    return (f"Saves “{request.macro.name.strip()}”, {_count(len(request.macro.steps), 'step')}, as a "
            f"new macro.\nIt is kept {kept}.")


# The toolbar's Save presses the first File command whose label starts with Save.
@editor.action("macros.copy", WRITES, label="Save as new", menu=MENU, context=CONTEXT,
               withheld=("macro",), classify=_writes, subjects=_draft_subjects, review=_copy_review)
def copy(call, request: SaveNew) -> Stored:
    # The route picks the store as it saves, and refuses when it is not the one reviewed.
    body = json.dumps({"macro": _wire(request.macro), "store": _decided(call, request)}).encode()
    return _kept(_ask("api_macro_create", body=body, within="macro.")["entry"])


@library.query("macros.import", label="Import macro", menu=FILE, context=CONTEXT, load="edit",
               roles=("operator",), needs=(Need("local", "Use this computer with remote access off."),))
def import_file(call, request: Import) -> Opened:
    owner = staging.Owner(staging.session_id(), call.user, call.document_id, "macros.import", "file",
                          call.revision)
    with call.services.get(STAGED).borrow(owner, request.file.key) as item:
        blob = item.handle.read(MAX_FILE_BYTES + 1)
    data = _ask("api_macro_import", "/import", body=blob, reads=True)
    notes = ["This macro came from a file and is not saved yet."]
    if data["dangerous"]:
        notes.append("Its steps can transmit or disrupt. Read them before you play it.")
    return _loaded(data["macro"], notes)


@library.query("macros.open", label="Open", menu=MENU, context=CONTEXT, roles=("operator",))
def open_macro(call, request: OneMacro) -> Opened:
    data = _macro(request.entry)
    entry = data["entry"]
    notes = [entry["warning"]] if "warning" in entry else []
    return _loaded(data["macro"], notes, entry["id"], entry["revision"], request.saved is not None)


def _delete_review(call, request):
    entry = _macro(request.entry)["entry"]
    return (f"Deletes “{entry['name']}”, {_count(entry['steps'], 'step')}. It is kept as "
            f"{'a plain file' if entry['store'] == 'plain' else 'an encrypted file'}. "
            "It cannot be brought back.")


@library.action("macros.delete", ERASES, label="Delete", menu=FILE, context=CONTEXT,
                subjects=_entry_subjects, review=_delete_review)
def delete(call, request: OneRevision) -> Gone:
    _ask("api_macro_delete", f"/{request.entry}", entry_id=request.entry,
         body=json.dumps({"revision": request.revision}).encode())
    return Gone(request.entry)


def _marks(entry: dict) -> list[str]:
    return [word for word, holds in (
        ("Transmits", entry["dangerous"]), ("Starter", entry["starter"]),
        ("Holds a secret", "warning" in entry)) if holds]


def _recording(status: dict | None) -> str | None:
    if status is None:
        return None
    words = f"{status['port']}, {_count(status['steps'], 'step')} so far."
    if status["dropped"]:
        words += f" {_count(status['dropped'], 'line')} {'was' if status['dropped'] == 1 else 'were'} left out."
    return words


def _store(store: dict) -> str:
    if store["encrypting"] and not store["unlocked"]:
        return macro_api.LOCKED
    if store["encrypting"]:
        return f"A new macro is kept {KEPT['secure']}."
    return ("New macros are kept as plain files. Anyone who can read this account's files can read "
            "them, passwords included.")


def _squash(firmware: str) -> str:
    """The app writes one firmware several ways: ghost-esp, ghostesp, ghost_esp."""
    return re.sub(r"[\s_-]", "", firmware.lower())


@library.query("macros.list", label="Reload list", menu=MENU, context=CONTEXT, load="open")
def list_macros(call, request: Ask) -> Library:
    data = _ask("api_macros", reads=True)
    labels = {_squash(item["name"]): item["label"] for item in data["firmwares"]}
    acts = call.access.role == "operator"
    rows = [Saved(
        entry["id"], entry["name"], entry["steps"],
        labels.get(_squash(entry["device_protocol"]), entry["device_protocol"]), entry["variables"],
        _marks(entry), entry["store"], entry["description"],
        open_macro.offer(entry=entry["id"]) if acts else None,
        delete.offer(entry=entry["id"], revision=entry["revision"]) if acts else None,
    ) for entry in data["macros"]]
    return Library(
        _store(data["store"]), _recording(data["recording"]), listed(rows, request.sift),
        [f"{entry['name']}: {entry['warning']}" for entry in data["macros"] if "warning" in entry],
        [f"{item['file']}: {item['reason']}" for item in data["skipped"]],
        [Firmware(**item) for item in data["firmwares"]],
        [Playable(entry["id"], entry["revision"], entry["name"], entry["variables"])
         for entry in data["macros"]] if acts else [])


def _record_review(call, request):
    port = request.port.port
    return (f"Records what is sent to {port}. Every line sent to it from any page becomes a step "
            "until you press Stop and keep. Recording sends nothing itself.\nA password the app "
            "recognises becomes a name it asks for when the macro is played. Any other text is "
            "kept as it was typed.")


@library.action("macros.record", WRITES, label="Record", menu=MENU, context=CONTEXT,
                review=_record_review)
def record(call, request: RecordFrom) -> RecordingBoard:
    _ask("api_macros_record_start", "/record/start",
         body=json.dumps({"port": request.port.port}).encode())
    return RecordingBoard(request.port.port)


# In Tools: the toolbar's Stop presses the first Run command whose label starts with Stop, and that
# is the one that stops a macro.
@library.action("macros.keep", STOP, label="Stop and keep", menu=MENU, context=CONTEXT)
def keep(call, request: NoInput) -> Opened:
    # Only the editor's page can take the draft, and a recording that was handed out is gone.
    if call.scope != "macros":
        raise Refused("conflict", "Open Macros and stop the recording there, where the editor can "
                                  "take it. It goes on until then.")
    data = _ask("api_macros_record_stop", "/record/stop", body=b"{}")
    notes = ["This recording is not saved yet."]
    if data["dropped"]:
        notes.append(f"{_count(data['dropped'], 'line')} did not fit and "
                     f"{'was' if data['dropped'] == 1 else 'were'} left out.")
    return _loaded(data["macro"], notes)


def _recorder():
    return current_app.extensions["cc_macros"]


# Not with the runs: those stand in the history pane only, and a macro must stop from the page where
# it was started too. The play panel draws it beside its own button.
@editor.action("macros.stop", STOP, label="Stop playback", menu=("Run", "Operate", "Macros"),
               context=CONTEXT)
def stop(call, request: NoInput) -> StopAsked:
    plays = any(run.state is not RunState.ENDED for run in _recorder().runs())
    _ask("api_macros_stop", "/stop", body=b"{}")
    return StopAsked("Every macro that plays was asked to stop. A step that was already on its way "
                     "may still arrive, and the macro's stop steps follow." if plays else
                     "No macro was playing.")


# A run's own words show the step that may have gone with its values filled in, and those can be
# anything a person typed.
_MAY_HAVE_GONE = re.compile(
    r"Step (\d+) of \d+ may have reached the board(: .*)\. Sending it failed,", re.S)


def _run_row(run: MacroRun) -> RunRow:
    outcome = run.outcome
    state, ending, sent, unsent = "Playing", "", [], []
    if run.state is RunState.STOPPING:
        state = "Stopping"
    elif run.state is RunState.ENDED and outcome is None:
        state, ending = "Did not start", "The app could not start it. Nothing was sent."
        unsent = range(1, run.total + 1)
    elif run.state is RunState.ENDED:
        state, ending = "Played" if outcome.ok else "Ended early", outcome.message
        sent, unsent = outcome.sent, outcome.not_sent
        if gone := _MAY_HAVE_GONE.search(ending):
            ending = ending[:gone.start(2)] + ending[gone.end(2):]
            unsent = [number for number in unsent if number != int(gone[1])]
        elif ending.startswith("Playback error"):
            ending = "The app failed between two steps. The log says how."
    return RunRow(
        f"{run.port}:{run.started}", run.name, run.port,
        datetime.fromtimestamp(run.started, UTC).strftime("%Y-%m-%d %H:%M:%S UTC"), state, ending,
        f"{_numbers(list(sent))} of {run.total}" if sent else "",
        _numbers(list(unsent)) if unsent else "")


@runs.query("macros.runs", label="Reload runs", menu=MENU, context=CONTEXT, load="open")
def list_runs(call, request: NoInput) -> Reply[RunsKept]:
    kept = _recorder().runs()
    playing = any(run.state is not RunState.ENDED for run in kept)
    return Reply(RunsKept([_run_row(run) for run in kept]), again=1 if playing else None)
