"""qFlipper and Rayhunter run on request threads outside the engine, so closing the app must
wait for their reservations. This includes backups, which write local files. Only one
qFlipper command may run at once.

Fake tools request a close mid-run. A second request gets its own Flask context to avoid
sharing g. No programs, ports or network access are needed.
"""
from __future__ import annotations

import contextvars
import sys
import threading
from pathlib import Path
from typing import NamedTuple

import pytest

from src.core import flash_core, qflipper_tool, tool_process
from src.core.backends import adb_backend
from src.ui.web import server_lifecycle
from src.ui.web.server_lifecycle import CloseWork
from tests.test_a_write_is_marked_when_its_tool_starts import RUNNER_AT, place_of, port_named
from tests.test_web_send_gate import _creds, rig, settings  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent

CLI = "C:/tools/qFlipper-cli.exe"
FLIPPER = "the Flipper over USB"
FIRMWARE = "The board may be left without working firmware."
INCOMPLETE = "The backup folder would be left incomplete."
CLOSING = "Cyber Controller is closing, so this was not started."


@pytest.fixture(autouse=True)
def _a_close_that_waits_for_nothing(monkeypatch):
    """A leaked reservation would stall teardown for 15 minutes. A zero timeout reports
    it immediately.
    """
    monkeypatch.setattr(server_lifecycle, "FLASH_WAIT_SECONDS", 0)


class Tool:
    """Record each invocation and call *inside* on the first, while the reservation is
    live.
    """

    def __init__(self, web, monkeypatch, inside=None):
        self.web, self.inside, self.argvs, self.seen = web, inside, [], []
        monkeypatch.setattr(flash_core, "_run_stream", self.run)

    def run(self, argv, on_line, *, result=False):
        self.argvs.append(argv)
        if len(self.argvs) == 1:
            if self.inside is not None:
                self.inside()
            self.seen.append((self.web.app.extensions["cc_close_hold"].request(),
                              self.web.app.extensions["cc_runtime_work"].snapshot()))
        return flash_core.StreamResult(0, True)


@pytest.fixture
def here(rig, monkeypatch):  # noqa: F811
    """The app, with qFlipper-cli found, and requests made at this computer."""
    monkeypatch.setattr(qflipper_tool, "find_qflipper",
                        lambda: qflipper_tool.QFlipperTools(CLI, None, "PATH"))
    rig.start()
    return rig


def control(web, op, folder):
    body = {"op": op, "confirm": True}
    if op in ("backup", "restore"):
        body["path"] = str(folder)
    return web.post("/api/qflipper/control", body)


def apart(call):
    """Make *call* in a context of its own, as a request of another thread would be made."""
    return contextvars.Context().run(call)


def nothing_reserved(web):
    return web.app.extensions["cc_runtime_work"].snapshot() == ()


@pytest.mark.parametrize("op, kind, sentence", [
    ("update", "qFlipper update", FIRMWARE),
    ("restore", "qFlipper restore", FIRMWARE),
    ("erase", "erase", "The erase may still be running on the chip."),
    ("wipe", "qFlipper wipe", FIRMWARE),
])
def test_a_qflipper_write_is_named_by_the_close_and_held_until_it_ends(
        here, monkeypatch, tmp_path, op, kind, sentence):
    tool = Tool(here, monkeypatch)

    answer = control(here, op, tmp_path)

    assert answer.status_code == 200, answer.get_json()
    (decision, _work), = tool.seen
    assert decision.may_close is False
    assert decision.work == (CloseWork(kind, FLIPPER, "unknown", sentence, False, "on"),)
    assert nothing_reserved(here)


def test_a_qflipper_backup_is_named_by_the_close_and_held_until_it_ends(here, monkeypatch,
                                                                       tmp_path):
    """A backup only reads the Flipper, and writes a folder of this computer: a close in its
    middle leaves a folder that looks like a backup and is not whole."""
    tool = Tool(here, monkeypatch)

    answer = control(here, "backup", tmp_path)

    assert (answer.status_code, answer.get_json()["wrote"]) == (200, False)
    (decision, _work), = tool.seen
    assert decision.may_close is False
    assert decision.work == (CloseWork("qFlipper backup", FLIPPER, "unknown", INCOMPLETE, False,
                                       "on"),)
    assert nothing_reserved(here)


