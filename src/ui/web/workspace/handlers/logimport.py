"""Local log previews and reviewed recordings in Capture > Library."""

import json
import re
from contextlib import ExitStack
from dataclasses import dataclass
from hashlib import sha256
from typing import Annotated

from src.core import log_import
from src.core.aircraft.files import preview_recovery
from src.core.field.source import FileKind, SourceFile
from src.core.redaction import Known, redact

from ..kit import staging
from ..kit.commands import (
    READ,
    WRITES,
    FileRef,
    Key,
    Limit,
    Need,
    Offer,
    Panel,
    Refused,
    Shown,
    Subject,
    Text,
)
from ..kit.web_context import STAGED
from .parity_file_care import verify_original

panel = Panel("library", "logimport", "Import logs", above="archive")
MENU = ("File", "Capture", "Library")
LOCAL = (Need("madeHere", "Open Library on this computer."),
         Need("localOnly", "Requires local-only access."))
CHANGED = "Selection or Library changed. Preview again."
STORAGE = "Check local storage and preview again."


@dataclass(frozen=True)
class Pick:
    files: Annotated[list[Annotated[FileRef, Limit(high=log_import.MAX_BYTES)]], Limit(low=1, high=100),
                     Shown(label="Choose files")]


@dataclass(frozen=True)
class Folder:
    files: Annotated[list[Annotated[FileRef, Limit(high=log_import.MAX_BYTES)]], Limit(low=1, high=100),
                     Shown(label="Preview folder")]


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Message:
    message: str


@dataclass(frozen=True)
class Save:
    ref: Annotated[Key, re.compile("[a-f0-9]{64}"), Shown(hidden=True)]
    folder: Annotated[bool | None, Shown(hidden=True)]
    include: Annotated[list[int], Limit(low=1, high=100)]
    name: Annotated[Text, Limit(low=1, high=64), Shown(label="Session name")]
    changed: Annotated[bool, Shown(label="Save changed files in this new session")]


@dataclass(frozen=True)
class Row:
    id: str
    name: str
    index: int
    kind: str
    bytes: Annotated[int, Shown(unit="B")]
    valid: int
    bad: int
    reason: str
    eligible: bool


@dataclass(frozen=True)
class Preview:
    files: list[Row]
    note: str
    save: Offer | None


@dataclass(frozen=True)
class Saved:
    id: str
    files: int
    observations: int
    alerts: int
    aircraft: int
    mesh: int
    message: str


@dataclass(frozen=True)
class Selection:
    files: tuple[tuple[str, SourceFile], ...]
    rows: list[dict]


def _owner(call, folder):
    return staging.Owner(staging.session_id(), call.user, call.document_id,
                         "library.folder" if folder else "library.choose", "files", call.revision)


def _store(call):
    store = call.services.field.service("drive_store")
    if store is None:
        raise Refused("unavailable", "Drive storage is unavailable.")
    return store


def _read(item):
    item.handle.seek(0)
    data = item.handle.read(item.ref.size + 1)
    if len(data) != item.ref.size or sha256(data).hexdigest() != item.digest:
        raise Refused("stale", CHANGED)
    return data


def _eligible(row):
    return not row["duplicate"] and row["kind"] != FileKind.UNKNOWN


def _preview(call, request, folder):
    staged = call.services.get(STAGED)
    owner = _owner(call, folder)
    files = []
    try:
        with ExitStack() as held:
            for file in request.files:
                item = held.enter_context(staged.borrow(owner, file.key))
                if not files:
                    first = item
                info = log_import.inspect_file(file.name, _read(item), "folder" if folder else "upload")
                files.append((file.key, info))
            rows = log_import.compare(_store(call), files)
            first.preview = Selection(tuple(files), rows)
    except log_import.ReviewRequired as error:
        raise Refused("conflict", str(error)) from error
    except (ValueError, OSError, OverflowError) as error:
        raise Refused("invalid", STORAGE) from error
    entries = [Row(str(i), redact(row["name"], Known()).text, i, row["kind"], row["bytes"],
                   row["rows_ok"], row["rows_bad"], log_import.reason(row), _eligible(row))
               for i, row in enumerate(rows, 1)]
    eligible = sum(r.eligible for r in entries)
    offer = save.offer(ref=files[0][0], folder=folder) if eligible else None
    note = f"{eligible} of {len(entries)} eligible."
    if any(r.kind.startswith(("aircraft_", "mesh_")) for r in entries):
        note += " The last entry for each aircraft or mesh node is used. All selected originals are kept."
    if not eligible:
        note += " Choose at least one supported file."
    return Preview(entries, note, offer)


@panel.query("library.choose", label="Choose files", menu=MENU, context=("grid",), roles=("operator",),
             needs=LOCAL, load="edit", classify=lambda call, request: ({READ}, set()))
