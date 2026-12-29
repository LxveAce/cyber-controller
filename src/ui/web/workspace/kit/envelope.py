"""What a reply from POST /api/work/invoke looks like, and the record of acts that started.

The core still writes every reply. This module only adds keys to it after the fact, from one
hook on the blueprint, so the core's own lines stay as they are.
"""

from __future__ import annotations

import logging
import re
import secrets
import threading
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any, Literal

from flask import abort, current_app, jsonify, request, session
from werkzeug.exceptions import Conflict, HTTPException

from . import failure_text

REQUEST_HEADER = "X-Workspace-Request"
REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")
INVOKE = "workspace.invoke"

# Refusal codes. The status is the one the core answers with today for the same case.
WHY = {
    "invalid": 400,      # the request does not parse; `field` names the wire field
    "denied": 403,       # role, host or capability
    "missing": 404,      # the thing named is not there
    "stale": 409,        # the document or registry revision moved
    "conflict": 409,     # the thing is there but in the wrong state
    "regraded": 409,     # the line reads at another grade than the id that was pressed
    "rate": 429,         # the limiter
    "closed": 410,       # the document was closed
    "unavailable": 503,  # a service the command needs is absent; nothing ran
}

Outcome = Literal["done", "refused", "unknown"]


# Reply bodies. The first keys of each are the core's and are not touched; the keys after
# "and" are added here.
#
#   done      200  id, documentId, revision, outputs, result
#                  and requestId, type, again?, expires?
#   review    428  decision, consequences, withheld
#                  and requestId
#   refused   4xx  error, refused, reopen?
#                  and requestId, code, field?
#   unknown   503  error, interrupted
#                  and requestId
#
# `withheld` in a review names the request fields the command declares as a Secret, which the
# page leaves out of the review it draws. It is empty for a command that declares none.
# `revision` in a done reply is the server's document revision, the one the core put there.
# `requestId` is the request header echoed back, or a server-made id when the header was
# absent or malformed, so a page built before this change loses nothing.

# A refusal the core wrote without a code takes one from its status. The core's 503 refusal
# is the closing app: nothing ran.
CODE_OF_STATUS = {400: "invalid", 401: "denied", 403: "denied", 404: "missing", 409: "conflict",
                  410: "closed", 413: "invalid", 429: "rate", 503: "unavailable"}


def _own() -> dict:
    """What this module keeps for one request, held on the request object itself. `flask.g`
    belongs to the application context, which a request made while another is being served
    can share, and a handler that calls an older view copies the environ with all it holds.
    Under either, one request's id and extras would answer for another."""
    served = request._get_current_object()
    try:
        return served.cc_workspace
    except AttributeError:
        served.cc_workspace = {}
        return served.cc_workspace


def attach(extras: dict) -> None:
    """Keep the adapter's extras for this request until the hook runs."""
    _own().setdefault("extras", {}).update(
        {key: value for key, value in extras.items() if value is not None})


def request_id() -> str:
    """This request's id, made when the header gave none."""
    own = _own()
    if "id" not in own:
        sent = request.headers.get(REQUEST_HEADER, "")
        own["id"] = sent if REQUEST_ID.fullmatch(sent) else secrets.token_urlsafe(12)
    return own["id"]


def before_invoke() -> None:
    """Read REQUEST_HEADER for this request. A missing or malformed one is replaced, never
    refused."""
    if request.endpoint == INVOKE:
        request_id()


def after_invoke(response):
    """Add the keys below the line. Applies only to POST /api/work/invoke with a JSON body.
    A refusal without a code gets one from its status by CODE_OF_STATUS, so every refusal has
    one whether or not its handler is declared."""
    if request.endpoint != INVOKE or not response.is_json:
        return response
    body = response.get_json(silent=True)
    if not isinstance(body, dict):
        return response
    extras = _own().get("extras", {})
    body["requestId"] = request_id()
    if response.status_code == 200 and "result" in body:
        body.update({key: extras[key] for key in ("type", "again", "expires") if key in extras})
    elif body.get("refused"):
        body["code"] = (extras.get("code") or ("closed" if body.get("reopen") else None)
                        or ("stale" if body.get("stale") else None)
                        or CODE_OF_STATUS.get(response.status_code, "invalid"))
        if extras.get("field"):
            body["field"] = extras["field"]
    response.set_data(current_app.json.dumps(body))
    return response


@dataclass
class Entry:
    """Changed in place under the Outcomes lock, so an act's finish lands in its own entry."""
    request_id: str
    user: str
    document_id: str
    command: str
    label: str
    lane: Literal["act", "stop"]
    state: Literal["running", "done", "refused", "unknown"]
    started: float
    finished: float | None
    reason: str | None
    seen: bool
    released: bool = False

    def wire(self) -> dict:
        return {**({"released": True} if self.released else {}),
                "requestId": self.request_id, "id": self.command, "label": self.label,
                "documentId": self.document_id, "lane": self.lane, "state": self.state,
                "started": self.started, "finished": self.finished, "reason": self.reason}


