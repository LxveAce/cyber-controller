"""What the web app writes to the log about a request: one line with its method, the route's rule
as written in the source, its status, and whether it was made at this computer, and the rule again
when it raised. No value of the path, no query and no address is written: a map tile's numbers and
the Flock box are places."""
from __future__ import annotations

import logging

from flask import Flask, Response, request

from src.ui.web.gate_api import made_here

log = logging.getLogger(__name__)

#: An arbitrary method can inject control characters or extra lines into the logs.
_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})


def _method() -> str:
    return request.method if request.method in _METHODS else "OTHER"


def _rule() -> str:
    return request.url_rule.rule if request.url_rule is not None else "(no route)"


def where(behind_proxy: bool) -> str:
    """Where the request was made, in the words a log line uses: "here" when the access gate
    takes it for made at this computer, otherwise "from the network". Never the address."""
    return "here" if made_here(behind_proxy) else "from the network"


def register(app: Flask, *, behind_proxy: bool) -> None:
    # Werkzeug's INFO log includes the client address and full URL. It only sets the
    # level on an unconfigured logger, so this keeps warnings without leaking those values.
    logging.getLogger("werkzeug").setLevel(logging.WARNING)

    @app.after_request
    def _log_request(response: Response) -> Response:
        # Routine polls would crowd errors out of the recent log.
        level = logging.INFO if response.status_code >= 400 else logging.DEBUG
        log.log(level, "%s %s %s %s", _method(), _rule(), response.status_code,
                where(behind_proxy))
        return response

    # Flask's default exception logger includes the actual path values.
    def log_exception(exc_info) -> None:
        app.logger.error("Exception on %s [%s]", _rule(), _method(), exc_info=exc_info)

    app.log_exception = log_exception