def choose(call, request: Pick) -> Preview:
    return _preview(call, request, False)


@panel.query("library.folder", label="Preview folder", menu=MENU, context=("grid",), roles=("operator",),
             needs=LOCAL, load="edit", classify=lambda call, request: ({READ}, set()))
def folder(call, request: Folder) -> Preview:
    return _preview(call, request, True)


@panel.query("library.clear", label="Clear preview", menu=("Edit", "Capture", "Library"),
             context=("grid",), roles=("operator",), needs=LOCAL,
             classify=lambda call, request: ({READ}, set()))
def clear(call, request: Empty) -> Message:
    for directory in (False, True):
        call.services.get(STAGED).clear_field(_owner(call, directory))
    return Message("Preview cleared.")


def _selection(call, request):
    item = call.services.get(STAGED).reviewed(_owner(call, request.folder), request.ref)
    if not isinstance(item.preview, Selection):
        raise Refused("missing", CHANGED)
    return item.preview


def _plan(call, request, selection):
    if not request.name.strip():
        raise Refused("invalid", "Give the session a name.", field="name")
    try:
        rows = log_import.compare(_store(call), selection.files)
    except (log_import.ReviewRequired, OSError) as error:
        raise Refused("conflict", CHANGED) from error
    if rows != selection.rows:
        raise Refused("stale", CHANGED)
    indices = set(request.include)
    chosen = [row for i, row in enumerate(rows, 1) if i in indices and _eligible(row)]
    if not chosen or len(chosen) != len(request.include):
        raise Refused("invalid", "Choose at least one supported file and exclude unavailable files.")
    if len({r["name"].casefold() for r in chosen}) != len(chosen):
        raise Refused("conflict", "Save files with the same name in separate sessions.")
    if any(row["changed"] for row in chosen) and not request.changed:
        raise Refused("invalid", "Review and confirm changed files before saving.", field="changed")
    facts = (call.user, call.document_id, call.revision, rows, request.include, request.name, request.changed)
    subject = Subject("import", sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest())
    if call.subjects and subject.encode() not in call.subjects:
        raise Refused("stale", CHANGED)
    return chosen, subject


def _subjects(call, request):
    return (_plan(call, request, _selection(call, request))[1],)


def _review(call, request):
    selection = _selection(call, request)
    rows, _ = _plan(call, request, selection)
    name = redact(request.name.strip(), Known()).text
    count = "1 file" if len(rows) == 1 else f"{len(rows)} files"
    bad = sum(row["rows_bad"] for row in rows)
    unreadable = "1 unreadable row" if bad == 1 else f"{bad} unreadable rows"
    return (f"Save {count} as a new imported recording {name}? "
            f"{sum(r['changed'] for r in rows)} changed, {unreadable}, "
            f"{len(selection.rows) - len(rows)} excluded. Originals may contain private locations.")


@panel.action("library.import", WRITES, label="Save selected as one session", menu=MENU,
              context=("grid",), needs=LOCAL, classify=lambda call, request: ({WRITES}, set()),
              subjects=_subjects, review=_review)
def save(call, request: Save) -> Saved:
    staged = call.services.get(STAGED)
    owner = _owner(call, request.folder)
    selection = _selection(call, request)
    with ExitStack() as held:
        def reviewed():
            rows, subject = _plan(call, request, selection)
            if subject.encode() not in call.subjects:
                raise Refused("stale", CHANGED)
            copies = {key: held.enter_context(staged.borrow(owner, key, claim=True))
                      for key, _ in selection.files}

            def read(key):
                data = _read(copies[key])
                staged.verify(copies[key])
                return data

            return rows, read

        try:
            session = log_import.commit(_store(call), request.name.strip(), request.changed, reviewed)
        except log_import.ReviewRequired as error:
            raise Refused("stale", CHANGED) from error
        except (OSError, ValueError, OverflowError) as error:
            raise Refused("conflict", STORAGE) from error
    counts = session.counts
    return Saved(session.id, len(session.files), counts["rows"], counts["alerts"],
                 counts["aircraft"], counts["mesh"], f"Imported as {session.id}. Reopen Library to inspect.")


archive = Panel("library", "archive", "Aircraft recovery", above="parity-file-care")


@dataclass(frozen=True)
class Journals:
    files: Annotated[list[Annotated[FileRef, Limit(high=log_import.MAX_BYTES)]],
                     Limit(low=1, high=32, total_bytes=log_import.MAX_BYTES), Shown(label="Preview recovery")]


@dataclass(frozen=True)
class Recover:
    ref: Annotated[Key, re.compile("[a-f0-9]{64}"), Shown(hidden=True)]


@dataclass(frozen=True)
class JournalInput:
    index: int
    name: str
    bytes: int


