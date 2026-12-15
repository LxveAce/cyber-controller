def register(app, ctx):
    @app.route("/api/scanners/state")
    @ctx.requires_auth
    def scanners_state():
        return {"available": False, "message": "not ready yet"}
