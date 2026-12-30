"""Scanner boards, survey previews and hub membership."""

import logging
from functools import wraps

from flask import request, session

from src.core import local_paths
from src.core.field.codec import Page
from src.core.field.files import LiveRing
from src.core.qmnode import controls, planner, wire
from src.core.qmnode.link import OWNER
from src.core.qmnode.run import OWNED_ELSEWHERE
from src.integrations.quartermaster import firmware
from src.ui.web import field_wiring, gate_api


def _invalid(message):
    return {"error": "invalid", "message": message}, 400


def _unavailable():
    return {"error": "unavailable", "message": "Scanner service unavailable."}, 503


def _result(answer):
    return answer, 200 if answer["ok"] else 409


def _boards(registry, version):
    stats = {}
    rows = []
    for node in registry.snapshot(stats=stats):
        row = node.to_json()
        health = row.get("health")
        if health and health["last_sweep_ms"] is None:
            for key in ("uptime_ms", "sweeps", "networks", "devices", "board_dropped"):
                health[key] = None
        row["stats"] = stats.get(node.id)
        row["firmware_status"] = registry.firmware_status(node.id, version)
        rows.append(row)
    return rows


def _body(view):
    @wraps(view)
    def read(**params):
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return _invalid("Send a JSON object.")
        if type(data.get("confirm", False)) is not bool:
            return _invalid("Confirmation must be true or false.")
        return view(data, **params)
    return read


def _options(data):
    country = data.get("country", "US")
    bands = data.get("bands", ["2.4", "5"])
    ble = data.get("ble", False)
    if (not isinstance(country, str) or type(ble) is not bool or not isinstance(bands, list)
            or any(band not in ("2.4", "5") for band in bands)):
        return None
    options = {"country": country.strip().upper() or "US", "bands": bands, "ble": ble}
    if "nodes" in data:
        ids = data["nodes"]
        if not isinstance(ids, list) or not all(isinstance(key, str) for key in ids):
            return None
        options["nodes"] = ids
    return options


