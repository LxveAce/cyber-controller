"""Serve a signed-in workspace with an offline device manager for browser tests."""
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from werkzeug.serving import WSGIRequestHandler, make_server

from tests.workspace.test_dispatch import SessionStore, factory


class Quiet(WSGIRequestHandler):
    def log_request(self, *args, **kwargs):
        pass


if __name__ == "__main__":
    with TemporaryDirectory() as root, factory() as app, make_server(
            "127.0.0.1", 0, app, request_handler=Quiet) as server:
        app.extensions["cc_field"]._services["drive_store"] = SessionStore(Path(root) / "recordings")
        app.config["WORKSPACE_ENABLED"] = True
        Thread(target=server.serve_forever, daemon=True).start()
        print(server.server_port, flush=True)
        sys.stdin.readline()
        server.shutdown()
