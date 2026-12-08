"""Read the three bundled Help texts without accepting a file path from a request."""

from __future__ import annotations

from flask import Response, abort

from src.core import legal
from src.core.resources import resource_path


def register(app, *, requires_auth) -> None:
    @app.route("/api/help/<kind>")
    @requires_auth
    def api_help(kind):
        if kind == "terms":
            return Response(legal.terms_markdown(), mimetype="text/plain")
        try:
            if kind == "guide":
                path = resource_path("docs", "WORKSPACE_GUIDE.md")
            elif kind == "howto":
                path = resource_path("docs", "HOWTO.md")
            else:
                abort(404)
            content = path.read_text(encoding="utf-8")
        except OSError:
            return Response(f"{kind.title()} is unavailable.\n", status=503,
                            mimetype="text/plain")
        return Response(content, mimetype="text/plain")
