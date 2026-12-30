"""Resolve commands against the signed-in user's current document and services."""

import hashlib
import json
import logging
import secrets
from dataclasses import dataclass, field, replace
from io import BytesIO
from pathlib import Path
from typing import Callable

from flask import abort, jsonify, request, session
from werkzeug.exceptions import Conflict, HTTPException

from src.config import settings as app_settings
from src.core import safety
from src.ui.web.field_wiring import Stopped, admitted_on_arrival, not_admitted
from src.ui.web.gate_api import made_here

from . import persistence, query
from .bindings import LOCAL
from .decisions import Decisions, consequences
from .failure_text import where
from .registry import CLOSE_COMMANDS, Access, Unavailable, _unique_keys
from .routes import PAGES

#: Open documents per session. The page opened after them closes the oldest one. The most
#: recently closed ones are kept apart, and only their stops still go through.
OPEN = 4
CLOSED = 4


class Closed(Conflict):
    """The page's document was closed because newer pages were opened."""

    description = "This page was closed because newer pages were opened. Reopen it to continue."


@dataclass(frozen=True)
class Document:
    revision: int = 0
    context: str = "document"
    objects: tuple[str, ...] = ()
    table: query.Table | None = None
    capabilities: dict[str, bool] = field(default_factory=dict)


@dataclass(frozen=True)
class Services:
    field: object
    document: Callable[[str, str, dict], Document] = lambda user, page, refs: Document()
    role: Callable[[], str | None] = lambda: "viewer"
    host: Callable = lambda: "browser"
    recovery: Callable = lambda user: ()
    storage: Path | None = None
    decisions: Decisions | None = None
    required: tuple[str, ...] = ()
    subjects: Callable = lambda call: ()
    # Capture views opened by the frames handler, shared with the document resolver.
    captures: object | None = None
    # The registered boards for the device picker: id, port, label, link and connection.
    boards: Callable = lambda: []
    open_files: Callable = lambda: ()
    # Pages with a live table even in the absence of page commands.
    table_pages: tuple[str, ...] = ()
    # The record of started acts. When it is set, every bound callable is recorded.
    outcomes: object | None = None

    def get(self, service):
        """The app's extension *service* names, or a refusal saying it is unavailable."""
        from .web_context import extension
        return extension(service)

    def boards_of(self, document):
        """The connected boards of *document*. `boards` is the picker's list of every one."""
        from .web_context import boards_of
        return boards_of(self.boards(), document)

    def board(self, document, port, *, field=None):
        from .web_context import board_at
        return board_at(self.boards_of(document), port, field)

    def staged(self, user, document_id, key, **scope):
        from .web_context import STAGED, staged
        return staged(self.get(STAGED), user, document_id, key, **scope)


@dataclass(frozen=True)
class Invocation:
    user: str
    document_id: str
    document: Document
    scope: str
    access: Access
    command: dict
    request: dict
    subjects: tuple[str, ...] = ()
    network_stops: int | None = None
    # The macro recorder's stop for this request, taken as it arrived. None when the app's
    # recorder plays nothing.
    playback: object | None = None
    stopped: Stopped = not_admitted

    def decision_key(self, revision):
        return json.dumps([
            self.user, self.document_id, self.document.objects, self.document.revision,
            self.scope, self.command, self.request, self.subjects, revision,
            session["cred_gen"], session["csrf"],
        ], sort_keys=True, allow_nan=False)


def fixed_view(app, endpoint, path, *, body=b"", query="", **given):
    """Keep the outer runtime lease and pass only the fixed view's own request. *query* is an
    encoded query string the caller built from checked values."""
    identity = dict(session)
    # The Host and any forwarding headers go along, so a view that is taken only at this
    # computer judges the request that was actually made.
    env = {key: value for key, value in request.environ.items()
           if key.startswith("wsgi.") or key in {
               "SCRIPT_NAME", "SERVER_NAME", "SERVER_PORT", "SERVER_PROTOCOL", "REMOTE_ADDR",
               "HTTP_HOST", "HTTP_X_FORWARDED_FOR", "HTTP_X_FORWARDED_HOST", "HTTP_X_REAL_IP",
               "HTTP_FORWARDED",
           }}
    env.update(PATH_INFO=path, QUERY_STRING=query, REQUEST_METHOD="POST" if body else "GET",
               CONTENT_LENGTH=str(len(body)), CONTENT_TYPE="application/json" if body else "")
    env["wsgi.input"] = BytesIO(body)
    if body:
        env["HTTP_X_CSRF_TOKEN"] = request.headers.get("X-CSRF-Token", "")
    with app.app_context(), app.request_context(env):
        session.update(identity)
        return app.make_response(app.view_functions[endpoint](**given))


