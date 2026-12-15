def register(app, ctx):
    @app.route("/api/aircraft/state")
    @ctx.requires_auth
    def aircraft_state():
        return {"available": False, "message": "not ready yet"}
