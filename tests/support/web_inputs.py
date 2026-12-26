"""Reuse the read-only inputs to fresh web apps in request tests."""
from __future__ import annotations

from functools import cache

import pytest
from werkzeug.routing import Rule

from src.security import web_auth
from src.ui.web import app as webapp
from src.ui.web.workspace.kit import bindings


@pytest.fixture(scope="module")
def web_inputs(tmp_path_factory):
    compile_builder = Rule._compile_builder
    builders = {}

    class Route(Rule):
        def _compile_builder(self, append_unknown=True):
            # Werkzeug binds this function to each new rule, which owns its converters.
            # A default can bake a converter's result into the function.
            if self.defaults:
                return compile_builder(self, append_unknown)
            key = (tuple(self._trace), append_unknown)
            if key not in builders:
                builders[key] = compile_builder(self, append_unknown)
            return builders[key]

    test_record = {}

    class Credentials(web_auth.WebCredentials):
        def __init__(self, username, password=None, **record):
            reuse = password == "test-pass-123" and not record
            super().__init__(username, password, **(test_record if reuse else record))
            if reuse and not test_record:
                # Keep the first app's derived record. Each app needs its own generation.
                _, salt, hashed = self._record
                test_record.update(salt=salt, hashed=hashed)

    folder = tmp_path_factory.mktemp("web-key")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(web_auth, "_CONFIG_DIR", folder)
        patch.setattr(web_auth, "_SECRET_KEY_FILE", folder / "web_secret.key")
        key = webapp.load_or_create_secret_key()

    profiles = webapp._load_profiles()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(webapp, "load_or_create_secret_key", lambda: key)
        patch.setattr(webapp.Flask, "url_rule_class", Route)
        patch.setattr(web_auth, "WebCredentials", Credentials)
        patch.setattr(webapp, "_load_profiles", profiles.copy)
        patch.setattr(bindings, "catalogue", cache(bindings.catalogue))
        yield
