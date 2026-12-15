"""Short-lived local bridge to a handheld setup page."""

import threading
import time

from src.integrations.quartermaster.importer import Importer
from src.integrations.quartermaster.setup_link import HandheldLink, LinkError
from src.ui.web import gate_api


def register(app, ctx):
    lock = threading.RLock()
    current = None
    touched = 0.0

    def link():
        nonlocal current, touched
        if current and time.monotonic() - touched > 600:
            current.close()
            current = None
        if not current:
            raise LinkError("Connect to the handheld first.")
        touched = time.monotonic()
        return current

    def local():
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "A handheld link can be used")

    def reply(work):
        try:
            with lock:
                return work()
        except LinkError as error:
            return {"error": str(error)}, 400
        except OSError:
            return {"error": "The handheld or local storage is unavailable."}, 503
        except ValueError:
            return {"error": "The file could not be staged for import."}, 400

    @app.route("/api/qm/link/state")
    @ctx.requires_auth
    @gate_api.refusals
    def qm_link_state():
        local()
        with lock:
            try:
                active = link()
            except LinkError:
                return {"connected": False, "warning": "The handheld setup page uses plain HTTP."}
            return {"connected": True, "address": active.address, "port": active.port,
                    "warning": "The handheld setup page uses plain HTTP."}

    @app.route("/api/qm/link", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def qm_link_connect():
        local()
        def work():
            nonlocal current, touched
            data = gate_api.sent("address", "port")
            port_text = data.get("port", "")
            if not port_text.isdigit():
                raise LinkError("Enter a valid port.")
            candidate = HandheldLink(data.get("address", ""), int(port_text))
            if current:
                current.close()
            current = candidate
            touched = time.monotonic()
            return {"connected": True, "address": candidate.address, "port": candidate.port}
        return reply(work)

    @app.route("/api/qm/link/unlock", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def qm_link_unlock():
        local()
        def work():
            data = gate_api.sent("pin")
            if not link().unlock(data.get("pin", "")):
                return {"error": "The PIN was not accepted."}, 403
            return {"unlocked": True}
        return reply(work)

    @app.route("/api/qm/link/logs")
    @ctx.requires_auth
    @gate_api.refusals
    def qm_link_logs():
        local()
        return reply(lambda: {"logs": link().list_logs()})

    @app.route("/api/qm/link/fetch", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def qm_link_fetch():
        local()
        def work():
            data = gate_api.sent("name")
            active = link()
            name = data.get("name", "")
            content = active.fetch(name)
            store = ctx.service("drive_store")
            if store is None:
                return {"error": "Drive storage is unavailable."}, 503
            staged = Importer(store).stage(name, content, origin="handheld")
            ctx.audit("qm_link_fetch", files=1)
            return staged
        return reply(work)

    @app.route("/api/qm/link", methods=["DELETE"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def qm_link_close():
        local()
        def work():
            nonlocal current
            if current:
                current.close()
            current = None
            return {"connected": False}
        return reply(work)
