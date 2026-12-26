"""Routes for the Share panel."""

from flask import request, session

from src.ui.web import gate_api
from src.ui.web.field_wiring import admit_upload, upload_stop_count

SERVICES = ("wigle", "wdgwars", "wardrift")
KEY_FIELDS = {"wigle": "wigle_token", "wdgwars": "wdgwars_token", "wardrift": "wardrift_key"}


def register(app, ctx):
    def queue():
        return ctx.service("uploads")

    def unavailable():
        return {"error": "not_available"}, 503

    def body():
        value = request.get_json(silent=True)
        return value if isinstance(value, dict) else {}

    def service_name(value):
        return value if value in SERVICES else None

    def secrets():
        uploads = ctx.load_settings().get("uploads", {})
        if not isinstance(uploads, dict):
            return ()
        return tuple(str(value) for name, value in uploads.items()
                     if any(word in name.lower() for word in ("key", "token", "secret"))
                     and isinstance(value, str) and value)

    def safe(value):
        hidden = secrets()

        def scrub(item, name=""):
            private = name.lower() in ("key", "token", "secret") or (
                name.lower().endswith(("_key", "_token", "_secret"))
                and name.lower() != "file_key"
            )
            if private:
                return "••••" if item else ""
            if isinstance(item, dict):
                return {scrub(str(key)): scrub(val, str(key)) for key, val in item.items()}
            if isinstance(item, (list, tuple)):
                return [scrub(val) for val in item]
            if isinstance(item, str):
                for secret in hidden:
                    item = item.replace(secret, "••••")
            return item

        return scrub(value)

    def file_list(source):
        files = source.get("files", [])
        if isinstance(files, str):
            files = [files]
        if not isinstance(files, list) or len(files) > 100:
            return None
        return files if all(isinstance(item, (str, dict)) for item in files) else None

    def service_list(source):
        value = source.get("services", [])
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list) or not value or any(item not in SERVICES for item in value):
            return None
        return value

    @app.route("/api/uploads/state")
    @ctx.requires_auth
    def uploads_state():
        work = queue()
        if work is None:
            return unavailable()
        state = safe(work.state())
        state["connection"] = {
            "local_only": ctx.local_only and not ctx.behind_proxy,
            "internet": "not checked",
            "handheld": "not checked",
        }
        return state

    @app.route("/api/uploads/keys", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def uploads_key_save():
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "An upload key is saved")
        data = body()
        service = service_name(data.get("service"))
        key = data.get("key")
        if service is None or not isinstance(key, str) or not key.strip() or len(key) > 1024:
            return {"error": "invalid_key"}, 400
        ctx.patch_settings({"uploads": {KEY_FIELDS[service]: key.strip()}})
        return {"ok": True, "service": service, "configured": True}

    @app.route("/api/uploads/keys/<service>", methods=["DELETE"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def uploads_key_delete(service):
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "An upload key is removed")
        if service_name(service) is None:
            return {"error": "invalid_service"}, 400
        ctx.patch_settings({"uploads": {KEY_FIELDS[service]: ""}})
        return {"ok": True, "service": service, "configured": False}

    @app.route("/api/uploads/test", methods=["POST"])
    @admit_upload(app, ctx)
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def uploads_test(*, upload_admission):
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "An upload account is checked")
        work = queue()
        if work is None:
            return unavailable()
        service = body().get("service")
        if service_name(service) is None:
            return {"error": "invalid_service"}, 400
        results = work.test(service, asked_at=upload_stop_count(ctx, work, upload_admission))
        if results.get(service, {}).get("stopped"):
            return safe({**results, "error": results[service]["detail"]}), 409
        return safe(results)

    @app.route("/api/uploads/preview")
    @ctx.requires_auth
    @gate_api.refusals
    def uploads_preview():
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "Files to upload are previewed")
        work = queue()
        if work is None:
            return unavailable()
        files = request.args.getlist("file")
        services = request.args.getlist("service")
        if not files or len(files) > 100 or not services or any(s not in SERVICES for s in services):
            return {"error": "invalid_selection"}, 400
        return safe(work.preview(files, services))

    @app.route("/api/uploads/queue", methods=["POST"])
    @admit_upload(app, ctx)
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def uploads_enqueue(*, upload_admission):
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "Files are uploaded")
        work = queue()
        if work is None:
            return unavailable()
        data = body()
        files, services = file_list(data), service_list(data)
        if not files or services is None:
            return {"error": "invalid_selection"}, 400
        result = safe(work.enqueue(files, services, user=session.get("user", ""),
                                   confirmed=data.get("confirm") is True,
                                   asked_at=upload_stop_count(ctx, work, upload_admission)))
        return (result, 409) if isinstance(result, dict) and result.get("error") == "confirm_required" else result

    @app.route("/api/uploads/retry", methods=["POST"])
    @admit_upload(app, ctx)
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def uploads_retry(*, upload_admission):
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "Uploads are retried")
        work = queue()
        if work is None:
            return unavailable()
        file_key = body().get("file_key")
        if file_key is not None and (not isinstance(file_key, str) or len(file_key) > 512):
            return {"error": "invalid_file"}, 400
        result = work.retry(file_key, asked_at=upload_stop_count(ctx, work, upload_admission))
        return safe(result if result is not None else {"ok": True})

    @app.route("/api/uploads/ledger")
    @ctx.requires_auth
    def uploads_ledger():
        work = queue()
        if work is None:
            return unavailable()
        return safe({"entries": work._ledger.entries()})

    @app.route("/api/uploads/stats")
    @ctx.requires_auth
    def uploads_stats():
        reader = ctx.service("upload_stats")
        return safe(reader.overview()) if reader is not None else unavailable()

    @app.route("/api/uploads/stats/refresh", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def uploads_stats_refresh():
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "Upload statistics are refreshed")
        reader = ctx.service("upload_stats")
        if reader is None:
            return unavailable()
        service = body().get("service")
        if service is not None and service_name(service) is None:
            return {"error": "invalid_service"}, 400
        return safe(reader.refresh(service))

    @app.route("/api/uploads/stats/sign-in", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def uploads_stats_sign_in():
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "A Wardrift account is signed in")
        reader = ctx.service("upload_stats")
        if reader is None:
            return unavailable()
        data = body()
        try:
            return reader.sign_in(data.get("username"), data.get("password"))
        except ValueError:
            return {"error": "invalid_sign_in"}, 400

    @app.route("/api/uploads/stats/sign-out", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def uploads_stats_sign_out():
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "A Wardrift account is signed out")
        reader = ctx.service("upload_stats")
        return reader.sign_out() if reader is not None else unavailable()
