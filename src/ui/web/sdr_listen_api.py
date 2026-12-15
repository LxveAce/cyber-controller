def register(app, ctx):
    @app.route("/api/sdr/listen/state")
    @ctx.requires_auth
    def sdr_listen_state():
        return {"available": False, "message": "not ready yet"}
