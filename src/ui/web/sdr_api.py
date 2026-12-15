def register(app, ctx):
    @app.route("/api/sdr/state")
    @ctx.requires_auth
    def sdr_state():
        return {"available": False, "message": "not ready yet"}
