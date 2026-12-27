"""Observe browser handoff with a sleeping interpreter in place of a real browser."""
import logging
import os
import queue
import subprocess
import sys
import threading
import webbrowser
from types import SimpleNamespace

import pytest

from src import app

BASE = "https://[::1]:46213"
SECRET = "private-sign-in-sentinel"


def handoff(opener=None):
    ready = app.LaunchReady()
    ready.serving(BASE)
    worker = app._open_browser_when_ready(ready, "::1", 0, "/" + SECRET, opener=opener)
    worker.join()
    return ready


def test_false_is_visible(caplog):
    handoff(lambda url: False)
    assert "Browser did not open" in caplog.text


def test_exception_does_not_disclose_url(caplog):
    def fail(url):
        raise RuntimeError(url)

    handoff(fail)
    assert SECRET not in caplog.text


@pytest.mark.parametrize("original", [None, "", "/usr/lib"])
def test_frozen_linux_child(monkeypatch, original):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/bundle")
    if original is None:
        monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    else:
        monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", original)
    before = os.environ.copy()
    attempts = []

    def run(argv, **kwargs):
        attempts.append((argv, kwargs, os.environ.copy()))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(webbrowser, "open", lambda url: False)
    handoff()
    assert len(attempts) == 1
    argv, options, parent = attempts[0]
    assert argv == ["xdg-open", BASE + "/" + SECRET]
    assert options["env"].get("LD_LIBRARY_PATH") == original
    assert not options.get("shell")
    assert options["stderr"] == subprocess.DEVNULL
    assert "timeout" not in options
    assert parent == before == os.environ.copy()


@pytest.mark.parametrize("failure", [FileNotFoundError, subprocess.TimeoutExpired, "nonzero"])
def test_child_failure_keeps_secrets_private(monkeypatch, caplog, capsys, failure):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/bundle")
    before = os.environ.copy()
    notices = []
    monkeypatch.setattr(app, "_tell_user", notices.append)

    def run(argv, **kwargs):
        if failure == "nonzero":
            return SimpleNamespace(returncode=1, stderr=SECRET)
        if failure is subprocess.TimeoutExpired:
            raise failure(argv, 5, stderr=SECRET)
        raise failure(SECRET)

    monkeypatch.setattr(subprocess, "run", run)
    ready = handoff()
    assert not notices
    ready.drain()
    assert len(notices) == 1 and notices[0].startswith(f"Close this message, then open {BASE} manually.")
    if failure != "nonzero":
        assert f"Browser did not open ({failure.__name__})" in caplog.text
    assert SECRET not in notices[0] + caplog.text + str(capsys.readouterr())
    assert before == os.environ.copy()


def test_foreground_browser_outlives_the_wait_and_is_reaped(monkeypatch, caplog):
    from src.security.desktop_bootstrap import BootstrapResult, DesktopBootstrap

    notices, results = [], []
    finished = threading.Event()
    run = subprocess.run

    def foreground(argv, **options):
        assert argv[0] == "xdg-open"
        try:
            child = run([sys.executable, "-B", "-c", "import time; time.sleep(30)"],
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **options)
            results.append(child.returncode)
            return child
        finally:
            finished.set()

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(subprocess, "run", foreground)
    monkeypatch.setattr(app, "_tell_user", notices.append)
    ready = app.LaunchReady()
    ready.bootstrap = DesktopBootstrap(lifetime=60)
    path = ready.sign_in_path()
    ready.serving(BASE)
    with caplog.at_level(logging.INFO, logger=app.log.name):
        worker = app._open_browser_when_ready(ready, "::1", 0, path)
        worker.join(9)
        ready.drain()
        assert not worker.is_alive() and not notices
        assert not finished.is_set()
        assert len([line for line in caplog.messages if BASE in line and "manually" in line]) == 1
        assert finished.wait(35) and results == [0]
        ready.drain()
        assert not notices and "Browser did not open" not in caplog.text
        assert path.split("=")[1] not in caplog.text
        assert ready.bootstrap.consume(path.split("=")[1]) is BootstrapResult.CONSUMED


def test_copy_is_only_adjusted_for_frozen_linux():
    from src.core.external_env import external_env

    original = {"LD_LIBRARY_PATH": "bundle", "LD_LIBRARY_PATH_ORIG": "", "OTHER": "keep"}
    for platform, frozen in [("win32", True), ("darwin", True), ("linux", False)]:
        child = external_env(original, platform=platform, frozen=frozen)
        assert child == original and child is not original


def test_late_publication_only_offers_manual_visit(monkeypatch, capsys):
    notices = []
    monkeypatch.setattr(app, "_tell_user", notices.append)
    ready = app.LaunchReady(desktop_fallback=True)
    opened = []
    worker = app._open_browser_when_ready(ready, "::1", 0, opener=opened.append, wait=0)
    worker.join()
    line = capsys.readouterr().err
    assert "Browser did not open" in line and "://" not in line and "Ctrl+C" in line
    assert not notices
    ready.serving(BASE)
    ready.drain()
    ready.drain()
    assert not opened
    assert len(notices) == 1
    assert BASE in notices[0] and "Ctrl+C" in notices[0]


