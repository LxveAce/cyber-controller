"""Exercise the startup log messages Home recognizes without opening a window or socket."""
from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src import app
from src.core import log_files
from src.core.diagnostics import LogLineFormatter
from src.ui.web import desktop, desktop_engine, desktop_qt, server_lifecycle
from tests.test_launch_desktop_routing import routing  # noqa: F401
from tests.test_startup_messages import startup  # noqa: F401


@pytest.fixture
def read_home(monkeypatch, caplog, tmp_path):
    monkeypatch.setattr(log_files, "folder", lambda: str(tmp_path))

    def read(logger, level):
        formatter = LogLineFormatter(app._LOG_FORMAT)
        lines = "".join(formatter.format(r) + "\n" for r in caplog.records
                        if r.name == logger.name and r.levelname == level)
        (tmp_path / log_files.NAME).write_text(lines, encoding="utf-8")
        return sorted((row["stage"], row["error"]) for row in log_files.launcher_events())

    return read


@pytest.mark.usefixtures("startup")
@pytest.mark.parametrize("reworded", [False, True])
def test_every_launcher_warning_reaches_home(
        routing, read_home, monkeypatch, reworded):  # noqa: F811
    if reworded:
        for key, fault in log_files.LAUNCH_WARNINGS.items():
            changed = fault._replace(prefix="Changed " + fault.prefix)
            monkeypatch.setitem(log_files.LAUNCH_WARNINGS, key, changed)

    def interrupt():
        raise KeyboardInterrupt

    def broken(*args, **kwargs):
        raise OSError("private detail")

    monkeypatch.setattr(app, "_apply_saved_launch", lambda args: None)
    monkeypatch.setattr(app, "_default_ui", lambda: (None, ""))
    monkeypatch.setitem(sys.modules, "src.ui.dialogs", SimpleNamespace(select_ui=broken))
    manager = SimpleNamespace(shutdown=interrupt)
    monkeypatch.setattr(app, "_bootstrap", lambda: (manager, *([None] * 6)))
    assert app.main([]) == 130

    routing.script["pywebview_rc"] = 1
    assert routing.run() == 0
    routing.script["pywebview_raises"] = RuntimeError("private detail")
    monkeypatch.setattr(app, "_launch_desktop_qt", broken)
    assert routing.run() == 0

    ready = app.LaunchReady()
    ready.failed(app._HELPER_FAILED)
    ready.serving("http://127.0.0.1:5000")
    ready.failed("Could not open.", "OSError")

    warnings = log_files._FAULT_MESSAGES[app.log.name, "WARNING"]
    events = read_home(app.log, "WARNING")
    assert set(events) == {(fault.stage, fault.prefix.rstrip(" (;:")) for fault in warnings}
    assert len(events) == 8
    if reworded:
        assert all(error.startswith("Changed ") for _, error in events)


@pytest.mark.parametrize("shell, launch", [
    (desktop, desktop.launch_desktop),
    (desktop_qt, desktop_qt.launch_desktop_qt),
])
def test_shell_errors_reach_home(shell, launch, monkeypatch, read_home):
    with monkeypatch.context() as missing:
        missing.setitem(sys.modules, "webview", None)
        missing.setitem(sys.modules, "PyQt5.QtWebEngineWidgets", None)
        assert launch(None, None, None, None) == 1

    server = SimpleNamespace(port=5000, start=lambda: None, wait_ready=lambda: False,
                             close=lambda: None)
    web = SimpleNamespace(create_desktop_server=lambda *a, **kw: server)
    monkeypatch.setitem(sys.modules, "src.ui.web.app", web)
    monkeypatch.setitem(sys.modules, "webview", Mock())
    monkeypatch.setattr(desktop, "_with_backend", lambda view, serve, decline: serve(None, None))
    monkeypatch.setattr(shell.DesktopBootstrap, "for_shell", lambda: Mock())
    monkeypatch.setattr(desktop_engine, "probe_qt", lambda name: SimpleNamespace(reason=None))
    monkeypatch.setattr(desktop_engine, "application", lambda cls: None)
    with monkeypatch.context() as qt:
        for module in ("QtCore", "QtGui", "QtWebChannel", "QtWebEngineWidgets", "QtWidgets"):
            qt.setitem(sys.modules, "PyQt5." + module, Mock())
        assert launch(None, None, None, None) == 1

    faults = log_files._FAULT_MESSAGES[shell.log.name, "ERROR"]
    assert read_home(shell.log, "ERROR") == sorted(
        (fault.stage, fault.prefix.rstrip(" (;:")) for fault in faults)


def test_unexpected_server_stop_reaches_home(monkeypatch, read_home):
    def stopped(**kwargs):
        raise OSError("private detail")

    listener = SimpleNamespace(server_port=5000, service_actions=lambda: None,
                               serve_forever=stopped, server_close=lambda: None)
    monkeypatch.setattr("werkzeug.serving.make_server", lambda *a, **kw: listener)
    server = server_lifecycle.OwnedWebServer(lambda port: (None, None))
    try:
        server.start()
        assert not server.wait_ready()
        assert isinstance(server.failure, OSError)
    finally:
        server.close()

    assert read_home(server_lifecycle.log, "ERROR") == [
        ("desktop", "Desktop web server stopped unexpectedly")]
