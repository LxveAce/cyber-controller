"""Register test handlers during the real factory's setup."""

from contextlib import contextmanager
from unittest.mock import patch

from src.ui.web.door import WebApp


@contextmanager
def added(routes):
    finish = WebApp.end_setup

    def with_routes(app, sockets):
        routes(app, sockets)
        finish(app, sockets)

    with patch.object(WebApp, "end_setup", with_routes):
        yield
