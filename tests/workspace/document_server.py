"""Serve a signed-in workspace with an offline device manager for browser tests."""
import sys
from contextlib import contextmanager, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from werkzeug.serving import WSGIRequestHandler, make_server

from tests.workspace.test_dispatch import SessionStore, factory


@contextmanager
def held_board(app):
    import pytest

    from src.core.cross_comm import EventBus, TargetPool
    from src.core.cross_comm_hub import CrossCommHub
    from src.models.device import Device
    from tests.support.sim_devices import plug
    from tests.support.sim_marauder import Marauder

    manager = app.extensions["cc_field"].device_manager
    with pytest.MonkeyPatch.context() as changes:
        boards = plug({"COM7": Marauder(())}, changes.setattr)
        changes.setattr("src.core.broadcast.WAIT_SECONDS", 0.0)
        bus = EventBus()
        hub = CrossCommHub(manager, bus, TargetPool(bus))
        app.config["cc_hub"] = hub
        manager.add_device(Device(port="COM7", firmware="marauder"))
        manager.open_connection("COM7", owner="web")
        try:
            with manager.hold("COM7", manager.bind("COM7")):
                yield
        finally:
            hub.close()
            boards["COM7"].close()


class Quiet(WSGIRequestHandler):
    def log_request(self, *args, **kwargs):
        pass


if __name__ == "__main__":
    with TemporaryDirectory() as root, factory() as app, make_server(
            "127.0.0.1", 0, app, request_handler=Quiet) as server:
        app.extensions["cc_field"]._services["drive_store"] = SessionStore(Path(root) / "recordings")
        app.config["WORKSPACE_ENABLED"] = True
        Thread(target=server.serve_forever, daemon=True).start()
        with held_board(app) if "held" in sys.argv else nullcontext():
            print(server.server_port, flush=True)
            sys.stdin.readline()
        server.shutdown()
