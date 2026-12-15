"""Backup and restore accept local folder paths. Refuse remote and proxied requests before looking
up qFlipper, even when the server also accepts network connections. Other operations take no
folder and remain available to signed-in users with confirmation. The CLI is a stub.
"""
from __future__ import annotations

import pytest

from src.core import flash_core, qflipper_tool
from tests.test_web_send_gate import HDR, _creds, rig, settings  # noqa: F401

CLI = "C:/tools/qFlipper-cli.exe"
NOT_HERE = {"error": "not_here",
            "message": "A Flipper is backed up to, or restored from, a folder only at this "
                       "computer: in the app's own window, or in a browser on it."}
NETWORK = {"REMOTE_ADDR": "192.168.1.50"}

#: Where a request comes from that was not made at this computer: what the app is started with,
#: the address the request comes from, and its headers.
ELSEWHERE = {
    "another device": ({}, NETWORK, HDR),
    "a loopback request that was forwarded": (
        {"host_shell_loopback": True}, {}, {**HDR, "X-Forwarded-For": "192.168.1.50"}),
    "a trusted proxy": ({"host_shell_loopback": True, "trusted_proxies": ["127.0.0.1"]}, {}, HDR),
}


class Qflipper:
    def __init__(self, monkeypatch):
        self.looked, self.argvs = 0, []
        monkeypatch.setattr(qflipper_tool, "find_qflipper", self.find)
        monkeypatch.setattr(flash_core, "_run_stream", self.run)

    def find(self):
        self.looked += 1
        return qflipper_tool.QFlipperTools(CLI, None, "PATH")

    def run(self, argv, on_line, *, result=False):
        self.argvs.append(argv)
        return flash_core.StreamResult(0, True)


def control(web, op, folder, environ, headers):
    body = {"op": op, "path": str(folder), "confirm": True}
    return web.client.post("/api/qflipper/control", json=body, headers=headers,
                           environ_base=environ)


@pytest.mark.parametrize("op", ["backup", "restore"])
@pytest.mark.parametrize("where", list(ELSEWHERE))
def test_a_folder_named_from_elsewhere_is_refused(
        rig, monkeypatch, tmp_path, op, where):  # noqa: F811
    started, environ, headers = ELSEWHERE[where]
    tool = Qflipper(monkeypatch)
    rig.start(**started)

    answer = control(rig, op, tmp_path, environ, headers)

    assert (answer.status_code, answer.get_json()) == (403, NOT_HERE)
    assert (tool.looked, tool.argvs) == (0, [])


@pytest.mark.parametrize("open_to_the_network", [False, True])
def test_a_backup_made_at_this_computer_runs_once(
        rig, monkeypatch, tmp_path, open_to_the_network):  # noqa: F811
    tool = Qflipper(monkeypatch)
    rig.start(host_shell_loopback=not open_to_the_network)

    answer = control(rig, "backup", tmp_path, {"REMOTE_ADDR": "127.0.0.1"}, HDR)

    assert answer.status_code == 200
    assert tool.argvs == [qflipper_tool.build_backup_argv(CLI, str(tmp_path))]


@pytest.mark.parametrize("op, argv", [
    ("update", qflipper_tool.build_official_update_argv(CLI, "release")),
    ("erase", qflipper_tool.build_erase_argv(CLI)),
    ("wipe", qflipper_tool.build_wipe_argv(CLI)),
])
def test_an_op_that_names_no_folder_runs_from_another_device(
        rig, monkeypatch, tmp_path, op, argv):  # noqa: F811
    tool = Qflipper(monkeypatch)
    rig.start()

    answer = control(rig, op, tmp_path, NETWORK, HDR)

    assert answer.status_code == 200
    assert tool.argvs == [argv]
