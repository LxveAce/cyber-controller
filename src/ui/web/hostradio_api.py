def register(app, ctx):
    @app.route("/api/hostradio/state")
    @ctx.requires_auth
    def hostradio_state():
        return {"available": False, "message": "not ready yet"}
