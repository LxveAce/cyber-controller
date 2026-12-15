def register(app, ctx):
    @app.route("/api/uploads/state")
    @ctx.requires_auth
    def uploads_state():
        return {"available": False, "message": "not ready yet"}
