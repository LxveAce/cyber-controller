"""Opt-in kit specimen for the authenticated workspace harness."""

import json
from pathlib import Path

from flask import abort, make_response, render_template_string, request

_MANIFEST = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))
_PAGE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Workspace kit · Cyber Controller</title>
  <link rel="stylesheet" href="/work/assets/kit/tokens.css">
  <link rel="stylesheet" href="/work/assets/kit/contract.css">
</head>
<body class="kit-specimen" data-workspace>
  <main id="specimen" aria-label="Workspace kit"></main>
  <script nonce="{{ csp_nonce }}" src="/work/assets/kit/routes.js"></script>
  <script nonce="{{ csp_nonce }}" src="/work/assets/kit/tokens.js"></script>
  <script nonce="{{ csp_nonce }}" src="/work/assets/kit/contract.js"></script>
  <script nonce="{{ csp_nonce }}">
    WorkspaceRoutes.mountComponent(CCWorkspaceContract, document.getElementById("specimen"), {
      documentId: "specimen", revision: 1, fixtures: {{ fixtures|tojson }}
    });
  </script>
</body>
</html>"""


def register(app, *, requires_auth, enabled=lambda: False):
    @app.get(_MANIFEST["route"])
    @requires_auth
    def workspace_kit_specimen():
        if not enabled() or request.args:
            abort(404)
        response = make_response(render_template_string(_PAGE, fixtures=_MANIFEST))
        response.cache_control.no_store = True
        return response
