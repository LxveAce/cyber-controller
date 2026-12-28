"""The host shell requires explicit consent and a loopback connection. LAN mode disables it even
for local clients.
"""
from __future__ import annotations

import os
import threading
import time

import pytest

from src.core.host_shell import (
    HostShellSession,
    Wrote,
    availability_from_env,
    default_shell,
    host_shell_availability,
)
from tests.support.shell_process import stand_in


def test_disabled_without_consent():
    ok, reason = host_shell_availability(is_loopback=True, allow_lan=False, consent=False)
    assert ok is False
    assert "CC_WEB_HOST_SHELL=1" in reason


def test_refused_when_lan_exposed_even_with_consent():
    ok, reason = host_shell_availability(is_loopback=True, allow_lan=True, consent=True)
    assert ok is False
    assert "LAN" in reason


def test_refused_when_not_loopback():
    ok, reason = host_shell_availability(is_loopback=False, allow_lan=False, consent=True)
    assert ok is False
    assert "loopback" in reason.lower()


def test_enabled_only_when_consent_and_loopback_and_not_lan():
    ok, reason = host_shell_availability(is_loopback=True, allow_lan=False, consent=True)
    assert ok is True
    assert reason == "enabled"


def test_availability_from_env(monkeypatch):
    monkeypatch.delenv("CC_WEB_HOST_SHELL", raising=False)
    monkeypatch.delenv("CC_WEB_ALLOW_LAN", raising=False)
    assert availability_from_env(is_loopback=True)[0] is False

    monkeypatch.setenv("CC_WEB_HOST_SHELL", "1")
    assert availability_from_env(is_loopback=True)[0] is True

    monkeypatch.setenv("CC_WEB_ALLOW_LAN", "1")
    assert availability_from_env(is_loopback=True)[0] is False

    monkeypatch.setenv("CC_WEB_ALLOW_LAN", "0")
    assert availability_from_env(is_loopback=False)[0] is False


def test_default_shell_is_platform_appropriate(monkeypatch):
    monkeypatch.delenv("CC_HOST_SHELL_CMD", raising=False)
    cmd = default_shell()
    assert isinstance(cmd, list) and cmd and isinstance(cmd[0], str)
    if os.name == "nt":
        assert cmd[0].lower().endswith("cmd.exe") or "COMSPEC" not in os.environ
    else:
        assert cmd[0].startswith("/")


def test_shell_cmd_override(monkeypatch):
    monkeypatch.setenv("CC_HOST_SHELL_CMD", "/opt/custom/sh")
    assert default_shell() == ["/opt/custom/sh"]


class _Collector:
    def __init__(self):
        self.buf = []
        self.got = threading.Event()
        self._token = None

    def watch(self, token):
        self._token = token

    def __call__(self, text):
        self.buf.append(text)
        if self._token and self._token in "".join(self.buf):
            self.got.set()

    @property
    def text(self):
        return "".join(self.buf)


def test_echo_roundtrip_and_kill():
    token = "CC_HOSTSHELL_OK_9F3A"
    sink = _Collector()
    sink.watch(token)
    sess = HostShellSession(sink)
    sess.start()
    try:
        assert sess.is_alive
        sess.send_line(f"echo {token}")
        assert sink.got.wait(timeout=12), f"token not seen; output so far: {sink.text!r}"
        assert token in sink.text
    finally:
        sess.kill()
    for _ in range(30):
        if not sess.is_alive:
            break
        time.sleep(0.1)
    assert not sess.is_alive


def test_start_is_idempotent_and_write_after_kill_is_safe():
    sess = HostShellSession(lambda _t: None)
    sess.start()
    proc1 = sess._proc
    sess.start()
    assert sess._proc is proc1
    sess.kill()
    sess.write("echo nope\n")
    sess.send_line("echo nope")


def test_exit_notice_emitted_when_shell_ends():
    notices = _Collector()
    sess = HostShellSession(notices)
    sess.start()
    sess.kill()
    # the reader's finally-branch emits an "[host shell exited...]" line
    deadline = time.time() + 5
    while time.time() < deadline and "host shell exited" not in notices.text:
        time.sleep(0.1)
    assert "host shell exited" in notices.text


def test_a_line_says_whether_it_reached_the_shell(monkeypatch):
    started = stand_in(monkeypatch)
    sess = HostShellSession(lambda _text: None)
    assert sess.send_line("before the start") is Wrote.CLOSED
    sess.start()
    shell, = started
    assert sess.send_line("dir\r\n") is Wrote.WRITTEN
    assert shell.lines == ["dir"]
    shell.leaves()
    assert sess.send_line("after the end") is Wrote.CLOSED
    assert shell.lines == ["dir"]