@pytest.mark.parametrize("op", ["update", "restore", "erase", "wipe", "backup"])
def test_a_close_wait_that_runs_out_names_the_qflipper_op_it_waited_for(here, monkeypatch,
                                                                       tmp_path, op):
    """The close's error, which the close notice shows, names the op by its own name."""
    ran_out = []

    def wait_runs_out():
        with pytest.raises(TimeoutError) as error:
            here.app.extensions["cc_runtime_work"].close(0, 0)
        ran_out.append(str(error.value))

    Tool(here, monkeypatch, wait_runs_out)

    answer = control(here, op, tmp_path)

    assert answer.status_code == 200
    assert ran_out == [f"still running after the close wait: qFlipper {op}"]


def test_the_close_waits_for_a_qflipper_backup_on_another_thread(here, monkeypatch, tmp_path):
    """The test controls when the backup ends. The timeout must outlast it."""
    monkeypatch.setattr(server_lifecycle, "FLASH_WAIT_SECONDS", 120)
    entered, finish = threading.Event(), threading.Event()

    def backup(argv, on_line, *, result=False):
        entered.set()
        assert finish.wait(timeout=60), "the test never let the backup end"
        return flash_core.StreamResult(0, True)

    monkeypatch.setattr(flash_core, "_run_stream", backup)
    close, safe, answers = here.app.extensions["cc_close_hold"], threading.Event(), []
    close.on_safe(safe.set)
    running = threading.Thread(target=lambda: answers.append(control(here, "backup", tmp_path)),
                               daemon=True)
    running.start()
    try:
        assert entered.wait(timeout=60)
        decision = close.request()
        close.close_when_safe()

        assert decision.may_close is False
        assert [item.consequence for item in decision.work] == [INCOMPLETE]
        assert not safe.is_set()
    finally:
        finish.set()
        running.join(timeout=60)
    assert safe.wait(timeout=60)
    assert [answer.status_code for answer in answers] == [200]


def test_a_qflipper_write_that_raises_is_let_go(here, monkeypatch, tmp_path):
    def raises(argv, on_line, *, result=False):
        raise RuntimeError("the stand-in of the tool broke")

    monkeypatch.setattr(flash_core, "_run_stream", raises)
    here.app.testing = False

    answer = control(here, "wipe", tmp_path)

    assert answer.status_code == 500
    assert nothing_reserved(here)


@pytest.mark.parametrize("op", ["wipe", "backup"])
def test_a_qflipper_op_let_in_before_the_close_began_is_not_started(here, monkeypatch, tmp_path,
                                                                    op):
    tool = Tool(here, monkeypatch)

    def found_as_the_close_begins():
        here.app.extensions["cc_begin_close"]()
        return qflipper_tool.QFlipperTools(CLI, None, "PATH")

    monkeypatch.setattr(qflipper_tool, "find_qflipper", found_as_the_close_begins)

    answer = control(here, op, tmp_path)

    assert (answer.status_code, answer.get_json()) == (503, {"error": CLOSING})
    assert tool.argvs == []
    assert nothing_reserved(here)


class CloseAtTheLock:
    """Start closing on the thread that armed the lock, just before it acquires
    _start_lock. Only a check inside the lock can see this close.
    """

    def __init__(self, web):
        begin = web.app.extensions["cc_begin_close"]
        self.cell = dict(zip(begin.__code__.co_freevars, begin.__closure__))["_start_lock"]
        self.lock, self.begin, self.armed = self.cell.cell_contents, begin, None
        self.cell.cell_contents = self

    def arm(self):
        self.armed = threading.current_thread()

    def __enter__(self):
        if self.armed is threading.current_thread():
            self.armed = None
            self.begin()
        return self.lock.__enter__()

    def __exit__(self, *exc):
        return self.lock.__exit__(*exc)


@pytest.mark.parametrize("op", ["wipe", "backup"])
def test_a_qflipper_op_that_comes_to_the_lock_as_the_close_begins_is_not_started(
        here, monkeypatch, tmp_path, op):
    tool, lock = Tool(here, monkeypatch), CloseAtTheLock(here)

    def found_and_armed():
        lock.arm()
        return qflipper_tool.QFlipperTools(CLI, None, "PATH")

    monkeypatch.setattr(qflipper_tool, "find_qflipper", found_and_armed)

    answer = control(here, op, tmp_path)

    assert (answer.status_code, answer.get_json()) == (503, {"error": CLOSING})
    assert tool.argvs == []
    assert nothing_reserved(here)


