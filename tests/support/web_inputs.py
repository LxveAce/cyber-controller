"""Reuse the read-only inputs to fresh web apps in request tests."""
from __future__ import annotations

import os
from functools import cache

import pytest
from werkzeug.routing import Rule

from src.security import web_auth
from src.ui.web import app as webapp
from src.ui.web.workspace.kit import bindings, providers


@pytest.fixture(scope="module")
def web_inputs():
    builders = {}

    class Route(Rule):
        def _compile_builder(self, append_unknown=True):
            # Werkzeug binds this function to each new rule, which owns its converters.
            # A default can bake a converter's result into the function.
            if self.defaults:
                return super()._compile_builder(append_unknown)
            key = (tuple(self._trace), append_unknown)
            if key not in builders:
                builders[key] = super()._compile_builder(append_unknown)
            return builders[key]

    test_password = "test-pass-123"
    salt, hashed = web_auth._new_record(test_password)

    class Credentials(web_auth.WebCredentials):
        def __init__(self, username, password=None, **record):
            if password == test_password and not record:
                # Each app still gets a new generation and verifies the real password.
                record = {"salt": salt, "hashed": hashed}
            super().__init__(username, password, **record)

    profiles = webapp._load_profiles()
    with pytest.MonkeyPatch.context() as patch:
        # These apps never restart. Give each a fresh signing key without persisting it.
        patch.setattr(webapp, "load_or_create_secret_key", lambda: os.urandom(32))
        patch.setattr(webapp.Flask, "url_rule_class", Route)
        patch.setattr(web_auth, "WebCredentials", Credentials)
        patch.setattr(webapp, "_load_profiles", profiles.copy)
        patch.setattr(bindings, "catalogue", cache(bindings.catalogue))
        patch.setattr(providers, "read_manifest", cache(providers.read_manifest))
        yield
