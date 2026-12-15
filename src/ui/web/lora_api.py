def register(app, ctx):
    @app.route("/api/lora/state")
    @ctx.requires_auth
    def lora_state():
        return {"available": False, "message": "not ready yet"}