PER_DOCUMENT = 64
PER_USER = 256
UNKNOWN = "The command may have run. Check its result before trying again."
WITHHELD = "[withheld]"
# The attributes the core reads from a bound callable.
CARRIED = ("classify", "subjects", "review", "classification_error", "secret_fields",
           "follows_safety")


class Outcomes:
    """The outcome of every act the server started, for the page that may no longer be there
    to hear it. In memory, for this run of the app.

    An entry is made when the core calls the handler, which is after the limiter, classify and
    an accepted review. A request refused before that never started and is not listed. Reads
    are not listed. STOP ALL does not pass through a handler and is not listed.

    Bounds: PER_DOCUMENT ended entries for one document and PER_USER for one user. When
    full, the oldest seen entry goes first. If none is seen, the oldest unseen one goes and
    `dropped` for that user rises by one, so the loss is counted and can be shown. A running
    entry is never taken and does not count. There is one for each request being served and
    none besides: `act` reserves inside its protected block and its one exit ends the entry
    whatever failed. An exception injected into a thread between two instructions is outside
    what a Python function can guarantee.

    A request id names one act: while its act runs, and while its entry is kept, the same
    user's id is refused.

    Limits. A handler's return is taken as the act's end, so a handler that handed back work
    to run later would be marked done before that work ran; none does today. And an entry is
    marked done when the handler returns, so a reply the core then fails to serialise leaves
    a done entry beside a failed reply.
    """

    def __init__(self, now: Callable[[], float], on_stop: Callable[[str], None] | None = None):
        self._on_stop = on_stop
        self._now = now
        self._lock = threading.Lock()
        self._entries: dict[tuple[str, str], Entry] = {}
        self._running: set[tuple[str, str]] = set()
        self._dropped: dict[str, int] = {}

    def recording(self, handler: Callable, lane_of: Callable[[dict], str]) -> Callable:
        """Wrap one bound callable. The wrapper makes the entry, calls through, and closes
        the entry on each of the core's three ways out: a return is done, an HTTPException is
        refused with its description, anything else is unknown."""
        return _Recorded(self, handler, lane_of)

    @contextmanager
    def act(self, invocation, lane: str, withhold: Callable[[str], str] | None = None):
        """The one lifecycle of a recorded act; its body is the handler. The id is reserved
        and the entry made inside it, and a reused id is refused there. However the body
        leaves, `_close` ends the entry once: done on a return, refused with the reason
        *withhold* gives on an HTTPException, unknown on anything else."""
        key = entry = None
        state, reason = "unknown", UNKNOWN
        try:
            key, entry = self._start(invocation, lane)
            try:
                result = {}
                yield result
            except HTTPException as error:
                state, reason = "refused", error.description
                raise
            else:
                state, reason = "done", None
        finally:
            if entry is not None:
                self._close(key, entry, state, reason,
                            withhold if state == "refused" and reason is not None else None,
                            state == "done" and result.get("released", False))
                if lane == "stop" and self._on_stop is not None:
                    self._on_stop(entry.label)

    def _start(self, invocation, lane) -> tuple[tuple[str, str], Entry]:
        """Reserve the id and make its entry, or refuse an id this user has running or kept:
        nothing is replaced and nothing runs twice. `_close` gives the id back."""
        key = (invocation.user, request_id())
        entry = Entry(key[1], invocation.user, invocation.document_id,
                      invocation.command["id"], invocation.command["label"], lane, "running",
                      self._now(), None, None, False)
        with self._lock:
            if key in self._running or key in self._entries:
                attach({"code": "conflict"})
                raise Duplicate()
            self._running.add(key)
            self._entries[key] = entry
        return key, entry

    def _close(self, key, entry, state, reason, withhold, released=False) -> None:
        """End *entry* as *state* and give its id back. The state is known from how the act
        left; only the time and a refusal's withheld reason can fail. Each is read on its
        own, and a failure is logged by where it happened and gives a fallback: the start
        time, since the act ended no earlier, and the withheld marker, never the raw reason.
        Ending under the lock comes last and cannot fail, so no entry outlives its request."""
        finished = entry.started
        kept = WITHHELD if withhold is not None else reason
        try:
            finished = _guarded("clock", self._now, finished)
            if withhold is not None:
                kept = _guarded("withhold", lambda: withhold(reason), kept)
        finally:
            with self._lock:
                self._running.discard(key)
                if entry.state == "running":
                    entry.released = released
                    self._end(entry, state, finished, kept)

    def _end(self, entry, state, finished, reason) -> None:
        """Under the lock. The bound counts ended entries, so room is made while this entry
        is still running and cannot be taken."""
        self._make_room(entry.user, entry.document_id)
        entry.state, entry.finished, entry.reason = state, finished, reason

    def _make_room(self, user: str, document_id: str) -> None:
        for bound, held in (
            (PER_DOCUMENT, lambda e: e.user == user and e.document_id == document_id),
            (PER_USER, lambda e: e.user == user),
        ):
            keys = [key for key, entry in self._entries.items()
                    if held(entry) and entry.state != "running"]
            while len(keys) >= bound:
                seen = [key for key in keys if self._entries[key].seen]
                victim = seen[0] if seen else keys[0]
                if not seen:
                    self._dropped[user] = self._dropped.get(user, 0) + 1
                del self._entries[victim]
                keys.remove(victim)

    def unseen(self, user: str) -> tuple[Entry, ...]:
        """Entries of this user that no page has acknowledged, oldest first, across all of
        the user's documents, since the next page may have another document id."""
        with self._lock:
            return tuple(replace(entry) for entry in self._entries.values()
                         if entry.user == user and not entry.seen)

    def dropped(self, user: str) -> int:
        with self._lock:
            return self._dropped.get(user, 0)

    def acknowledge(self, user: str, request_ids: list[str]) -> list[str]:
        """Mark seen. Gives back the ids it marked. Skip running acts and unknown ids,
        including those of other users. A second call for the same id changes nothing."""
        marked = []
        with self._lock:
            for request_id in dict.fromkeys(request_ids):
                entry = self._entries.get((user, request_id))
                if entry is not None and entry.state != "running" and not entry.seen:
                    entry.seen = True
                    marked.append(request_id)
        return marked


