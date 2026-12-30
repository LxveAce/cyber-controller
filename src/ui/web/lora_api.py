"""Standalone LoRa listening, shared drive views and public chat."""

import re

from flask import request, session

from src.config.settings_schema import rejected_in
from src.core.field.codec import Page
from src.core.lora import identity, plans, radios
from src.ui.web import gate_api
from src.ui.web.field_wiring import admitted_on_arrival, not_admitted

_ALIASES = {"alias_mt": 39, "short_mt": 4, "alias_mc": 31}
_NETWORKS = ("meshtastic", "meshcore")


def _body(*fields):
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or set(data) - {*fields, "_csrf"}:
        return None
    return {key: data[key] for key in fields if key in data}


def _bounds():
    cursor = request.args.get("cursor", 0, type=int)
    limit = request.args.get("limit", 500, type=int)
    return max(0, cursor), max(1, min(limit, 500))


def _snapshot(rows):
    cursor, limit = _bounds()
    end = min(len(rows), cursor + limit)
    return Page(rows[cursor:end], end, 0).to_json()


def _preferences(settings):
    return {"country": settings.get("country", ""), "networks": settings.get("networks", []),
            "lorawan": settings.get("lorawan") is True}


def _public_names(settings):
    return {**{key: settings.get(key, "") for key in _ALIASES},
            "sending": settings.get("sending") is True}


def _listen_options(data):
    country, networks = data["country"], data["networks"]
    if not isinstance(country, str) or not re.fullmatch("[a-zA-Z]{2}", country.strip()):
        raise ValueError("Enter a two-letter country code.")
    country = country.strip().upper()
    if not isinstance(networks, list) or not all(
        n in ("all", "longfast", "longturbo", "meshcore", "meshtastic") for n in networks
    ) or type(data["lorawan"]) is not bool:
        raise ValueError("Choose a listening plan.")
    turns = plans.plan_for(country, networks)
    if not turns:
        raise ValueError("No listening plan is available for this country.")
    choices = {t["label"].lower() for t in turns} | {t["network"] for t in turns}
    if set(networks) - choices - {"all"}:
        raise ValueError("This listening choice is unavailable here.")
    return {"country": country, "networks": networks, "lorawan": data["lorawan"]}


def start_listening(ctx, radio_id, data, **checks):
    service = ctx.service("lora")
    if service is None:
        return {"error": "LoRa is unavailable."}, 503
    # A stop does not wait for the start lock. One that comes while this waits for it has to count.
    checks = {"stops": service.stops, "stopped": lambda: False, **checks}
    with ctx.starting() as ready:
        if not ready:
            return {"error": "The app is closing."}, 503
        state = service.status()
        if state.get("session_id") is not None or state.get("running"):
            return {"error": "The radio is already in use."}, 409
        try:
            view = ctx.load_settings()
            saved = _preferences(view.get("lora", {}))
            if rejected_in(view, "lora.networks"):
                saved["networks"] = None
            options = _listen_options({**saved, **data})
        except ValueError as exc:
            return {"error": str(exc)}, 400
        result = service.start(None, {**options, "radio_id": radio_id}, **checks)
        if result.get("session_id") is not None:
            return {"error": "The drive controls this radio."}, 409
        if result.get("ok"):
            try:
                ctx.patch_settings({"lora": options})
            except (OSError, ValueError):
                return {**result, "error": "Listening started, but the preferences could not be saved."}, 500
        return result, 200


def stop_listening(ctx):
    service = ctx.service("lora")
    if service is None:
        return {"error": "LoRa is unavailable."}, 503
    if service.status().get("session_id") is not None:
        return {"error": "Drive controls this radio. Stop the session in Drive."}, 409
    result = service.stop(standalone=True)
    if not result.get("ok"):
        return {"error": result["reason"]}, 409
    return result, 200