def test_slow_success_is_never_reported_as_a_failure(monkeypatch, caplog):
    times = [0.0]
    notices = []
    monkeypatch.setattr(app, "_tell_user", notices.append)
    ready = app.LaunchReady()
    ready.serving(BASE)

    def slow(url):
        times[0] += 6
        return True

    app._open_browser_when_ready(ready, "::1", 0, opener=slow, clock=lambda: times[0]).join()
    ready.drain()
    assert not notices and "Browser did not open" not in caplog.text


def test_worker_does_not_wait_forever_for_a_browser(monkeypatch, caplog):
    release = threading.Event()
    waits = []
    notices = []
    monkeypatch.setattr(app, "_tell_user", notices.append)
    ready = app.LaunchReady()
    ready.serving(BASE)

    def wait(self, seconds):
        waits.append(seconds)
        raise queue.Empty

    caplog.set_level(logging.INFO, logger=app.log.name)
    monkeypatch.setattr(queue.Queue, "get", lambda self, timeout: wait(self, timeout))
    try:
        app._open_browser_when_ready(ready, "::1", 0, opener=lambda url: release.wait(),
                                     clock=lambda: 1).join()
    finally:
        release.set()
    ready.drain()
    assert waits == [5] and not notices
    assert f"If no page appeared, open {BASE} manually." in caplog.messages


def test_owner_handles_failure_and_one_retry(monkeypatch, capsys, caplog):
    from src.ui.web import app as webapp

    parent = threading.get_ident()
    opened = []
    notices = []
    helpers = []
    original = app._open_browser_when_ready
    listener = SimpleNamespace(server_port=46213, service_actions=lambda: None,
                               server_close=lambda: None)
    holder = None

    def attempt(*a, **kw):
        worker = original(*a, **kw)
        helpers.append(worker)
        return worker

    def fail(url):
        opened.append(url)
        raise OSError(SECRET + url)

    def ask(text):
        notices.append((threading.get_ident(), text))
        return True

    def serve():
        listener.service_actions()
        for worker in helpers:
            worker.join()
            listener.service_actions()
        listener.service_actions()

    def launch(*a, ready, desktop_token, **kw):
        nonlocal holder
        holder = desktop_token
        assert holder.credential is None
        runtime = SimpleNamespace(close=lambda: None)
        config = {"cc_runtime_cleanup": runtime}
        return webapp._serve_owned(lambda port: SimpleNamespace(config=config), "::1", 0,
                                   "https", {}, ready)

    listener.serve_forever = serve
    monkeypatch.setattr("werkzeug.serving.make_server", lambda *a, **kw: listener)
    monkeypatch.setattr(app, "_open_browser_when_ready", attempt)
    monkeypatch.setattr(webapp, "launch_web", launch)
    monkeypatch.setattr(app, "has_display", lambda: True)
    monkeypatch.setattr(app, "can_show_windows", lambda: True)
    monkeypatch.setattr(app, "_ask_box", ask)
    monkeypatch.setattr(app, "_tell_user", ask)
    monkeypatch.setattr(webbrowser, "open", fail)
    monkeypatch.setattr(sys, "stderr", None)
    assert app._launch_web(None, None, None, None, desktop_fallback=True) == 0
    assert len(opened) == len(notices) == 2
    assert all(url.startswith(BASE + "/desktop-auth?token=") for url in opened)
    assert opened[0] != opened[1]
    assert all(tid == parent and text.startswith(f"Close this message, then open {BASE} manually.")
               and "Ctrl+C" in text for tid, text in notices)
    assert "terminal" in notices[-1][1]
    seen = str(notices) + caplog.text + str(capsys.readouterr())
    assert SECRET not in seen and "token=" not in seen
    assert all(url.split("=")[1] not in seen for url in opened)


def test_opener_secret_never_reaches_diagnostics(monkeypatch, caplog, capsys):
    from src.core import diagnostics

    ring = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "get_ring_handler", lambda: ring)
    notices = []
    monkeypatch.setattr(app, "_tell_user", notices.append)
    password = "synthetic-password-sentinel"

    def fail(url):
        raise RuntimeError(url + password)

    app.log.addHandler(ring)
    try:
        ready = handoff(fail)
        ready.drain()
    finally:
        app.log.removeHandler(ring)
    report = diagnostics.build_report("", facts={}, logs="this_run",
                                      known=diagnostics.redaction.Known())
    assert "Browser did not open" in report.text
    for value in (SECRET, password):
        assert value not in report.text + str(notices) + caplog.text + str(capsys.readouterr())


def test_helper_failure_reaches_owner_without_exception_text(monkeypatch, caplog, capsys):
    ready = app.LaunchReady()
    notices = []
    monkeypatch.setattr(app, "_tell_user", notices.append)

    def broken(*args, **kwargs):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(app, "threading", SimpleNamespace(Thread=broken))
    assert app._open_browser_when_ready(ready, "::1", 0) is None
    ready.serving(BASE)
    ready.drain()
    assert BASE in notices[0] and "password" in notices[0]
    assert SECRET not in caplog.text + str(notices) + str(capsys.readouterr())
