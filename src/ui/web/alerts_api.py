def register(app, ctx):
    @app.route("/api/alerts/state")
    @ctx.requires_auth
    def alerts_state():
        return {"available": False, "message": "not ready yet"}