def test_a_second_qflipper_write_is_refused_while_one_runs(here, monkeypatch, tmp_path):
    second = []
    tool = Tool(here, monkeypatch, inside=lambda: second.append(
        apart(lambda: control(here, "update", tmp_path))))

    answer = control(here, "wipe", tmp_path)

    assert answer.status_code == 200
    (refused,) = second
    assert (refused.status_code, refused.get_json()) == (409, {
        "error": "A qFlipper wipe is running on the Flipper. Wait for it to end, then try "
                 "again."})
    assert tool.argvs == [qflipper_tool.build_wipe_argv(CLI)]
    (decision, _work), = tool.seen
    assert [item.kind for item in decision.work] == ["qFlipper wipe"]
    assert nothing_reserved(here)


def test_a_qflipper_write_is_taken_once_the_one_before_has_ended(here, monkeypatch, tmp_path):
    argvs = []
    monkeypatch.setattr(flash_core, "_run_stream", lambda argv, on_line, *, result=False: (
        argvs.append(argv) or flash_core.StreamResult(0, True)))

    first = control(here, "wipe", tmp_path)
    second = control(here, "update", tmp_path)

    assert (first.status_code, second.status_code) == (200, 200)
    assert argvs == [qflipper_tool.build_wipe_argv(CLI),
                          qflipper_tool.build_official_update_argv(CLI, "release")]


def test_a_backup_is_refused_while_a_qflipper_write_runs(here, monkeypatch, tmp_path):
    second = []
    tool = Tool(here, monkeypatch, inside=lambda: second.append(
        apart(lambda: control(here, "backup", tmp_path))))

    control(here, "wipe", tmp_path)

    assert [(answer.status_code, answer.get_json()) for answer in second] == [(409, {
        "error": "A qFlipper wipe is running on the Flipper. Wait for it to end, then try "
                 "again."})]
    assert tool.argvs == [qflipper_tool.build_wipe_argv(CLI)]


def test_a_qflipper_write_is_refused_while_a_backup_runs(here, monkeypatch, tmp_path):
    second = []
    tool = Tool(here, monkeypatch, inside=lambda: second.append(
        apart(lambda: control(here, "wipe", tmp_path))))

    control(here, "backup", tmp_path)

    assert [(answer.status_code, answer.get_json()) for answer in second] == [(409, {
        "error": "A qFlipper backup is running on the Flipper. Wait for it to end, then try "
                 "again."})]
    assert tool.argvs == [qflipper_tool.build_backup_argv(CLI, str(tmp_path))]
    assert nothing_reserved(here)


def install(web):
    return web.post("/api/rayhunter/install",
                    {"admin_password": "a-password-of-a-test", "admin_ip": "192.168.1.1"})


def test_a_rayhunter_install_is_named_by_the_close_and_held_until_it_ends(
        rig, monkeypatch):  # noqa: F811
    rig.start()
    seen = []

    def installs(password, on_line, *, mark, admin_ip, admin_username):
        seen.append(rig.app.extensions["cc_close_hold"].request())
        return adb_backend.Installed(0, True)

    monkeypatch.setattr(adb_backend, "orbic_subnet_conflict", lambda admin_ip: {
        "conflict": False})
    monkeypatch.setattr(adb_backend, "install_orbic_network", installs)

    answer = install(rig)

    assert answer.status_code == 200
    (decision,) = seen
    assert decision.may_close is False
    assert decision.work == (CloseWork("Rayhunter install", "the Orbic at 192.168.1.1", "unknown",
                                       FIRMWARE, False, "on"),)
    assert nothing_reserved(rig)


