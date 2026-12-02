"""The legacy installer has no workspace entry point. A fake adb starts a detached server, prints
daemon messages to stderr and exits successfully without opening a device. The runner ends the
server even when forwarding reports success. Combining stderr with stdout can make the version
reader mistake the daemon address for a version.
"""
from __future__ import annotations

import sys
import textwrap

import psutil
from process_completion import has_exited

from src.core.backends import adb_backend

STAND_IN = textwrap.dedent("""
    import os, pathlib, subprocess, sys
    pidfile, args = sys.argv[1], sys.argv[2:]
    flags = 0x00000008 if os.name == "nt" else 0  # DETACHED_PROCESS, as adb starts its server
    server = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, creationflags=flags,
                              start_new_session=os.name != "nt")
    pathlib.Path(pidfile).write_text(str(server.pid))
    print("* daemon not running; starting now at tcp:5037", file=sys.stderr, flush=True)
    print("* daemon started successfully", file=sys.stderr, flush=True)
    if args[:1] == ["shell"]:
        print("rayhunter-daemon 0.2.6", flush=True)
""")


def _stand_in(monkeypatch, tmp_path):
    script, pidfile = tmp_path / "adb_stand_in.py", tmp_path / "server.pid"
    script.write_text(STAND_IN, encoding="utf-8")
    monkeypatch.setattr(adb_backend, "_adb_argv",
                        lambda *args: [sys.executable, str(script), str(pidfile), *args])
    return pidfile


def _server_alive(pidfile) -> bool:
    pid = int(pidfile.read_text())
    try:
        process = psutil.Process(pid)
        alive = not has_exited(pid)
        if alive:
            try:
                process.kill()  # the probe ends what it started
                process.wait(timeout=5)
            except psutil.NoSuchProcess:
                pass
        return alive
    except psutil.NoSuchProcess:
        return False


def test_limit_old_adb_forward_reports_success_after_ending_its_server(monkeypatch, tmp_path):
    pidfile = _stand_in(monkeypatch, tmp_path)
    lines = []
    rc = adb_backend.adb_forward(8080, 8080, lines.append)
    alive = _server_alive(pidfile)
    print("RC:", rc, "| server alive after the command:", alive, "| lines:", lines)
    assert rc == 0
    assert not alive


def test_limit_old_adb_version_can_read_daemon_address(monkeypatch, tmp_path):
    pidfile = _stand_in(monkeypatch, tmp_path)
    version = adb_backend.installed_version(lambda _line: None)
    _server_alive(pidfile)
    print("VERSION:", version)
    assert version == "tcp:5037"
