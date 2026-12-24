"""Serve a signed-in workspace with an offline device manager for browser tests."""
import sys
from contextlib import contextmanager, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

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


@contextmanager
def storage_choices():
    saved = {"ble_history": {"mode": "memory", "plaintext_ack": False}}
    with patch("src.config.settings.load_settings", return_value=saved), \
            patch("src.config.settings.patch_settings", side_effect=saved.update), \
            patch("src.config.settings.last_change_written", return_value=True):
        yield


@contextmanager
def shell_failures(app):
    manager = app.extensions["cc_field"].device_manager
    with patch.object(manager, "scan_ports", return_value=[]), patch(
        "src.ui.web.workspace.handlers.wire_display.evaluate", side_effect=RuntimeError("display failed")
    ):
        yield


@contextmanager
def limited_install():
    """Keep the recording readers but omit optional actions and their panels."""
    from src.ui.web.workspace.kit.bindings import Catalogue

    bind = Catalogue.bind
    missing = {"aircraft", "drive", "library", "map", "capture-packets", "preferences", "protection"}

    def readers_only(book, services):
        handlers = bind(book, services)
        for module in book.modules:
            if module["slug"] in missing:
                module.pop("panels", None)
        return {name: handler for name, handler in handlers.items()
                if book.owners[name] not in missing or name == "library.index"}

    with patch.object(Catalogue, "bind", readers_only):
        yield


class Quiet(WSGIRequestHandler):
    def log_request(self, *args, **kwargs):
        pass


if __name__ == "__main__":
    install = limited_install if sys.argv[1:] == ["limited"] else nullcontext
    with TemporaryDirectory() as root, install(), factory() as app, make_server(
            "127.0.0.1", 0, app, request_handler=Quiet) as server:
        app.extensions["cc_field"]._services["drive_store"] = SessionStore(Path(root) / "recordings")
        app.config["WORKSPACE_ENABLED"] = True
        Thread(target=server.serve_forever, daemon=True).start()
        fixture = {
            "held": lambda: held_board(app),
            "storage": storage_choices,
            "shell": lambda: shell_failures(app),
        }
        with fixture.get(sys.argv[1] if len(sys.argv) > 1 else "", nullcontext)():
            print(server.server_port, flush=True)
            sys.stdin.readline()
        server.shutdown()
