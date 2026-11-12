"""scripts/check_installer.py: what it refuses to do, and the commands it runs.

The whole run needs a real installer and is made by the release job and by hand. These tests hold
the parts that keep it from harming an install that is already on the computer.
"""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="a Windows installer")


def _load():
    spec = importlib.util.spec_from_file_location(
        "check_installer", ROOT / "scripts" / "check_installer.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


checker = _load()


@pytest.fixture(autouse=True)
def nothing_installed_and_nothing_running(monkeypatch):
    monkeypatch.setattr(checker, "installed_entry", lambda app_id: None)
    monkeypatch.setattr(checker.smoke_web, "app_is_running", lambda: False)


def test_an_absent_or_empty_folder_on_a_free_computer_is_accepted(tmp_path):
    (tmp_path / "empty").mkdir()

    assert checker.refusal(tmp_path / "absent", checker.APP_ID) is None
    assert checker.refusal(tmp_path / "empty", checker.APP_ID) is None


def test_a_folder_that_holds_anything_is_refused(tmp_path):
    (tmp_path / "CyberController.exe").write_bytes(b"someone's app")
    a_file = tmp_path / "CyberController.exe"

    assert "is not an empty folder" in checker.refusal(tmp_path, checker.APP_ID)
    assert "is not an empty folder" in checker.refusal(a_file, checker.APP_ID)


def test_an_app_that_is_already_installed_is_never_replaced(tmp_path, monkeypatch):
    monkeypatch.setattr(checker, "installed_entry", lambda app_id: {
        "DisplayName": "Cyber Controller", "InstallLocation": "C:/Programs/CyberController"})

    said = checker.refusal(tmp_path / "absent", checker.APP_ID)

    assert "Cyber Controller is already installed on this computer" in said
    assert "C:/Programs/CyberController" in said and "--app-id" in said


def test_nothing_is_tried_while_a_cyber_controller_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(checker.smoke_web, "app_is_running", lambda: True)

    assert checker.refusal(tmp_path / "absent", checker.APP_ID) == checker.smoke_web.RUNNING


def test_a_refused_check_installs_nothing_and_fails(tmp_path, monkeypatch, capsys):
    (tmp_path / "taken").mkdir()
    (tmp_path / "taken" / "a file").write_text("x", encoding="utf-8")
    monkeypatch.setattr(checker, "run_to_the_end",
                        lambda *a, **k: pytest.fail("something was run"))

    report = checker.Check(tmp_path / "setup.exe", tmp_path / "taken", "2.1.0-beta.1",
                           logs=tmp_path).run()

    assert report["ok"] is False and len(report["steps"]) == 1
    assert report["steps"][0]["step"] == "this computer is free for the check"
    assert (tmp_path / "taken" / "a file").exists()
    assert "FAIL  this computer is free for the check" in capsys.readouterr().out


def test_the_install_is_silent_for_this_user_and_asks_nothing(tmp_path):
    command = checker.setup_command(Path("setup.exe"), tmp_path / "to here", tmp_path / "i.log",
                                    shortcuts=False)

    assert command[0] == "setup.exe"
    for switch in ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER", "/NOICONS"):
        assert switch in command
    assert f"/DIR={tmp_path / 'to here'}" in command and f"/LOG={tmp_path / 'i.log'}" in command
    with_shortcuts = checker.setup_command(Path("setup.exe"), tmp_path, tmp_path / "i.log", True)
    assert "/NOICONS" not in with_shortcuts and "/VERYSILENT" in with_shortcuts


def test_the_uninstall_is_silent_and_is_the_installed_uninstaller(tmp_path):
    command = checker.uninstall_command(tmp_path, tmp_path / "u.log")

    assert command[0] == str(tmp_path / "unins000.exe")
    assert command[1:4] == ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]


def test_the_default_identity_is_the_installer_scripts_own():
    script = (ROOT / "installer" / "cyber-controller.iss").read_text(encoding="utf-8")
    stated = re.search(r'#define MyAppId "\{(\{[0-9A-F-]+\})"', script)

    assert stated and stated.group(1) == checker.APP_ID
    assert "AppId={#MyAppId}" in script
    assert "DefaultDirName={autopf}\\{#MyAppDirName}" in script


def test_the_installer_script_empties_the_inner_folder_and_asks_for_the_running_app():
    script = (ROOT / "installer" / "cyber-controller.iss").read_text(encoding="utf-8")

    assert re.search(r'^\[InstallDelete\]\s*\n(;.*\n)*Type: filesandordirs; Name: '
                     r'"\{app\}\\_internal"', script, re.M)
    # The mutex is the one the app takes: tests/test_smoke_web.py holds that half.
    mutex = _load().smoke_web.MUTEX
    assert re.search(rf"^AppMutex={re.escape(mutex)}\s*$", script, re.M)
    assert re.search(r"^AllowNoIcons=yes\s*$", script, re.M)
    # A build with an identity of its own cannot default to the real app's folder or name.
    guard = script.split("#ifdef MyAppId")[1].split("#ifndef MyAppId")[0]
    assert guard.count("#error") == 2 and "MyAppDirName" in guard and "MyAppName" in guard


@windows_only
def test_a_command_is_run_to_the_end_of_everything_it_started(tmp_path):
    # The uninstaller copies itself, starts the copy and ends. The copy does the work.
    marker = tmp_path / "second-done.txt"
    second = ("import time, pathlib; time.sleep(1.5); "
              f"pathlib.Path({str(marker)!r}).write_text('done')")
    first = ("import subprocess, sys; "
             f"subprocess.Popen([sys.executable, '-c', {second!r}], "
             "creationflags=subprocess.CREATE_NO_WINDOW)")

    ran = checker.run_to_the_end([sys.executable, "-c", first], 60, visible=False)

    assert ran["exit_code"] == 0 and ran["ended_by_itself"] is True
    assert marker.read_text() == "done", "it returned before the second process had finished"


@windows_only
def test_a_command_that_does_not_end_is_stopped_and_said_to_have_been():
    ran = checker.run_to_the_end([sys.executable, "-c", "import time; time.sleep(60)"], 1.0,
                                 visible=False)

    assert ran["ended_by_itself"] is False and ran["exit_code"] == 1 and ran["seconds"] < 30