def register(app, ctx):
    def settings():
        return ctx.load_settings().get("lora", {})

    @app.route("/api/lora/state")
    @ctx.requires_auth
    def lora_state():
        service = ctx.service("lora")
        if service is None:
            return {"available": False, "message": "LoRa is unavailable."}
        return {"available": True, **service.status(), **_preferences(settings())}

    @app.route("/api/lora/radios")
    @ctx.requires_auth
    def lora_radios():
        rows = []
        try:
            for radio in radios.list_radios():
                key = f'lora:{radio["bus"]}-{radio["address"]}'
                label = radio["product"] or radio["kind"]
                rows.append({"id": key, "label": f"{label} ({key})"})
        except OSError:
            return {"error": "Could not check USB radios."}, 503
        return _snapshot(rows)

    admitted_on_arrival(app, "lora_listen", "stopped", lambda: ctx.admit())

    @app.route("/api/lora/listen", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def lora_listen(*, stopped=not_admitted):
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "A LoRa radio can be opened")
        data = _body("country", "networks", "lorawan", "radio_id")
        if data is None:
            return {"error": "Invalid listening options."}, 400
        radio_id = data.get("radio_id", "auto")
        if not isinstance(radio_id, str) or not re.fullmatch(r"auto|lora:[0-9]+-[0-9]+", radio_id):
            return {"error": "Choose a USB radio or automatic selection."}, 400
        if ctx.limited():
            return {"error": "Too many requests."}, 429
        result, status = start_listening(ctx, radio_id, data, stopped=stopped)
        if status == 500:
            return {"error": result["error"]}, status
        return result, status

    @app.route("/api/lora/listen/stop", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    def lora_listen_stop():
        return stop_listening(ctx)

    def feed(name):
        service = ctx.service("lora")
        if service is None:
            return {"error": "LoRa is unavailable."}, 503
        page = getattr(service, name)(*_bounds()).to_json()
        if name == "chat":
            sender = ctx.service("lora_sender")
            page["outgoing"] = [m.to_json() for m in sender.messages()] if sender else []
            page["permissions"] = {n: sender.permission(n) for n in _NETWORKS} if sender else {}
        return page

    @app.route("/api/lora/nodes")
    @ctx.requires_auth
    def lora_nodes():
        return feed("nodes")

    @app.route("/api/lora/packets")
    @ctx.requires_auth
    def lora_packets():
        return feed("packets")

    @app.route("/api/lora/operators")
    @ctx.requires_auth
    def lora_operators():
        service = ctx.service("lora")
        if service is None:
            return {"error": "LoRa is unavailable."}, 503
        return _snapshot([op.to_json() for op in service.operators()])

    @app.route("/api/lora/chat")
    @ctx.requires_auth
    def lora_chat():
        return feed("chat")

    admitted_on_arrival(app, "lora_send", "stopped", lambda: ctx.admit())

    @app.route("/api/lora/chat", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    def lora_send(*, stopped=not_admitted):
        data = _body("network", "text", "confirm")
        if (not data or data.get("network") not in _NETWORKS
                or not isinstance(data.get("text"), str) or type(data.get("confirm", False)) is not bool):
            return {"error": "Invalid public message."}, 400
        if ctx.limited():
            return {"error": "Too many requests."}, 429
        sender = ctx.service("lora_sender")
        listener = ctx.service("lora")
        if sender is None or listener is None:
            return {"error": "Sending is unavailable."}, 503
        radio = listener.radio()
        with listener.submission_lock:
            if radio is None or listener.radio() is not radio:
                return {"error": "Radio unavailable. Check the listener before sending."}, 409
            result = sender.submit(data["network"], data["text"], user=session.get("user"),
                                   confirmed=data.get("confirm") is True, stopped=stopped)
        return result, result.get("status", 200)

    @app.route("/api/lora/chat/stop", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    def lora_chat_stop():
        sender = ctx.service("lora_sender")
        if sender is None:
            return {"error": "Sending is unavailable."}, 503
        sender.cancel_all()
        return {"ok": True}

    @app.route("/api/lora/identity")
    @ctx.requires_auth
    def lora_identity():
        return _public_names(settings())

    @app.route("/api/lora/identity", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    def lora_save_identity():
        data = _body(*_ALIASES, "sending")
        if not data or type(data.get("sending", False)) is not bool:
            return {"error": "Invalid chat preferences."}, 400
        for key, size in _ALIASES.items():
            if key in data and data[key] != "":
                try:
                    data[key] = identity.clean(data[key], size, colon=key != "alias_mc")
                except ValueError:
                    return {"error": f"Invalid public name. The limit is {size} bytes."}, 400
        try:
            updated = ctx.patch_settings({"lora": data})
        except (OSError, ValueError):
            return {"error": "Could not save chat preferences."}, 500
        return {"ok": True, **_public_names(updated["lora"])}