@dataclass(frozen=True)
class Recovery:
    inputs: Annotated[list[JournalInput], Shown(view="archive-inputs")]
    accepted: Annotated[int, Shown(label="Valid aircraft rows")]
    missing: Annotated[list[str], Shown(view="archive-missing")]
    present: Annotated[list[str], Shown(view="archive-present")]
    rejected: Annotated[list[str], Shown(view="archive-rejected")]
    conflicts: Annotated[list[str], Shown(view="archive-conflicts")]
    note: str
    save: Offer | None


@dataclass(frozen=True)
class JournalReview:
    keys: tuple[str, ...]
    revision: str
    accepted: int
    missing: int


def _journal_owner(call):
    return staging.Owner(staging.session_id(), call.user, call.document_id,
                         "library.archivePreview", "files", call.revision)


def _recovery(store, copies):
    if store.root.is_symlink() or store.root.is_junction():
        raise Refused("conflict", STORAGE)
    sessions, unreadable = store.catalogue()
    if unreadable:
        raise Refused("conflict", "Cannot check earlier recordings. Refresh Library and try again.")
    plan = preview_recovery([(item.ref.name, _read(item)) for item in copies], sessions)
    # A recorded companion only counts if the original is still intact.
    present = {name.casefold() for name in plan.present}
    for session in sessions:
        for file in session.files:
            if file.name.casefold() in present:
                verify_original(store, session, file)
    return plan


@archive.query("library.archivePreview", label="Preview recovery", menu=MENU, context=("grid",),
               roles=("operator",), needs=LOCAL, load="edit", classify=lambda call, request: ({READ}, set()))
def archive_preview(call, request: Journals) -> Recovery:
    staged = call.services.get(STAGED)
    owner = _journal_owner(call)
    keys = tuple(file.key for file in request.files)
    try:
        with ExitStack() as held:
            copies = [held.enter_context(staged.borrow(owner, key)) for key in keys]
            plan = _recovery(_store(call), copies)
            copies[0].preview = (JournalReview(keys, plan.preview()["revision"], plan.accepted, len(plan.missing))
                                 if plan.missing and not plan.conflicts else None)
    except (ValueError, OSError, OverflowError) as error:
        raise Refused("invalid", STORAGE) from error
    inputs = [JournalInput(index, redact(file.name, Known()).text, file.size)
              for index, file in enumerate(request.files, 1)]
    offer = None
    if plan.conflicts:
        note = "Resolve the conflicting names and preview again."
    elif not plan.missing:
        note = "No missing files to recover."
    else:
        note = "Only missing files will be saved in a new recording."
        offer = recover.offer(ref=keys[0])
    return Recovery(inputs, plan.accepted, list(plan.missing), plan.present, plan.rejected,
                    plan.conflicts, note, offer)


def _journal_review(call, request):
    item = call.services.get(STAGED).reviewed(_journal_owner(call), request.ref)
    if not isinstance(item.preview, JournalReview) or not item.preview.missing:
        raise Refused("missing", CHANGED)
    return item.preview


def _journal_subjects(call, request):
    review = _journal_review(call, request)
    owner = _journal_owner(call)
    facts = (owner.login.hex(), owner.user, owner.document, owner.revision, review.keys, review.revision)
    return (Subject("recovery", sha256(json.dumps(facts).encode()).hexdigest()),)


def _journal_prompt(call, request):
    review = _journal_review(call, request)
    count = "1 missing file" if review.missing == 1 else f"{review.missing} missing files"
    rows = "1 valid row" if review.accepted == 1 else f"{review.accepted} valid rows"
    return f"Recover {count} as Recovered aircraft? {rows}. Existing files stay unchanged."


@archive.action("library.archiveRecover", WRITES, label="Recover missing files", menu=MENU,
                context=("grid",), needs=LOCAL, classify=lambda call, request: ({WRITES}, set()),
                subjects=_journal_subjects, review=_journal_prompt)
def recover(call, request: Recover) -> Saved:
    staged = call.services.get(STAGED)
    owner = _journal_owner(call)
    store = _store(call)
    try:
        with log_import.publication_lock, ExitStack() as held:
            review = _journal_review(call, request)
            if _journal_subjects(call, request)[0].encode() not in call.subjects:
                raise Refused("stale", CHANGED)
            copies = [held.enter_context(staged.borrow(owner, key, claim=True)) for key in review.keys]
            plan = _recovery(store, copies)
            if plan.conflicts or not plan.missing or plan.preview()["revision"] != review.revision:
                raise Refused("stale", CHANGED)
            for item in copies:
                staged.verify(item)
            session = plan.save(store)
    except (ValueError, OSError, OverflowError) as error:
        raise Refused("conflict", STORAGE) from error
    return Saved(session.id, len(session.files), 0, 0, session.counts["aircraft"], 0,
                 f"Recovered as {session.id}. Reopen Library to inspect.")
