"""Send workspace commands in a test the way the browser does.

A Bench holds a signed-in Flask test client on one page. Every send reads the command
snapshot from ``GET /api/work/commands`` and posts to ``POST /api/work/invoke`` with that
snapshot's revision, so a test sees the registry, the parser, the classify step, the review
and the reply serializer the app uses. Nothing is stubbed between the test and the handler.
What a test replaces is the far side of the handler, through ``Services.get``.
"""

from __future__ import annotations

import dataclasses
import secrets
import time
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Literal
from unittest.mock import patch

from src.ui.web.workspace.kit import bindings, commands, envelope, routes
from tests.workspace.test_dispatch import bootstrap, factory, sign_in

INVOKE = "/api/work/invoke"


@dataclass(frozen=True)
class Outcome:
    """What one send came to, in the three states the server has."""

    state: Literal["done", "refused", "unknown"]
    request_id: str = ""
    #: The reply's result as JSON. An offer inside is a mapping with "$offer".
    result: Any = None
    #: The words of the review this send was challenged with, empty when it was not reviewed.
    review: str = ""
    code: str = ""
    reason: str = ""
    field: str | None = None
    again: float | None = None
    expires: float | None = None
    #: The request as posted, and where each field came from when an offer was sent.
    sent: Mapping[str, Any] = dataclasses.field(default_factory=dict)
    sources: Mapping[str, str] = dataclasses.field(default_factory=dict)
    status: int = 0


class Bench:
    def __init__(self, client: Any, page: str):
        self.client = client
        self.page = page
        _, self.boot, _ = bootstrap(client, f"/work/{routes.PAGES[page][0]}/{page}")
        with client.session_transaction() as session:
            self.csrf = session["csrf"]
        self.document = self.boot["documentId"]

    def get(self, path: str):
        return self.client.get(path, headers={"X-Workspace-Document": self.document})

    def snapshot(self) -> Mapping[str, Any]:
        return self.get("/api/work/commands").json

    def send(self, what: str | Mapping[str, Any], /, *, confirm: bool = True,
             request_id: str | None = None, **fields: Any) -> Outcome:
        """Send a command by id, or an offer taken from an earlier result. ``fields`` fill
        the request by wire name, or the offer's open fields. A field the offer fixes cannot
        be given again here: that is a TypeError in the test, not a silent override. A
        reviewed command is challenged first: the review is recorded, and the confirmation
        is sent unless ``confirm`` is false."""
        if isinstance(what, str):
            id, fixed = what, {}
        else:
            id, fixed = what["$offer"], dict(what["fixed"])
        if fixed.keys() & fields.keys():
            raise TypeError(f"the offer fixes {sorted(fixed.keys() & fields.keys())}")
        snapshot = self.snapshot()
        item = next((c for c in snapshot["commands"] if c["id"] == id), None)
        schema = item["requestSchema"] if item else {}
        request = {key: None for key in schema} | fixed | fields
        sources = {key: "fixed" if key in fixed else "edit" if key in fields else "default"
                   for key in request}
        request_id = request_id or secrets.token_hex(8)
        event = dict(id=id, registryRevision=snapshot["revision"], documentId=self.document,
                     revision=self.boot["revision"], request=request)
        headers = {"X-CSRF-Token": self.csrf, envelope.REQUEST_HEADER: request_id}
        reply = self.client.post(INVOKE, json=event, headers=headers)
        review = ""
        if reply.status_code == 428:
            review = reply.json["consequences"]
            if not confirm:
                return Outcome("refused", reply.json["requestId"], review=review,
                               reason="Not confirmed.", sent=request, sources=sources,
                               status=428)
            reply = self.client.post(INVOKE, json=event, headers=headers | {
                "X-Workspace-Decision": reply.json["decision"], "X-Workspace-Confirm": "true"})
        body = reply.json or {}
        common = dict(request_id=body.get("requestId", ""), review=review, sent=request,
                      sources=sources, status=reply.status_code)
        if reply.status_code == 200 and "result" in body:
            return Outcome("done", result=body["result"], again=body.get("again"),
                           expires=body.get("expires"), **common)
        if body.get("refused"):
            return Outcome("refused", code=body.get("code", ""), reason=body.get("error", ""),
                           field=body.get("field"), **common)
        return Outcome("unknown", reason=body.get("error", ""), **common)

    def description(self) -> Mapping[str, Any]:
        """The description the browser would draw this page from."""
        return self.get("/api/work/describe?page=" + self.page).json

    def unseen(self) -> list[Mapping[str, Any]]:
        """``GET /api/work/outcomes`` for this user."""
        return self.get("/api/work/outcomes").json["unseen"]

    def acknowledge(self, *request_ids: str) -> list[str]:
        reply = self.client.post("/api/work/outcomes/seen", json={"requestIds": list(request_ids)},
                                 headers={"X-CSRF-Token": self.csrf})
        return reply.json["seen"]


def _open_specimen(module):
    """The specimen commands with the fixture gate lifted, so the app's own registry and
    endpoint serve them as they would a production command."""
    found = COLLECT(module)
    if not module.__name__.endswith(".specimen"):
        return found
    return tuple(dataclasses.replace(declared, needs=()) for declared in found)


COLLECT = commands.collect


@contextmanager
def workspace_app(*, specimen: bool = True, outcomes: bool = True, clock=time.time):
    """The real app with its workspace served. With *outcomes* the record of started acts is
    one this test holds, on *clock*; without it, the one the service composition mounts."""
    mount = routes.mount
    record = envelope.Outcomes(clock) if outcomes else None

    def mounted(app, *, services, **kwargs):
        if record is not None:
            services = dataclasses.replace(services, outcomes=record)
        mount(app, services=services, **kwargs)

    with (patch.object(routes, "mount", mounted),
          patch.object(bindings.commands, "collect", _open_specimen if specimen else COLLECT),
          factory() as app):
        app.config["WORKSPACE_ENABLED"] = True
        app.extensions["cc_test_outcomes"] = record
        yield app


def signed_in(app, page: str) -> Bench:
    client, _ = sign_in(app)
    return Bench(client, page)
