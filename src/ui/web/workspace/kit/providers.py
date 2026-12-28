"""Resolve workspace references against the authenticated app's current field data."""

import hashlib
import json
import logging
import time
from dataclasses import replace

from flask import abort, session

from src.core.alerts.notices import tell
from src.core.redaction import Known, redact
from src.ui.web import gate_api

from .dispatch import Document, Services
from .place_resources import Places, Reviews
from .query import Table
from .registry import read_manifest
from .routes import PAGES, ROOT

RECORDING_PAGES = ("drive", "library")


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def port_status(manager, device):
    port = device["port"]
    connected, owned = manager.connection_ownership(port, "web")
    # Devices without a managed serial link supply their own connection state.
    if not owned and manager.get_connection(port) is None:
        connected = device["connected"]
    return dict(connected=connected, web_owned=owned, reserved=manager.port_arbiter.is_reserved(port))


def board_id(port, generation):
    """The workspace's name for the board of *generation* on *port*. A board put on the port in
    its place, or a firmware chosen for it, has another generation and so another name."""
    return _digest([port, generation])


def firmware_target(port, generation, usb):
    """Bind USB details to a firmware decision separately from the shared row ID."""
    return _digest([port, generation, usb])


def _table(columns, rows):
    fields = [dict(id=key, label=label, type=kind, unit=None, cardinality="one", nullable=False)
              for key, label, kind in columns]
    revision = int(_digest([fields, rows])[:13], 16)
    return Document(revision, "grid", tuple(row["id"] for row in rows),
                    Table(1, revision, "id", fields, rows))


# Viewers read Remote status without port names. Every other Remote command is for operators.
REMOTE_ROLES = frozenset({"operator", "viewer"})


