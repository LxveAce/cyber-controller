def register(app, ctx):
    @app.route("/api/geo/state")
    @ctx.requires_auth
    def geo_state():
        return {"available": False, "message": "not ready yet"}
