"""What the web app writes to the log about a request: one line with its method, the route's rule
as written in the source, its status, and whether it was made at this computer, and the rule again
when it raised. No value of the path, no query and no address is written: a map tile's numbers and
the Flock box are places."""
from __future__ import annotations

import logging

from flask import Flask, Response, request

from src.ui.web.gate_api import made_here

log = logging.getLogger(__name__)

#: The methods written as they came. Any other is a word the client chose, and could carry a
#: control code or a line of its own into the console, the log file and the recent-log buffer.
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
    # Werkzeug writes every request at INFO with the client's address, the path and the query. It
    # sets that level only on a logger that has none, so this one stands. Its warnings stay.
    logging.getLogger("werkzeug").setLevel(logging.WARNING)

    @app.after_request
    def _log_request(response: Response) -> Response:
        # The page polls all the time. A request that ended well would push the lines that
        # matter out of the recent-log buffer, so it is written only when DEBUG is asked for.
        level = logging.INFO if response.status_code >= 400 else logging.DEBUG
        log.log(level, "%s %s %s %s", _method(), _rule(), response.status_code,
                where(behind_proxy))
        return response

    # Flask's own writes the path, with its values.
    def log_exception(exc_info) -> None:
        app.logger.error("Exception on %s [%s]", _rule(), _method(), exc_info=exc_info)

    app.log_exception = log_exception