def test_a_rayhunter_install_let_in_before_the_close_began_is_not_started(
        rig, monkeypatch):  # noqa: F811
    rig.start()
    installed = []

    def conflict_as_the_close_begins(admin_ip):
        rig.app.extensions["cc_begin_close"]()
        return {"conflict": False}

    monkeypatch.setattr(adb_backend, "orbic_subnet_conflict", conflict_as_the_close_begins)
    monkeypatch.setattr(adb_backend, "install_orbic_network",
                        lambda *args, **kwargs: installed.append(args)
                        or adb_backend.Installed(0, True))

    answer = install(rig)

    assert (answer.status_code, answer.get_json()) == (503, {"error": CLOSING})
    assert installed == []
    assert nothing_reserved(rig)


def test_a_rayhunter_install_that_raises_is_let_go(rig, monkeypatch):  # noqa: F811
    rig.start()
    rig.app.testing = False

    def raises(password, on_line, *, mark, admin_ip, admin_username):
        raise RuntimeError("the stand-in of the installer broke")

    monkeypatch.setattr(adb_backend, "orbic_subnet_conflict", lambda admin_ip: {
        "conflict": False})
    monkeypatch.setattr(adb_backend, "install_orbic_network", raises)

    answer = install(rig)

    assert answer.status_code == 500
    assert nothing_reserved(rig)


def test_a_qflipper_write_runs_beside_a_rayhunter_install(here, monkeypatch, tmp_path):
    """Only a run of qFlipper-cli keeps another from starting: other work that must finish does
    not."""
    tool, second = Tool(here, monkeypatch), []

    def installs(password, on_line, *, mark, admin_ip, admin_username):
        second.append(apart(lambda: control(here, "wipe", tmp_path)))
        return adb_backend.Installed(0, True)

    monkeypatch.setattr(adb_backend, "orbic_subnet_conflict", lambda admin_ip: {
        "conflict": False})
    monkeypatch.setattr(adb_backend, "install_orbic_network", installs)

    install(here)

    assert [answer.status_code for answer in second] == [200]
    assert tool.argvs == [qflipper_tool.build_wipe_argv(CLI)]


ADB = "src/core/backends/adb_backend.py"
WEB = "src/ui/web/app.py"
#: The Orbic's address a person names, which is not the installer's own.
ADDRESS = "192.168.8.1"


def test_the_rayhunter_installer_is_told_the_orbic_the_close_holds(rig, monkeypatch):  # noqa: F811
    """Follow the requested Orbic address to the fake installer and its reservation."""
    rig.start()
    seen = []

    def run(argv, on_line, **how):
        seen.append((argv[argv.index("--admin-ip") + 1],
                     rig.app.extensions["cc_close_hold"].request().work))
        return 0

    monkeypatch.setattr(adb_backend, "find_installer", lambda: "C:/tools/rayhunter-installer.exe")
    monkeypatch.setattr(adb_backend, "orbic_subnet_conflict", lambda admin_ip: {
        "conflict": False})
    monkeypatch.setattr(tool_process, "run", run)

    answer = rig.post("/api/rayhunter/install",
                      {"admin_password": "a-password-of-a-test", "admin_ip": ADDRESS})

    assert answer.status_code == 200
    (told, work), = seen
    assert told == ADDRESS
    assert [item.target for item in work] == [f"the Orbic at {ADDRESS}"]


@pytest.mark.parametrize("op", ["update", "restore", "erase", "wipe"])
def test_qflipper_cli_is_told_no_board_and_the_close_holds_the_flipper(here, monkeypatch,
                                                                       tmp_path, op):
    """qFlipper-cli finds the Flipper itself, so its command names no port, and what is held is
    the reservation's own: the Flipper over USB."""
    tool = Tool(here, monkeypatch)

    control(here, op, tmp_path)

    (argv,) = tool.argvs
    (decision, _work), = tool.seen
    assert port_named(argv) is None
    assert [item.target for item in decision.work] == [FLIPPER]


class Witnessed(NamedTuple):
    """Close status, reserved work and the result of a second request while the tool is
    running.
    """

    may_close: bool
    named: tuple
    second_started: bool


def a_qflipper_op(op: str):
    def way(web, monkeypatch, tmp_path):
        monkeypatch.setattr(qflipper_tool, "find_qflipper",
                            lambda: qflipper_tool.QFlipperTools(CLI, None, "PATH"))
        kind = "erase" if op == "erase" else f"qFlipper {op}"
        return (lambda: control(web, op, tmp_path)), ((kind, FLIPPER),)

    return way