class FieldDocuments:
    def __init__(self, field, captures=None):
        self.field = field
        self.captures = captures
        self.places = Places(self)
        self.local_reads = {}

    def map_bindings(self):
        """Only installed local map handlers can opt a READ into offline delivery."""
        panels = ["view", "time", "walk", "layers", "base", "exchange", "picture", "plan",
                  "fence", "repeat", "mission", "area", "online"]
        splits = ["wifi", "ble", "targets", "sensing", "spectrum", "aircraft", "lora",
                  "hosts", "drive", "packets"]
        for name in panels + ["split_" + page for page in splits]:
            path = ROOT / "handlers" / f"wire_place_{name}.json"
            if not path.is_file():
                continue
            for binding in read_manifest(path)["bindings"]:
                if binding["classes"] == ["READ"]:
                    scope = binding["scope"]
                    self.local_reads.setdefault(scope, {})["placeRead." + binding["id"]] = True
                elif name == "online" and binding["scope"] == "map-files":
                    self.places.online_commands.add(binding["id"])

    def _map(self, refs):
        if "pane" in refs and refs["pane"] not in PAGES["map"][1]["panes"]:
            return None
        versions = {}
        for kind, token in refs.items():
            if kind == "pane":
                continue
            ref = self.places.resolve(kind, token)
            if ref is None:
                return None
            versions[kind] = ref.version
        revision = int(_digest(["map", refs, versions])[:13], 16)
        return Document(revision, "document" if "pane" in refs else "map",
                        tuple(refs[key] for key in sorted(versions)))

    def role(self):
        return self.read_role() or "viewer"

    def read_role(self) -> str | None:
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
            logging.getLogger(__name__).exception("Could not read workspace access state")
            return None
        return "viewer"

    def _devices(self):
        manager = self.field.device_manager
        for device in manager.list_devices():
            choice = manager.stop_selection(device.port)
            if choice is None or manager.get_device(device.port) is not device:
                continue
            identity = board_id(device.port, choice.generation)
            yield dict(id=identity, port=device.port,
                       firmware=choice.firmware, connected=device.connected)

    def boards(self):
        """The registered boards for the device picker. The link says what the app knows of
        each one's connection: a board at its Dead Man's Switch prompt takes no command."""
        manager = self.field.device_manager
        rows = []
        for device in self._devices():
            gated = manager.gate(device["port"]) is not None
            link = "At its gate" if gated else "Connected" if device["connected"] else \
                "Not connected"
            rows.append(dict(device, label=device["port"] + " · " + (
                device["firmware"] or "Unknown firmware"), link=link, gated=gated))
        return rows

    def resolve_port(self, port):
        return next((d["id"] for d in self._devices() if d["port"] == port), None)

    def _sessions(self, page):
        store = self.field.service("drive_store")
        if store is None:
            abort(503)
        if page == "library":
            return store.catalogue()
        return store.list(), {}

    def _capture(self, ref):
        """A capture this operator opened, while its document is open at the same revision."""
        user = session.get("user")
        found = self.captures and self.role() == "operator" and self.captures.find(user, ref)
        if not found or found[1].fields_unavailable:
            return None
        owner, _ = found
        if not self._current_opener(owner):
            return None
        return self.captures.renew(owner, ref)

    def _current_opener(self, owner):
        user, key, revision = owner
        opener = session.get("workspace", {}).get(key)
        if not opener or opener[0] != user or opener[1] != "packets" or "file" in opener[2]:
            return False
        current = self.document(user, opener[1], opener[2])
        return current is not None and current.revision == revision

    def open_files(self):
        """List accessible references without renewing any capture's idle timeout."""
        from ..handlers import wire_frames

        if self.captures is None:
            return []
        user = session.get("user")
        with self.captures.lock:
            self.captures.expire(wire_frames.monotonic())
            views = [(owner, ref) for (owner, ref), capture in self.captures.views.items()
                     if owner[0] == user and not capture.fields_unavailable]
        return [ref for owner, ref in views if self._current_opener(owner)]

    def authorize(self, page, refs):
        if page not in PAGES:
            return False
        if "pane" in refs and refs["pane"] not in PAGES[page][1].get("panes", {}):
            return False
        if page == "map":
            return self._map(refs) is not None
        if page == "remote":
            return self.role() in REMOTE_ROLES and refs.keys() <= {"device"} and (
                "device" not in refs or any(d["id"] == refs["device"] for d in self._devices()))
        if page == "packets" and "file" in refs:
            if refs.keys() - {"file", "pane"} or refs.get("pane", "protocols") != "protocols":
                return False
            return self._capture(refs["file"]) is not None
        if page in {"inventory", "firmware"} and refs.keys() <= {"device", "pane"}:
            return "device" not in refs or any(d["id"] == refs["device"] for d in self._devices())
        if page in {"drive", "library"} and refs.keys() <= {"run", "pane"}:
            if "run" not in refs:
                return True
            sessions, unreadable = self._sessions(page)
            return refs["run"] in unreadable or any(s.id == refs["run"] for s in sessions)
        return refs.keys() <= {"pane"}

    def document(self, user, page, refs):
        if user != session.get("user"):
            return None
        document = self._document(page, refs)
        scope = PAGES[page][1].get("panes", {}).get(refs.get("pane"))
        reads = {**self.local_reads.get(page, {}), **self.local_reads.get(scope, {})}
        if reads and document:
            return replace(document, capabilities={**document.capabilities, **reads})
        return document

    def _document(self, page, refs):
        if page == "map":
            return self._map(refs)
        if page == "inventory":
            rows = [d for d in self._devices() if refs.get("device", d["id"]) == d["id"]]
            for row in rows:
                row.update(port_status(self.field.device_manager, row))
            if "device" in refs and not rows:
                return None
            if refs.get("pane"):
                return Document(int(_digest(rows)[:13], 16), "document",
                                tuple(d["id"] for d in rows))
            return _table([("id", "Device", "string"), ("port", "Port", "string"),
                           ("firmware", "Firmware", "string"),
                           ("connected", "Connected", "boolean")],
                          rows)
        if page in RECORDING_PAGES and ("run" in refs or not refs.get("pane")):
            # A session is named by whoever recorded it, so its name is masked as the library's
            # own replies mask it.
            sessions, unreadable = self._sessions(page)
            rows = [dict(id=s.id, name=redact(s.name, Known()).text, origin=s.origin, state=s.state)
                    for s in sessions if refs.get("run", s.id) == s.id]
            rows.extend(dict(id=key, name=key, origin="unknown", state="unreadable")
                        for key in sorted(unreadable) if refs.get("run", key) == key)
            if "run" in refs and not rows:
                return None
            if refs.get("pane"):
                return Document(int(_digest(rows)[:13], 16), "document",
                                tuple(row["id"] for row in rows))
            return _table([("id", "Recording", "string"), ("name", "Name", "string"),
                           ("origin", "Origin", "string"), ("state", "State", "string")], rows)
        if page == "packets" and "file" in refs:
            capture = self._capture(refs["file"])
            if capture is None:
                return None
            table = capture.table(refs["file"])
            return Document(table.revision, "grid", (refs["file"],), table)
        if page in {"remote", "firmware"}:
            # Firmware opened for one board, as Inventory links it, reaches that board alone.
            rows = [d for d in self._devices() if refs.get("device", d["id"]) == d["id"]]
            if "device" in refs and not rows:
                return None
            if page == "firmware":
                # Firmware work does not use the app's connection to a board, and its reads and
                # jobs close it. A closed connection must not make the next reviewed start stale.
                counted = [{k: v for k, v in d.items() if k != "connected"} for d in rows]
            else:
                counted = rows
            return Document(int(_digest(counted)[:13], 16), "document",
                            tuple(d["id"] for d in rows))
        rows = list(self._devices())
        context = page if page in {"appearance", "hosts", "packets", "broadcast"} else "document"
        return Document(int(_digest(rows)[:13], 16), context, tuple(d["id"] for d in rows))

    def subjects(self, call):
        """Resolve simple selections. A binding must resolve more complex targets itself."""
        if call.request.keys() == {"port"}:
            port = call.request["port"]
            identity = self.resolve_port(port)
            if call.command["handler"] in {"inventory.connect", "inventory.disconnect"}:
                if identity in call.document.objects:
                    return (identity,)
                if identity or session["workspace"][call.document_id][2].get("device"):
                    abort(403)
                # A scan doesn't register a board. Bind consent to the same visible USB
                # device at confirmation without sending its serial number to the browser.
                if call.command["handler"] == "inventory.connect":
                    for device in self.field.device_manager.scan_ports():
                        if device.port == port:
                            return (_digest([port, device.vid, device.pid, device.serial_number]),)
                abort(400, description="Choose a known port.")
            return (identity,) if identity and identity in call.document.objects else ()
        return ()