def register(app, ctx):
    links = ctx.service("qm_links")
    events = LiveRing(500)
    registry = None

    def load_registry():
        # The first lookup reads settings. Only a deliberate request may do that.
        nonlocal registry
        registry = ctx.service("node_registry")
        return registry

    def local_request(what):
        def decorate(view):
            @gate_api.refusals
            @wraps(view)
            def check():
                gate_api.asked_here(ctx.local_only, ctx.behind_proxy, what)
                return view()
            return check
        return decorate

    def on_record(port, source, record, received_at):
        if source is None:
            return
        if isinstance(record, wire.Relayed):
            record = record.record
        if isinstance(record, wire.Ack):
            detail = f"{record.command} {record.result} {record.detail}".strip()
        elif isinstance(record, wire.Note):
            detail = record.text
        elif isinstance(record, (wire.Hello, wire.Status)):
            detail = record.state
        else:
            return
        events.add({"at": received_at, "id": source.id,
                    "kind": type(record).__name__, "detail": detail})

    if links is not None:
        links.on_record(on_record)

    @app.route("/api/scanners/state")
    @ctx.requires_auth
    def scanners_state():
        nonlocal registry
        if registry is None:
            try:
                registry = ctx.loaded_service("node_registry")
            except RuntimeError:
                logging.getLogger(__name__).debug("Scanner registry unavailable", exc_info=True)
        offer = firmware.offered()
        run = ctx.service("scanners") if registry is not None else None
        return {
            "available": links is not None, "loaded": registry is not None,
            "links": links.links() if links is not None else [],
            "candidates": links.candidates() if links is not None else [],
            "nodes": [] if registry is None else _boards(registry, offer["version"]),
            "run": run.status() if run is not None else None,
            "firmware": offer,
        }

    @app.route("/api/scanners/events")
    @ctx.requires_auth
    def scanners_events():
        cursor = request.args.get("cursor", type=int) if "cursor" in request.args else 0
        limit = request.args.get("limit", type=int) if "limit" in request.args else 100
        if cursor is None or cursor < 0 or limit is None or not 1 <= limit <= 500:
            return _invalid("Use a nonnegative cursor and a limit from 1 to 500.")
        page = events.since(cursor)
        rows = page.rows[:limit]
        return Page(rows, page.next_cursor - len(page.rows) + len(rows), page.dropped).to_json()

    @app.route("/api/scanners/link", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @local_request("A scanner port is opened or closed")
    @_body
    def scanners_link(data):
        port = data.get("port")
        if not isinstance(port, str) or not port.strip() or "\0" in port:
            return _invalid("Choose a scanner port.")
        if data.get("action") != "close" and (refused := gate_api.refusal()):
            return refused
        if links is None:
            return _unavailable()
        if data.get("action") == "close":
            return _result(links.close_port(port))
        if data.get("action") != "open":
            return _invalid("Choose open or close.")
        with ctx.starting() as ready:
            # The web runtime gives the communications hub flash_engine.is_port_busy.
            hub = app.config.get("cc_hub")
            if not ready or hub is None or hub._busy is None:
                return _unavailable()
            if hub._busy(port):
                return {"error": f"Port {port} is busy with a flash operation."}, 409
            if load_registry() is None:
                return _unavailable()
            # Subscribe before the board can report its hub role on the new link.
            ctx.service("qm_hub")
            return _result(links.open_port(port, OWNER))

    @app.route("/api/scanners/nodes", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @_body
    def scanners_nodes(data):
        if load_registry() is None:
            return _unavailable()
        if data.get("action") == "load":
            return {"ok": True}
        if data.get("action", "save") != "save":
            return _invalid("Choose load or save.")
        try:
            registry.save(data.get("id"), name=data.get("name", ""),
                          ble=data.get("ble", False), led=data.get("led"))
        except ValueError as error:
            return _invalid(str(error))
        return {"ok": True}

    @app.route("/api/scanners/nodes/<node_id>", methods=["DELETE"])
    @ctx.requires_auth
    @ctx.requires_csrf
    def scanners_remove(node_id):
        if load_registry() is None:
            return _unavailable()
        try:
            registry.remove(node_id)
        except ValueError as error:
            return _invalid(str(error))
        return {"ok": True}

    field_wiring.admitted_on_arrival(app, "scanners_control", "stopped", ctx.admit)

    @app.route("/api/scanners/nodes/<node_id>/control", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @_body
    def scanners_control(data, node_id, *, stopped=field_wiring.not_admitted):
        if data.get("action") != "stop" and (refused := gate_api.refusal()):
            return refused
        if links is None:
            return _unavailable()
        return _result(controls.request_control(
            links, node_id, data.get("action"), data.get("args", {}),
            user=session.get("user"), confirmed=data.get("confirm", False), stopped=stopped))

    def preview(options):
        nodes = [] if registry is None else [n.to_json() for n in registry.snapshot()]
        if "nodes" in options:
            nodes = [node for node in nodes if node["id"] in options["nodes"]]
        plans = planner.plan(nodes, options["country"], options["bands"], options["ble"], {})
        return options | {"plans": {key: plan.to_json() for key, plan in plans.items()}}

    @app.route("/api/scanners/plan")
    @ctx.requires_auth
    def scanners_plan():
        return preview(_options({}))

    @app.route("/api/scanners/plan", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @_body
    def scanners_preview(data):
        options = _options(data)
        if options is None:
            return _invalid("Check the scanner options.")
        if load_registry() is None:
            return _unavailable()
        return preview(options)

    field_wiring.admitted_on_arrival(app, "scanners_run", "stopped", ctx.admit)

    @app.route("/api/scanners/run", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @_body
    def scanners_run(data, *, stopped=field_wiring.not_admitted):
        action = data.get("action")
        if action not in ("start", "stop"):
            return _invalid("Choose start or stop.")
        if action == "start" and (refused := gate_api.refusal()):
            return refused
        if load_registry() is None:
            return _unavailable()
        run = ctx.service("scanners")
        if run is None:
            return _unavailable()
        if action == "stop":
            if run.status().get("session_id") is not None:
                return {"ok": False, "reason": OWNED_ELSEWHERE}, 409
            return _result(run.stop())
        options = _options(data)
        if options is None:
            return _invalid("Check the scanner options.")
        with ctx.starting() as ready:
            if not ready:
                return _unavailable()
            return _result(run.start(None, options, stopped=stopped))

    @app.route("/api/scanners/hub")
    @ctx.requires_auth
    def scanners_hub():
        if registry is None:
            return {"last_hub": None, "members": [], "discrepancies": []}
        hub = ctx.service("qm_hub")
        if hub is None:
            return _unavailable()
        return {"last_hub": registry.last_hub(),
                "members": [member.to_json() for member in hub.members()],
                "discrepancies": hub.discrepancies()}

    field_wiring.admitted_on_arrival(app, "scanners_hub_control", "stopped", ctx.admit)

    @app.route("/api/scanners/hub", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @_body
    def scanners_hub_control(data, *, stopped=field_wiring.not_admitted):
        if load_registry() is None:
            return _unavailable()
        hub = ctx.service("qm_hub")
        if hub is None:
            return _unavailable()
        action = data.get("action")
        confirmed = data.get("confirm", False)
        user = session.get("user")
        if action == "make":
            return _result(hub.make(data.get("port"), confirmed=confirmed, user=user, stopped=stopped))
        if action == "pair":
            return _result(hub.pair(data.get("seconds", 60), confirmed=confirmed, user=user,
                                    stopped=stopped))
        key = data.get("id")
        if not isinstance(key, str):
            return _invalid("Choose a board.")
        if action == "hello":
            return _result(hub.to(key, "HELLO", confirmed=confirmed, user=user, stopped=stopped))
        if action == "admit":
            return _result(hub.admit(key, confirmed=confirmed, user=user, stopped=stopped))
        actions = {"forget": hub.forget, "unpair": hub.unpair}
        if not isinstance(action, str) or action not in actions:
            return _invalid("Choose a hub action.")
        return _result(actions[action](key, confirmed=confirmed, user=user))

    @app.route("/api/scanners/firmware/folder", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @local_request("A firmware folder is read")
    @_body
    def scanners_firmware_folder(data):
        folder = data.get("folder")
        if not local_paths.is_local_path(folder, folder=True):
            return _invalid("Choose the full path to a firmware folder on this computer.")
        try:
            return firmware.read_manifest(folder)
        except firmware.Refused as error:
            return _invalid(str(error))