def a_rayhunter_install(web, monkeypatch, tmp_path):
    monkeypatch.setattr(adb_backend, "find_installer",
                        lambda: "C:/tools/rayhunter-installer.exe")
    monkeypatch.setattr(adb_backend, "orbic_subnet_conflict", lambda admin_ip: {
        "conflict": False})
    return (lambda: install(web)), (("Rayhunter install", "the Orbic at 192.168.1.1"),)


#: Each start the web app makes itself, with a request and the work that closing the app should
#: report.
WITNESSES = {
    (WEB, "create_app.api_qflipper_control"): {
        f"a qFlipper {op}": a_qflipper_op(op)
        for op in ("update", "restore", "erase", "wipe", "backup")},
    (ADB, "_default_installer_runner"): {"a Rayhunter install": a_rayhunter_install},
}
#: The runner each place starts its tool with, as RUNNER_AT names it.
STARTED_WITH = {
    (WEB, "create_app.api_qflipper_control"): "flash_core._run_stream",
    (ADB, "_default_installer_runner"): "tool_process.run",
}
EACH_WITNESS = [(file, place, way) for (file, place), ways in WITNESSES.items() for way in ways]


def test_every_qflipper_op_has_its_witness():
    assert sorted(WITNESSES[(WEB, "create_app.api_qflipper_control")]) == sorted(
        f"a qFlipper {op}" for op in qflipper_tool.CONTROL_OPS)


def noting_marks(monkeypatch) -> list:
    """Each mark made while the test runs."""
    made, make = [], tool_process._write_mark

    def noted(label, live):
        made.append(make(label, live))
        return made[-1]

    monkeypatch.setattr(tool_process, "_write_mark", noted)
    return made


@pytest.mark.parametrize("file, place, way", EACH_WITNESS,
                         ids=[way for _file, _place, way in EACH_WITNESS])
def test_a_reserved_start_is_held_while_its_tool_runs(
        rig, monkeypatch, tmp_path, file, place, way):  # noqa: F811
    """Check at tool startup so a late reservation cannot hide an unprotected start. A
    repeat request must fail without starting the tool again. A write is handed the very mark
    the tracker made with its reservation, live while the tool runs and dead once the request
    has answered; a backup reads the Flipper and says so, with no mark.
    """
    rig.start()
    ask, named = WITNESSES[(file, place)][way](rig, monkeypatch, tmp_path)
    module, name, ended = RUNNER_AT[STARTED_WITH[(file, place)]]
    before, witnessed, inside, handed = getattr(module, name), [], [], []
    made = noting_marks(monkeypatch)

    def tool(*args, **kwargs):
        caller = sys._getframe(1)
        if (Path(caller.f_code.co_filename).resolve() != ROOT / file
                or place_of(caller.f_code) != place):
            return before(*args, **kwargs)
        inside.append(True)
        if len(inside) == 1:
            command = args[0]
            touches = getattr(command, "touches", None)
            handed.append((type(command), touches,
                           isinstance(touches, tool_process.WriteMark)
                           and touches._why_not() == ""))
            decision = rig.app.extensions["cc_close_hold"].request()
            apart(ask)
            witnessed.append(Witnessed(decision.may_close,
                                       tuple((item.kind, item.target) for item in decision.work),
                                       len(inside) > 1))
            inside.clear()
        return ended(*args, **kwargs)

    monkeypatch.setattr(module, name, tool)

    answer = ask()

    assert witnessed == [Witnessed(False, named, False)]
    assert answer.status_code == 200
    assert nothing_reserved(rig)
    if way == "a qFlipper backup":
        assert made == []
        assert handed == [(tool_process.Command, tool_process.Touch.READS_BOARD, False)]
        return
    # A second qFlipper request is refused at the Flipper's hold, before it reserves; a second
    # install reserves, and is refused by the installer's own hold before it starts.
    assert len(made) == (2 if way == "a Rayhunter install" else 1)
    assert handed == [(tool_process.Command, made[0], True)]
    monkeypatch.setattr(tool_process.subprocess, "Popen", lambda *a, **k: pytest.fail(
        "a process was created"))
    for mark in made:
        with pytest.raises(tool_process.StaleMark):
            tool_process.run(tool_process.Command(["a-tool"], mark), print, echo="$ a-tool",
                             name="a-tool", silence=1)