@pytest.mark.parametrize("where", ["write", "flush"])
def test_a_write_that_raises_is_uncertain(monkeypatch, where):
    started = stand_in(monkeypatch)
    sess = HostShellSession(lambda _text: None)
    sess.start()
    started[0].broken = where
    assert sess.write("dir\n") is Wrote.UNCERTAIN
    sess.kill()


def test_a_line_the_pipe_takes_in_parts_goes_whole(monkeypatch):
    started = stand_in(monkeypatch)
    sess = HostShellSession(lambda _text: None)
    sess.start()
    shell, = started
    whole = shell.stdin.write
    shell.stdin.write = lambda data: whole(bytes(data)[:3])
    assert sess.send_line("a longer line") is Wrote.WRITTEN
    assert shell.lines == ["a longer line"]
    sess.kill()


def test_a_shell_that_stops_reading_can_still_be_ended(monkeypatch):
    started = stand_in(monkeypatch)
    sess = HostShellSession(lambda _text: None)
    sess.start()
    shell, = started
    writing, ended = threading.Event(), threading.Event()

    def blocked(_data):
        writing.set()
        ended.wait(10)
        raise BrokenPipeError("the reader is gone")

    shell.stdin.write = blocked
    wrote = []
    writer = threading.Thread(target=lambda: wrote.append(sess.send_line("dir")))
    writer.start()
    assert writing.wait(5)
    killer = threading.Thread(target=sess.kill)
    killer.start()
    killer.join(5)
    held = killer.is_alive()
    ended.set()
    writer.join(5)
    killer.join(5)
    assert not held and not sess.is_alive
    assert wrote == [Wrote.UNCERTAIN]


def test_a_line_that_waited_is_judged_again_before_it_is_written(monkeypatch):
    started = stand_in(monkeypatch)
    sess = HostShellSession(lambda _text: None)
    sess.start()
    shell, = started
    writing, go_on = threading.Event(), threading.Event()
    whole, allowed, wrote = shell.stdin.write, [True], []

    def slow(data):
        writing.set()
        go_on.wait(10)
        return whole(data)

    shell.stdin.write = slow
    first = threading.Thread(target=lambda: wrote.append(sess.send_line("first")))
    first.start()
    assert writing.wait(5)
    second = threading.Thread(target=lambda: wrote.append(
        sess.send_line("second", still=lambda: allowed[0])))
    second.start()
    allowed[0] = False
    go_on.set()
    first.join(5)
    second.join(5)
    assert wrote == [Wrote.WRITTEN, Wrote.CLOSED] and shell.lines == ["first"]
    sess.kill()


@pytest.mark.parametrize("told", [True, False])
def test_an_exit_is_told_once_while_another_program_holds_the_output(monkeypatch, told):
    started = stand_in(monkeypatch)
    printed, codes = _Collector(), []
    heard = threading.Event()

    def ended(code):
        codes.append(code)
        heard.set()

    printed.watch("exited")
    sess = HostShellSession(printed, **({"on_exit": ended} if told else {}))
    sess.start()
    started[0].leaves_its_output_held(3)
    assert (heard if told else printed.got).wait(5)
    started[0].closes_its_output()
    sess._reader.join(5)
    assert codes == ([3] if told else [])
    assert printed.text == ("" if told else "\r\n[host shell exited (code 3)]\r\n")


def test_an_output_that_ends_before_its_process_is_no_exit(monkeypatch):
    started = stand_in(monkeypatch)
    printed = _Collector()
    sess = HostShellSession(printed)
    sess.start()
    started[0].closes_its_output()
    sess._reader.join(5)
    assert "exited" not in printed.text and "may still be running" in printed.text
    sess.kill()


@pytest.mark.parametrize("told", [True, False])
def test_the_end_is_told_once_as_a_code_or_as_words(monkeypatch, told):
    started = stand_in(monkeypatch)
    printed, codes = _Collector(), []
    sess = HostShellSession(printed, **({"on_exit": codes.append} if told else {}))
    sess.start()
    started[0].says("bye")
    started[0].leaves(3)
    sess._reader.join(5)
    assert codes == ([3] if told else [])
    assert printed.text == "bye" + ("" if told else "\r\n[host shell exited (code 3)]\r\n")