def mount(app, field):
    from ..handlers.logimport import PICKS
    from ..handlers.wire_frames import Captures
    from . import development, envelope, routes, staging

    def retire(login, document):
        try:
            links = field.loaded_service("handheld_logs")
        except RuntimeError:
            # A failed builder has no client. Local copies still need their cleanup.
            logging.getLogger(__name__).warning("Handheld links unavailable during cleanup.")
            return
        if links is not None:
            links.revoke(login, document)

    app.extensions["cc_staged"] = staging.Store(retire=retire, alternatives=PICKS)

    captures = Captures()
    documents = FieldDocuments(field, captures)
    app.extensions["cc_places"] = documents.places

    def extend(bp):
        development.register(bp, requires_auth=field.requires_auth)
        documents.places.register(bp, field)

    def host():
        if session.get("desktop") and field.local_only and gate_api.made_here(field.behind_proxy):
            return app.extensions.get("cc_workspace_host", "browser")
        return "browser"

    def on_stop(label):
        tell(getattr(field, "notices", None), "event", "stop", label)

    services = Services(field, document=documents.document, role=documents.read_role, host=host,
                        table_pages=("inventory", *RECORDING_PAGES),
                        decisions=Reviews(), subjects=documents.subjects,
                        required=("context.filter",), captures=captures, boards=documents.boards,
                        open_files=documents.open_files, outcomes=envelope.Outcomes(time.time, on_stop))
    routes.mount(app, requires_auth=field.requires_auth, render=None, services=services,
                 authorize=documents.authorize, resolve_port=documents.resolve_port,
                 enabled=lambda: development.served(app.config),
                 opens=lambda: development.opens(app.config),
                 extend=extend)
    documents.map_bindings()
