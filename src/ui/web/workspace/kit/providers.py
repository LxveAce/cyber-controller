"""Resolve workspace references against the authenticated app's current field data."""

import hashlib
import json

from flask import abort, session

from src.ui.web import gate_api

from .decisions import Decisions
from .dispatch import Document, Services
from .query import Table
from .routes import PAGES


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _table(columns, rows):
    fields = [dict(id=key, label=label, type=kind, unit=None, cardinality="one", nullable=False)
              for key, label, kind in columns]
    revision = int(_digest([fields, rows])[:13], 16)
    return Document(revision, "grid", tuple(row["id"] for row in rows),
                    Table(1, revision, "id", fields, rows))


class FieldDocuments:
    def __init__(self, field):
        self.field = field

    def role(self):
        if not self.field.local_only or not gate_api.made_here(self.field.behind_proxy):
            return "viewer"
        try:
            state = gate_api.state()
            if state["locked"] or state["vault"] == "corrupt":
                return "viewer"
            if state["state"] == "unconfigured":
                return "operator"
            if state["state"] == "configured" and self.field.vault() is not None:
                return "operator"
        except Exception:
            return "viewer"
        return "viewer"

    def _devices(self):
        manager = self.field.device_manager
        for device in manager.list_devices():
            choice = manager.stop_selection(device.port)
            if choice is None or manager.get_device(device.port) is not device:
                continue
            yield dict(id=_digest([device.port, choice.generation]), port=device.port,
                       firmware=choice.firmware, connected=device.connected)

    def resolve_port(self, port):
        return next((d["id"] for d in self._devices() if d["port"] == port), None)

    def _sessions(self):
        store = self.field.service("drive_store")
        if store is None:
            abort(503)
        return store.list()

    def authorize(self, page, refs):
        if page not in PAGES or page == "remote":
            return False
        if "pane" in refs and refs["pane"] not in PAGES[page][1].get("panes", {}):
            return False
        if page == "inventory" and refs.keys() <= {"device", "pane"}:
            return "device" not in refs or any(d["id"] == refs["device"] for d in self._devices())
        if page in {"drive", "library"} and refs.keys() <= {"run", "pane"}:
            return "run" not in refs or any(s.id == refs["run"] for s in self._sessions())
        return refs.keys() <= {"pane"}

    def document(self, user, page, refs):
        if user != session.get("user"):
            return None
        if page == "inventory":
            rows = [d for d in self._devices() if refs.get("device", d["id"]) == d["id"]]
            if "device" in refs and not rows:
                return None
            if refs.get("pane"):
                return Document(int(_digest(rows)[:13], 16), "document",
                                tuple(d["id"] for d in rows))
            return _table([("id", "Device", "string"), ("port", "Port", "string"),
                           ("firmware", "Firmware", "string"),
                           ("connected", "Connected", "boolean")],
                          rows)
        if page in {"drive", "library"} and ("run" in refs or not refs.get("pane")):
            rows = [dict(id=s.id, name=s.name, origin=s.origin, state=s.state)
                    for s in self._sessions() if refs.get("run", s.id) == s.id]
            if "run" in refs and not rows:
                return None
            if refs.get("pane"):
                return Document(int(_digest(rows)[:13], 16), "document",
                                tuple(row["id"] for row in rows))
            return _table([("id", "Recording", "string"), ("name", "Name", "string"),
                           ("origin", "Origin", "string"), ("state", "State", "string")], rows)
        rows = list(self._devices())
        context = page if page in {"appearance", "hosts", "packets", "broadcast"} else "document"
        return Document(int(_digest(rows)[:13], 16), context, tuple(d["id"] for d in rows))

    def subjects(self, call):
        """Resolve simple selections. A binding must resolve more complex targets itself."""
        if "port" in call.request:
            identity = self.resolve_port(call.request["port"])
            return (identity,) if identity and identity in call.document.objects else ()
        if call.scope in {"inventory", "drive", "library"}:
            return call.document.objects
        return ()


def mount(app, field):
    from . import routes

    documents = FieldDocuments(field)

    def host():
        if session.get("desktop") and field.local_only and gate_api.made_here(field.behind_proxy):
            return app.extensions.get("cc_workspace_host", "browser")
        return "browser"

    services = Services(field, document=documents.document, role=documents.role, host=host,
                        decisions=Decisions(), subjects=documents.subjects,
                        required=("context.filter",))
    routes.mount(app, requires_auth=field.requires_auth, render=None, services=services,
                 authorize=documents.authorize, resolve_port=documents.resolve_port,
                 enabled=lambda: app.config.get("WORKSPACE_ENABLED") is True)
