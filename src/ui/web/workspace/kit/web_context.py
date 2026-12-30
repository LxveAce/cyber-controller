"""Where a declared handler meets the web layer: what it is given and what it may ask for.

`Invocation` in dispatch.py is not changed. `Call` is built from it inside the adapter, so
the decision key and the audit line are computed from the same fields as today. The services
a handler may ask for are methods of `dispatch.Services`, which call the functions here.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from flask import current_app

from src.ui.web.field_wiring import Stopped, not_admitted

from .commands import FILE_GONE, Board, FileRef, Refused, withhold

S = TypeVar("S")


@dataclass(frozen=True)
class Service(Generic[S]):
    """A service a handler may ask for by name. `extension` is its key in the app's
    extensions. `words` finish the sentence "The ... is unavailable."."""
    extension: str
    words: str


RECON: Service[Any] = Service("cc_recon", "survey service")
OBSERVED: Service[Any] = Service("cc_observed", "live table")
ANALYZERS: Service[Any] = Service("cc_analyzers", "live analysis")
# Files a person staged in a document. `find(user, document_id, key)` gives a FileRef or None.
STAGED: Service[Any] = Service("cc_staged", "file store")


@dataclass(frozen=True)
class Call:
    """Everything a declared handler is given besides its parsed request."""
    user: str
    document_id: str
    document: Any
    revision: int               # the server's document revision, never the page's display one
    access: Any
    scope: str
    boards: tuple[Board, ...]   # the connected boards of this document, resolved once
    subjects: tuple[str, ...]
    services: Any               # dispatch.Services
    network_stops: Any
    command: dict               # the registry item that was pressed
    held: tuple[str, ...] = ()  # the request's own Line and Secret values, see `withhold`
    stopped: Stopped = not_admitted

    def audit(self, action: str, **facts: str) -> None:
        """One audit line through the same writer the core uses, with this command's id."""
        self.services.field.audit(withhold(action, self.held), workspace_command=self.command["id"],
                                  scope=self.scope, subjects=self.subjects,
                                  **withhold(facts, self.held))


def extension(service: Service[S]) -> S:
    """The app's extension, or Refused("unavailable", "The <words> is unavailable.")."""
    found = current_app.extensions.get(service.extension)
    if found is None:
        raise refuse_missing(service)
    return found


def boards_of(rows: list[dict], document: Any) -> tuple[Board, ...]:
    """The boards of the device picker this document holds that can take a command now."""
    held = set(document.objects)
    return tuple(Board(row["id"], row["port"], row.get("firmware")) for row in rows
                 if row.get("id") in held and row.get("connected") and not row.get("gated"))


def board_at(boards: tuple[Board, ...], port: str, field: str | None = None) -> Board:
    found = next((board for board in boards if board.port == port), None)
    if found is None:
        raise Refused("missing", "Choose a connected board.", field=field)
    return found


def staged(store: Any, user: str, document_id: str, key: str, **scope) -> FileRef:
    found = store.find(user, document_id, key, **scope)
    if not isinstance(found, FileRef):
        raise Refused("missing", FILE_GONE)
    return found


def call_of(invocation: Any, services: Any, held: tuple[str, ...] = ()) -> Call:
    """Build the Call from the core's Invocation. Reads nothing the core did not already
    read, and resolves the document's boards once."""
    return Call(
        user=invocation.user, document_id=invocation.document_id,
        document=invocation.document, revision=invocation.document.revision,
        access=invocation.access, scope=invocation.scope,
        boards=services.boards_of(invocation.document), subjects=invocation.subjects,
        services=services, network_stops=invocation.network_stops,
        command=invocation.command, held=held, stopped=invocation.stopped,
    )


def refuse_missing(service: Service[Any]) -> Refused:
    return Refused("unavailable", f"The {service.words} is unavailable.")


Handler = Callable[[Call, Any], Any]