class Duplicate(Conflict):
    description = "This request was already sent. Check its result before you send it again."


class _Recorded:
    """A bound callable as Outcomes.recording gives it. The attributes in CARRIED are read
    from the wrapped callable when the core asks, so one set on it after binding is still
    seen."""

    def __init__(self, outcomes: Outcomes, handler: Callable, lane_of: Callable[[dict], str]):
        self._outcomes = outcomes
        self._handler = handler
        self._lane_of = lane_of

    def __getattr__(self, name):
        if name in CARRIED:
            return getattr(self._handler, name)
        raise AttributeError(name)

    def __call__(self, invocation):
        lane = self._lane_of(invocation.command)
        if lane == "read":
            return self._handler(invocation)
        # A declared command's reason may hold its request's text: it is kept withheld.
        withhold = getattr(self._handler, "__dict__", {}).get("withhold")
        with self._outcomes.act(invocation, lane, withhold and (
                lambda reason: withhold(reason, invocation))) as outcome:
            result = self._handler(invocation)
            if lane == "stop" and isinstance(result, dict) and result.get("released") is True:
                run = invocation.request.get("runId")
                outcome["released"] = bool(run and result.get("runId") == run)
            return result


def _guarded(where: str, read: Callable[[], Any], fallback: Any) -> Any:
    """*read*, or *fallback* with one log line saying where it failed and never what the
    error said."""
    try:
        return read()
    except Exception as error:
        logging.getLogger(__name__).error("Workspace outcome record: %s failed\n%s", where,
                                          failure_text.where(error))
        return fallback


def wrap_all(bound: dict[str, Callable], outcomes: Outcomes, lane_of: Any) -> dict[str, Callable]:
    """Applied once to everything Catalogue.bind returns, hand-written and declared alike."""
    return {id: outcomes.recording(handler, lane_of) for id, handler in bound.items()}


def register(bp, *, book, outcomes, requires_auth, requires_csrf, snapshot):
    """The hooks and the three routes this module adds to the workspace blueprint. *snapshot*
    gives the signed-in viewer's command snapshot by the rules of GET /api/work/commands."""
    from .routes import PAGES

    bp.before_request(before_invoke)
    bp.after_request(after_invoke)

    def user():
        return session.get("user") or abort(401)

    @bp.get("/api/work/describe")
    @requires_auth
    def work_describe():
        pages = request.args.getlist("page")
        if set(request.args) != {"page"} or len(pages) != 1 or pages[0] not in PAGES:
            abort(404)
        response = jsonify(book.description(pages[0], snapshot()))
        response.cache_control.no_store = True
        return response

    @bp.get("/api/work/outcomes")
    @requires_auth
    def work_outcomes():
        name = user()
        unseen = [entry.wire() for entry in outcomes.unseen(name)] if outcomes else []
        response = jsonify(version=1, unseen=unseen,
                           dropped=outcomes.dropped(name) if outcomes else 0)
        response.cache_control.no_store = True
        return response

    @bp.post("/api/work/outcomes/seen")
    @requires_auth
    @requires_csrf
    def work_outcomes_seen():
        body = request.get_json(silent=True)
        ids = body.get("requestIds") if isinstance(body, dict) and body.keys() == {"requestIds"} \
            else None
        if (not isinstance(ids, list) or len(ids) > PER_USER
                or not all(isinstance(id, str) and REQUEST_ID.fullmatch(id) for id in ids)):
            abort(400, description="Send the request ids that were shown.")
        return jsonify(seen=outcomes.acknowledge(user(), ids) if outcomes else [])
