"""Serve a signed-in workspace whose host shell runs a stand-in for its process. Each line on
stdin is a JSON question about the stand-ins, answered by one line."""
import json
import sys
from threading import Thread
from unittest.mock import MagicMock

import pytest
from flask import request
from werkzeug.serving import WSGIRequestHandler, make_server

from src.core.device_manager import DeviceManager
from src.ui.web.app import create_app
from src.ui.web.door import SignedIn
from tests.support.shell_process import ShellProcess, stand_in
from tests.support.web_app import added
from tests.workspace.test_dispatch import OfflineField


class Quiet(WSGIRequestHandler):
    def log_request(self, *args, **kwargs):
        pass


def names_its_socket(_app, sockets):
    @sockets.on("which_socket", SignedIn(), shut=lambda words: None)
    def which_socket():
        return request.sid


class Mail:
    """Holds back what the app says of its shells, to give it a slow connection."""

    def __init__(self, sockets):
        self.send, self.held = sockets.emit, None
        sockets.emit = self.emit

    def emit(self, event, *args, **kwargs):
        if self.held is not None and event == "host_shell_status":
            self.held.append((event, args, kwargs))
        else:
            self.send(event, *args, **kwargs)

    def hold(self, on):
        late, self.held = self.held or [], [] if on else None
        for event, args, kwargs in late:
            self.send(event, *args, **kwargs)


def answer(mail, sockets, started, question):
    if "says" in question:
        started[-1].says(question["says"])
    elif "leaves" in question:
        started[-1].leaves(question["leaves"])
    elif "breaks" in question:
        started[-1].broken = question["breaks"]
    elif "brief" in question:
        ShellProcess.brief = question["brief"]
    elif "stubborn" in question:
        started[-1].stubborn = question["stubborn"]
        if question["stubborn"]:
            started[-1].closes_its_output()
    elif "holds" in question:
        mail.hold(question["holds"])
    elif question.get("drops"):
        # Waiting for a page to read the close would hold up the answer it is given by.
        for connection in list(sockets.server.eio.sockets.values()):
            connection.close(wait=False)
    elif question.get("typed"):
        return [process.typed.decode() for process in started]
    return [{"lines": process.lines, "running": process.poll() is None} for process in started]


def main(offered):
    with pytest.MonkeyPatch.context() as changes, added(names_its_socket):
        changes.setenv("CC_WEB_HOST_SHELL", "1" if offered else "0")
        changes.delenv("CC_WEB_ALLOW_LAN", raising=False)
        changes.setattr("src.security.win_acl._run_icacls", lambda *_args: True)
        started = stand_in(changes)
        devices = DeviceManager()
        devices.scan_ports = MagicMock(return_value=[])
        app, sockets = create_app(devices, MagicMock(), MagicMock(), MagicMock(),
                                  desktop_token="one-use", host_shell_loopback=True,
                                  field=OfflineField)
        app.config["WORKSPACE_ENABLED"] = True
        with make_server("127.0.0.1", 0, app, threaded=True, request_handler=Quiet) as server:
            Thread(target=server.serve_forever, daemon=True).start()
            mail = Mail(sockets)
            print(json.dumps(server.server_port), flush=True)
            for line in sys.stdin:
                print(json.dumps(answer(mail, sockets, started, json.loads(line))), flush=True)
            app.extensions["cc_begin_close"]()
            app.extensions["cc_finish_close"]()
            server.shutdown()


if __name__ == "__main__":
    main(sys.argv[1:] != ["not-offered"])
