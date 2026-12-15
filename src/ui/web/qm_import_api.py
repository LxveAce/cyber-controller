def register(app, ctx):
    @app.route("/api/qm/import/state")
    @ctx.requires_auth
    def qm_import_state():
        return {"available": False, "message": "not ready yet"}
