"""Limit of the Dashboard's network installer when a child keeps its output open.

The official installer is external to this tree, so this does not assert that it starts
adb or any other long-lived helper. The Python stand-in opens no device or port.
"""

import sys

import psutil
from process_completion import has_exited

from src.core import flash_core, tool_process
from src.core.backends import adb_backend
from tests.support.orbic import confirmed, stand_in


def test_limit_network_installer_exit_zero_with_held_child_reports_failure(
    monkeypatch, tmp_path,
):
    from src.core.cross_comm import EventBus, TargetPool
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.security.web_auth import new_csrf_token
    from src.ui.web.app import create_app

    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    monkeypatch.setattr(adb_backend, "find_installer", lambda: sys.executable)
    stand_in(monkeypatch)
    script = tmp_path / "orbic"
    pidfile = tmp_path / "child.pid"
    script.write_text(
        "import pathlib, psutil, subprocess, sys\n"
        "child = subprocess.Popen([sys.executable, '-c', "
        "'import time; time.sleep(30)'], stdin=subprocess.DEVNULL, "
        "stdout=sys.stdout, stderr=sys.stderr)\n"
        f"pathlib.Path({str(pidfile)!r}).write_text("
        "f'{child.pid} {psutil.Process(child.pid).create_time()}')\n"
        "print('installer finished', flush=True)\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                           host_shell_loopback=True)
    client = app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
        session["cred_gen"] = app.extensions["cc_web_credentials"].generation
        session["csrf"] = new_csrf_token()
        csrf = session["csrf"]
    end = tool_process.OwnedTree.end
    ended = []

    def observe_end(tree):
        result = end(tree)
        pid, created = pidfile.read_text().split()
        try:
            child = psutil.Process(int(pid))
            same = child.create_time() == float(created)
        except psutil.NoSuchProcess:
            same = False
        ended.append((result, not same or has_exited(int(pid))))
        return result

    monkeypatch.setattr(tool_process.OwnedTree, "end", observe_end)
    try:
        response = confirmed(
            lambda path, body: client.post(path, json=body, headers={"X-CSRF-Token": csrf}),
            {"admin_password": "stand-in-password"})
        body = response.get_json()
        lines = body["log"]
        assert response.status_code == 200
        assert (body["ok"], body["rc"]) == (False, tool_process.OUTPUT_HELD)
        assert " orbic --admin-ip 192.168.1.1 " in lines[0]
        assert "--admin-password ***" in lines[0]
        assert "installer finished" in lines
        assert any(line.startswith("[ended] ") and "kept its output open" in line
                   for line in lines)
        assert lines[-1] == ("[error] " + flash_core.tool_ended(
            tool_process.OUTPUT_HELD, sys.executable).message)
        assert "stand-in-password" not in str(body)
        assert ended == [(True, True)]
        pid, created = pidfile.read_text().split()
        try:
            child = psutil.Process(int(pid))
            if child.create_time() == float(created):
                assert has_exited(child.pid)
                child.wait(timeout=5)
        except psutil.NoSuchProcess:
            pass
    finally:
        if pidfile.exists():
            try:
                pid, created = pidfile.read_text().split()
                child = psutil.Process(int(pid))
                if child.create_time() == float(created) and not has_exited(child.pid):
                    child.kill()
                    child.wait(timeout=5)
            except psutil.NoSuchProcess:
                pass