def _stop_all(app):
    return fixed_view(app, "api_broadcast_intent", "/api/broadcast/intent",
                      body=b'{"verb":"stop_all"}')


#: Sends that also change saved settings or which boards the radio network takes. They ask
#: whatever the Safety switches say, and kit/tickets.js words their buttons by the same list.
ALWAYS_ASKS = frozenset({"scanners.admit", "scanners.light", "scanners.make"})


def follows_safety(command: dict, handler) -> bool:
    """Whether the Safety switches decide if a person is asked before *command*: it only sends,
    or sends and keeps something, or its handler says so."""
    if command["id"] in ALWAYS_ASKS:
        return False
    classes = set(command["dangerClass"])
    return ("TX" in classes and classes <= {"TX", "WRITES"}) or (
        getattr(handler, "follows_safety", False) is True)


def _classified(book, handler, call):
    if call.command["id"] not in book.free_text:
        return True
    classify = getattr(handler, "classify", None)
    if not callable(classify):
        return False
    classes, qualifiers = classify(call)
    return (bool(classes) and set(classes) <= set(call.command["dangerClass"])
            and set(qualifiers) <= set(call.command["qualifiers"]))


def _subjects(services, handler, call):
    resolver = getattr(handler, "subjects", None)
    if resolver is None and not call.request:
        return call
    board = ()
    if "port" in call.request:
        port = {"port": call.request["port"]}
        board = tuple(services.subjects(replace(call, request=port)))
        if not board:
            return None
    values = resolver(call) if resolver else services.subjects(call)
    if not isinstance(values, (list, tuple)) or not values or not all(
        isinstance(value, str) and value.strip() for value in values
    ):
        return None
    if board and len(call.request) > 1 and not set(values).difference(board):
        return None
    return replace(call, subjects=tuple(dict.fromkeys((*board, *values))))


def redact(value, withheld):
    if isinstance(value, dict):
        return {key: "[withheld]" if key in withheld else redact(item, withheld)
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(item, withheld) for item in value]
    return value


def _failure(call, error):
    reference = secrets.token_hex(4)
    # A message can echo what a board, a file or the air supplied, as a failed number
    # conversion does. The log says where the command failed and never what the message held.
    logging.getLogger(__name__).error("Workspace command %s failed [%s]\n%s",
                                      call.command["id"], reference, where(error))
    return f"Command failed. Reference {reference}.", reference


