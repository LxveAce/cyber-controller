def register(app, ctx):
    @app.route("/api/drive/state")
    @ctx.requires_auth
    def drive_state():
        return {"available": False, "message": "not ready yet"}
