"""Resolve commands against the signed-in user's current document and services."""

import hashlib
import json
import secrets
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Callable

from flask import abort, jsonify, request, session
from werkzeug.exceptions import HTTPException

from src.ui.web.gate_api import made_here

from . import persistence, query
from .bindings import LOCAL
from .decisions import Decisions, consequences
from .registry import Access, _unique_keys
from .routes import PAGES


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
    role: Callable = lambda: "viewer"
    host: Callable = lambda: "browser"
    recovery: Callable = lambda user: ()
    storage: Path | None = None
    decisions: Decisions | None = None
    required: tuple[str, ...] = ()


@dataclass(frozen=True)
class Invocation:
    user: str
    document_id: str
    document: Document
    scope: str
    access: Access
    command: dict
    request: dict

    def decision_key(self, revision):
        return json.dumps([
            self.user, self.document_id, self.document.objects, self.document.revision,
            self.scope, self.command, self.request, revision, session["cred_gen"], session["csrf"],
        ], sort_keys=True, allow_nan=False)


def _stop_all(app):
    # Reuse the authenticated broadcast view, including its arbitration and audit.
    body = b'{"verb":"stop_all"}'
    env = {**request.environ, "PATH_INFO": "/api/broadcast/intent", "QUERY_STRING": "",
           "wsgi.input": BytesIO(body), "CONTENT_LENGTH": str(len(body)),
           "CONTENT_TYPE": "application/json"}
    identity = dict(session)
    with app.request_context(env):
        session.update(identity)
        return app.make_response(app.view_functions["api_broadcast_intent"]())


def _redact(value, withheld):
    if isinstance(value, dict):
        return {key: "[withheld]" if key in withheld else _redact(item, withheld)
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact(item, withheld) for item in value]
    return value


def register(app, bp, book, services, requires_auth, authorize):
    bound = book.bind(services)
    csrf = services.field.requires_csrf_header
    if "api_broadcast_intent" in app.view_functions:
        bound["stop-all"] = lambda call: _stop_all(app)
    unavailable = "Not available in this build. "

    def user():
        return session.get("user") or abort(401)

    def current(key=None):
        active = session.get("workspace", {})
        if key is None:
            key = request.headers.get("X-Workspace-Document", session.get("workspace_last"))
        if not isinstance(key, str) or key not in active:
            abort(409)
        owner, page, refs = active[key]
        if user() != owner or authorize(page, refs) is not True:
            abort(403)
        document = services.document(owner, page, refs)
        if document is None:
            abort(403)
        if document.table and document.table.revision != document.revision:
            abort(409)
        scope = PAGES[page][1].get("panes", {}).get(refs.get("pane")) or page
        local = made_here(services.field.behind_proxy)
        capabilities = {**document.capabilities, "madeHere": local,
                        "localOnly": services.field.local_only,
                        "local": local and services.field.local_only}
        capabilities.pop("fixture", None)
        disabled = {}
        for name, slot in book.owners.items():
            if name in LOCAL:
                continue
            if name not in bound:
                disabled[name] = unavailable + "No installed handler."
            elif name == "context.filter" and document.table is None:
                disabled[name] = "Open a table first."
            elif slot not in {page, scope, "context"} and name != "stop-all" and not (
                slot == "startup" and page == "access"
            ):
                disabled[name] = "Open the command's page first."
        audience = hashlib.sha256(json.dumps([
            owner, key, scope, document.context, document.objects, document.revision,
        ]).encode()).hexdigest()
        access = Access(services.role(), services.host(), capabilities, disabled, audience)
        return key, document, scope, access

    def open_document(route):
        key = secrets.token_urlsafe(18)
        active = session.get("workspace", {})
        while len(active) >= 4:
            active.pop(next(iter(active)))
        active[key] = (user(), route["slug"], route["refs"])
        session["workspace"] = active
        session["workspace_last"] = key
        _, document, scope, access = current(key)
        return dict(documentId=key, revision=document.revision, scope=scope,
                    context=document.context, role=access.role, host=access.host,
                    capabilities=access.capabilities, hasTable=document.table is not None,
                    columns=document.table.fields if document.table else [],
                    rowKey=document.table.row_key if document.table else None,
                    readOnly="file" in route["refs"], names=book.names, route=route,
                    csrf=session["csrf"])

    def table(ref):
        return current(ref)[1].table

    query.register(bp, requires_auth=requires_auth, requires_csrf=csrf, resolve_table=table)
    persistence.register(bp, requires_auth=requires_auth, requires_csrf=csrf,
                         current_user=user, authorize=authorize, recovery=services.recovery,
                         root=services.storage)

    @bp.get("/api/work/commands")
    @requires_auth
    def commands():
        return jsonify(book.registry.snapshot(current()[3]))

    def resolve(event):
        key, document, scope, access = current(event.get("documentId"))
        item = book.registry.resolve(event, access=access, context=document.context,
                                     document_id=key, revision=document.revision)
        return Invocation(user(), key, document, scope, access, item, event["request"])

    @bp.post("/api/work/invoke")
    @requires_auth
    @csrf
    def invoke():
        if not request.is_json or not 0 < (request.content_length or 0) <= 65536:
            abort(400)
        decisions = services.decisions
        token = request.headers.get("X-Workspace-Decision")
        challenge = decisions.take(token) if decisions and token is not None else None
        try:
            event = json.loads(request.get_data(), object_pairs_hook=_unique_keys)
            if not isinstance(event, dict) or not isinstance(event.get("id"), str):
                abort(400)
            call = resolve(event)
        except (ValueError, RecursionError) as error:
            if isinstance(error, ValueError) and str(error) == "unavailable command":
                reason = current(event.get("documentId"))[3].unavailable.get(event["id"])
                return jsonify(error=reason or "Command unavailable."), 403
            return jsonify(error="Invalid or stale command."), 409
        handler = bound.get(event["id"])
        if handler is None:
            return jsonify(error=unavailable + "Local action only."), 403
        if call.command["confirmation"] == "required":
            if decisions is None:
                return jsonify(error=unavailable + "No decision service."), 403
            key = call.decision_key(event["registryRevision"])
            if token is None:
                return jsonify(decision=decisions.issue(key),
                               consequences=consequences(call.command)), 428
            if (request.headers.get("X-Workspace-Confirm") != "true"
                    or not decisions.accepts(challenge, key)):
                return jsonify(error="Decision expired or changed."), 403
            try:
                call = resolve(event)
            except ValueError:
                abort(409)
            if call.decision_key(event["registryRevision"]) != key:
                abort(409)
        elif token is not None:
            abort(403)
        try:
            result = handler(call)
            if event["id"] == "stop-all":
                return result
            withheld = {key for output in call.command["outputs"] for key in output["redact"]}
            return jsonify(id=event["id"], documentId=call.document_id,
                           revision=call.document.revision, outputs=call.command["outputs"],
                           result=_redact(result, withheld))
        except HTTPException:
            raise
        except Exception:
            return jsonify(error="Interrupted. State unknown."), 503

    return open_document
