"""Read the three bundled Help texts without accepting a file path from a request."""

from __future__ import annotations

from flask import Response, abort

from src.core import legal
from src.core.resources import resource_path


_DOCUMENTS = {"guide": "WORKSPACE_GUIDE.md", "howto": "HOWTO.md"}


def register(app, *, requires_auth) -> None:
    @app.route("/api/help/<kind>")
    @requires_auth
    def api_help(kind):
        if kind == "terms":
            return Response(legal.terms_markdown(), mimetype="text/plain")
        name = _DOCUMENTS.get(kind)
        if name is None:
            abort(404)
        try:
            content = resource_path("docs", name).read_text(encoding="utf-8")
        except OSError:
            return Response(f"{kind.title()} is unavailable.\n", status=503,
                            mimetype="text/plain")
        return Response(content, mimetype="text/plain")