def register(app, bp, book, services, requires_auth, authorize):
    bound = book.bind(services)
    connected = {book.owners[name] for name in bound.keys() | book.browser}.union(services.table_pages)
    # A page with nothing but previews opens the older view its manifest entry names. One
    # without such a view says it is not built, so sample data is never shown as the app's own.
    previews = (book.fixture_only - connected) & PAGES.keys()
    legacy = {slug: PAGES[slug][1].get("legacy") for slug in sorted(previews)}
    disconnected = sorted(PAGES.keys() - connected - legacy.keys())
    # Indexing only previews local files. READ also covers actions such as connecting a board.
    actions = {book.owners[name] for name in bound if name != "library.index"}
    read_only_tables = sorted(set(services.table_pages) - actions)
    csrf = services.field.requires_csrf_header
    if "api_broadcast_intent" in app.view_functions:
        bound["stop-all"] = lambda: _stop_all(app)
    unavailable = "Not available in this build. "

    def user():
        return session.get("user") or abort(401)

    def fallback_role():
        owner = app.extensions.get("cc_fallback_close")
        if (owner and owner.active and session.get("desktop") is True and session.get("authenticated")
                and services.field.local_only and made_here(services.field.behind_proxy)):
            role = services.role()
            if role in ("viewer", "operator"):
                return role
        return None

    app.extensions["cc_fallback_role"] = fallback_role

    def current(key=None, *, closed=False, owed=False, asking=None):
        """The document *key* names. A closed one only when *closed*: for its stops. The Safety
        switches are read unless *asking* is given: that read can wait for a write of the
        settings file, and a stop never waits."""
        if key is None:
            key = request.headers.get("X-Workspace-Document", session.get("workspace_last"))
        slot = None
        if isinstance(key, str):
            slot = session.get("workspace", {}).get(key)
            if slot is None and closed:
                slot = session.get("workspace_closed", {}).get(key)
        if slot is None:
            raise Closed()
        owner, page, refs = slot[:3]
        if user() != owner or authorize(page, refs) is not True:
            abort(403)
        document = services.document(owner, page, refs)
        if document is None:
            abort(403)
        if document.table and document.table.revision != document.revision:
            abort(409)
        scope = PAGES[page][1].get("panes", {}).get(refs.get("pane")) or page
        local = made_here(services.field.behind_proxy)
        local_only = local and services.field.local_only
        capabilities = {**document.capabilities, "madeHere": local,
                        "localOnly": services.field.local_only, "local": local_only,
                        "hostShell": local_only and "cc_host_shell" in app.extensions,
                        "asking": safety.asking(app_settings.load_settings())
                        if asking is None else asking}
        capabilities.pop("fixture", None)
        host = services.host()
        granted = fallback_role() if host == "browser" else None
        capabilities["canQuitFallback"] = granted is not None
        # Both desktop shells intercept popups without providing a visible child view.
        if host in {"webview", "qtwebengine"}:
            capabilities["detach"] = False
        if owed and "withdraw" in bound:
            # A receipt belongs to the shell. Keep the page's actual board selection
            # and revision, and require a waiting stop in that selection.
            ports = {board["port"] for board in picker(document)}
            if not any(stop["state"] == "owed" and stop["port"] in ports
                       for stop in services.field.device_manager.owed_stops()):
                abort(409, description="No waiting stop for a board in this document.")
            document = replace(document, context="owed")
            capabilities["owed"] = True
        disabled = {}
        for name, slot in book.owners.items():
            if name in CLOSE_COMMANDS and (host in {"webview", "qtwebengine"} or granted):
                continue
            if name in LOCAL:
                continue
            if name not in bound and name not in book.browser:
                disabled[name] = unavailable + "No installed handler."
            elif name == "withdraw":
                if not owed:
                    disabled[name] = "Choose a waiting stop in Stop results."
            elif name == "context.filter" and document.table is None:
                disabled[name] = "Open a table first."
            elif slot not in {page, scope, "context"} and name != "stop-all" and not (
                slot == "startup" and page == "access"
            ):
                disabled[name] = "Open the command's page first."
        audience = hashlib.sha256(json.dumps([
            owner, key, scope, document.context, document.objects, document.revision,
        ]).encode()).hexdigest()
        role = granted or services.role()
        access = Access(role or "viewer", host, capabilities, disabled, audience,
                        role_error="Access state could not be read." if role is None else "")
        return key, document, scope, access

    store = app.extensions.get("cc_staged")
    if store is not None:
        from . import staging
        staging.register(app, bp, services, current, book, requires_auth)

    def open_document(route):
        key = secrets.token_urlsafe(18)
        active = session.get("workspace", {})
        closed = session.get("workspace_closed", {})

        # Cookie serialization sorts keys. Keep opening order independent of random IDs.
        def oldest(slots):
            return min(slots, key=lambda doc: slots[doc][3] if len(slots[doc]) > 3 else 0)

        sequence = max((slot[3] if len(slot) > 3 else 0 for slot in active.values()),
                       default=0) + 1
        while len(active) >= OPEN:
            doc = oldest(active)
            closed[doc] = active.pop(doc)
            if store is not None:
                store.revoke(staging.session_id(), doc)
        while len(closed) > CLOSED:
            closed.pop(oldest(closed))
        active[key] = (user(), route["slug"], route["refs"], sequence)
        session["workspace"] = active
        session["workspace_closed"] = closed
        session["workspace_last"] = key
        receipt_key = hashlib.sha256(session["csrf"].encode()).hexdigest()
        opened = current(key)
        return dict(**describe(*opened), readOnly="file" in route["refs"],
                    disconnected=disconnected, readOnlyTables=read_only_tables, legacyPages=legacy,
                    names=book.names, route=route, csrf=session["csrf"], receiptKey=receipt_key,
                    display=persistence.display(user(), route["slug"], authorize,
                                                services.storage),
                    devices=picker(opened[1]))

    def picker(document):
        """The registered boards this document holds. A page opened on one board offers only
        that board, so the picker never names a board the page's commands refuse."""
        held = set(document.objects)
        return [board for board in services.boards() if board.get("id") in held]

    def describe(key, document, scope, access):
        return dict(documentId=key, revision=document.revision, scope=scope,
                    context=document.context, role=access.role, host=access.host,
                    openFiles=services.open_files() if access.role == "operator" else [],
                    capabilities=access.capabilities, hasTable=document.table is not None,
                    columns=document.table.fields if document.table else [],
                    rowKey=document.table.row_key if document.table else None)

    def table(ref):
        return current(ref)[1].table

    query.register(bp, requires_auth=requires_auth, requires_csrf=csrf, resolve_table=table)
    persistence.register(bp, requires_auth=requires_auth, requires_csrf=csrf,
                         current_user=user, authorize=authorize, recovery=services.recovery,
                         root=services.storage)

    @bp.get("/api/work/boards")
    @requires_auth
    def boards():
        """The boards of the device picker for the page's document. Changes nothing."""
        key = request.headers.get("X-Workspace-Document")
        if not isinstance(key, str) or not key:
            abort(400, description="Name the page's document.")
        response = jsonify(devices=picker(current(key)[1]))
        response.cache_control.no_store = True
        return response

    @bp.get("/api/work/commands")
    @requires_auth
    def commands():
        state = current(owed=request.headers.get("X-Workspace-Owed") == "1")
        snapshot = book.registry.snapshot(state[3])
        if request.headers.get("X-Workspace-Refresh") == "1":
            return jsonify(registry=snapshot, document=describe(*state))
        return jsonify(snapshot)

    def resolve(event, asking=None):
        if not book.registry.reviewed(event["id"]):
            asking = True
        key, document, scope, access = current(event.get("documentId"), closed=True,
                                               owed=event["id"] == "withdraw",
                                               asking=asking)
        item = book.registry.resolve(event, access=access, context=document.context,
                                     document_id=key, revision=document.revision)
        # A page closed by newer pages keeps its stops: nothing else of it runs.
        if key not in session.get("workspace", {}) and item["dangerClass"] != ["STOP"]:
            raise Closed()
        return Invocation(user(), key, document, scope, access, item, event["request"])

    def audit(action, call):
        services.field.audit(action, workspace_command=call.command["id"], scope=call.scope,
                             subjects=call.subjects)

    def refused(call, reason, status=403, *, stale=False):
        if call.command["dangerClass"] != ["STOP"] or not services.field.limited():
            audit("workspace_refused", call)
        return jsonify(error=reason, refused=True, stale=stale), status

    def prepare(event, call, handler, token, challenge, admission=None):
        stop = call.command["dangerClass"] == ["STOP"]
        if not stop and services.field.limited():
            return jsonify(error="Rate limited.", refused=True), 429
        if not _classified(book, handler, call):
            return refused(call, getattr(handler, "classification_error",
                                         "Command classification missing or inconsistent."))
        review = call.command["confirmation"] == "required"
        unasked = (review and not call.access.capabilities["asking"]
                   and follows_safety(call.command, handler))
        if review:
            decisions = services.decisions
            if decisions is None:
                return refused(call, unavailable + "No decision service.")
            selected = _subjects(services, handler, call)
            if selected is None:
                return refused(call, unavailable + "Cannot identify the selected objects.")
            key = selected.decision_key(event["registryRevision"])
            if token is None:
                if not unasked:
                    audit("workspace_review", selected)
                text = consequences(call.command)
                # A binding may name what the review is of and the warnings that go with it.
                notes = getattr(handler, "review", None)
                if callable(notes):
                    text += "\n\n" + notes(selected)
                return jsonify(decision=decisions.issue(key), consequences=text,
                               withheld=list(getattr(handler, "secret_fields", ())),
                               **({"unasked": True} if unasked else {})), 428
            if (request.headers.get("X-Workspace-Confirm") != "true"
                    or not decisions.accepts(challenge, key)):
                return refused(call, "Decision expired or changed.")
        elif token is not None:
            return refused(call, "Unexpected decision.")

        if review:
            with services.field.starting() as admitted:
                if not admitted:
                    return refused(call, "The application is closing.", 503)
            # The starts before this one are through, so look again. Not under the start lock: some
            # stops take it, and what a command is about can wait for a write of the settings.
            try:
                # The switches this request already read decide it.
                fresh = resolve(event, call.access.capabilities["asking"])
            except Unavailable as error:
                return refused(call, error.reason or "Command unavailable.")
            except ValueError:
                return refused(call, "The document changed.", 409, stale=True)
            selected = _subjects(services, handler, fresh)
            if (selected is None or selected.decision_key(event["registryRevision"]) != key
                    or not _classified(book, handler, fresh)):
                return refused(call, "The selection changed.", 409, stale=True)
            call = replace(selected, network_stops=admission)
            if unasked:
                audit("workspace_unasked", call)
            else:
                audit("workspace_accepted", call)
            audit("workspace_started", call)
        # The service guards its actual start. Never hold up shutdown during a run.
        return call

    @bp.errorhandler(HTTPException)
    def refusal(error):
        if request.endpoint not in {"workspace.invoke", "workspace.commands", "workspace.stage", "workspace.clear_stage"}:
            return error
        reopen = {"reopen": True} if isinstance(error, Closed) else {}
        return jsonify(error=error.description or error.name, refused=True, **reopen), error.code

    def scan_admission():
        """The scan service's stop count for a request that confirms a review."""
        if not request.headers.get("X-Workspace-Decision"):
            return None
        recon = app.extensions.get("cc_recon")
        return recon.admit() if recon is not None else None

    def playback_admission():
        """The macro recorder's own stop for a request, which may be the play of a macro."""
        admit = getattr(app.extensions.get("cc_macros"), "admit", None)
        return admit() if admit is not None else None

    admitted_on_arrival(app, "workspace.invoke", "admission", scan_admission)
    admitted_on_arrival(app, "workspace.invoke", "playback", playback_admission)
    admitted_on_arrival(app, "workspace.invoke", "stopped", lambda: services.field.admit())

    @bp.post("/api/work/invoke")
    @requires_auth
    @csrf
    def invoke(*, admission, playback, stopped):
        if (request.query_string or not request.is_json
                or not 0 < (request.content_length or 0) <= 65536):
            abort(400)
        token = request.headers.get("X-Workspace-Decision")
        challenge = services.decisions.take(token) if services.decisions and token else None
        try:
            event = json.loads(request.get_data(), object_pairs_hook=_unique_keys)
            if not isinstance(event, dict) or not isinstance(event.get("id"), str):
                abort(400)
            if event["id"] == "stop-all" and "stop-all" in bound:
                return bound["stop-all"]()
            call = resolve(event)
        except (ValueError, RecursionError) as error:
            if token and not services.field.limited():
                services.field.audit("workspace_refused")
            if isinstance(error, Unavailable):
                return jsonify(error=error.reason or "Command unavailable.", refused=True), 403
            if str(error) in {"stale registry", "stale revision"}:
                return jsonify(error="The document changed.", stale=True, refused=True), 409
            return jsonify(error="Invalid command.", refused=True), 409
        handler = bound.get(event["id"])
        if handler is None:
            return jsonify(error=unavailable + "Local action only.", refused=True), 403
        try:
            prepared = prepare(event, call, handler, token, challenge, admission)
        except HTTPException:
            raise
        except Exception as error:
            message, _ = _failure(call, error)
            return refused(call, message + " Could not verify command inputs or targets.")
        if not isinstance(prepared, Invocation):
            return prepared
        call = replace(prepared, playback=playback, stopped=stopped)
        try:
            result = handler(call)
            withheld = {key for output in call.command["outputs"] for key in output["redact"]}
            return jsonify(id=event["id"], documentId=call.document_id,
                           revision=call.document.revision, outputs=call.command["outputs"],
                           result=redact(result, withheld))
        except HTTPException:
            raise
        except Exception as error:
            message, reference = _failure(call, error)
            audit("workspace_failed", call)
            return jsonify(error=message + " State unknown.", reference=reference), 503

    from . import envelope
    envelope.register(bp, book=book, outcomes=services.outcomes, requires_auth=requires_auth,
                      requires_csrf=csrf, snapshot=lambda: book.registry.snapshot(
                          current(owed=request.headers.get("X-Workspace-Owed") == "1")[3]))
    return open_document
