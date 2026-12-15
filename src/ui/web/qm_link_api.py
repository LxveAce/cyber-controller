def register(app, ctx):
    @app.route("/api/qm/link/state")
    @ctx.requires_auth
    def qm_link_state():
        return {"available": False, "message": "not ready yet"}
