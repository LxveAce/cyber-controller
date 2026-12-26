"""Read bundled Help texts without accepting a file path from a request."""

from __future__ import annotations

from flask import Response, abort

from src.core import legal
from src.core.resources import resource_path
from src.version import __version__

_DOCUMENTS = {
    "guide": lambda: resource_path("docs", "WORKSPACE_GUIDE.md"),
    "howto": lambda: resource_path("docs", "HOWTO.md"),
    "recon": lambda: resource_path("docs", "RECON.md"),
    "user": lambda: resource_path("docs", "USER_GUIDE.md"),
}


def read_bundled(kind: str) -> str:
    if kind == "terms":
        return legal.terms_markdown()
    return _DOCUMENTS[kind]().read_text(encoding="utf-8")


def register(app, *, requires_auth) -> None:
    app.jinja_env.globals["help_version"] = __version__

    @app.route("/api/help/<kind>")
    @requires_auth
    def api_help(kind):
        if kind not in {"guide", "howto", "recon", "terms"}:
            abort(404)
        try:
            content = read_bundled(kind)
        except (OSError, UnicodeDecodeError):
            return Response("This document is unavailable.\n", status=503,
                            mimetype="text/plain")
        return Response(content, mimetype="text/plain")
