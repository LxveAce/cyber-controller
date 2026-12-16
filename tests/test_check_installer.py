"""Protect existing installations when checking installer commands. Only the full release
check needs a real installer.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

from src.core.field.files import atomic_write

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


def install_parts(inner):
    for pattern in checker.build_installer.RADIO_FILES:
        atomic_write(inner / pattern.replace("*", "cp312-win_amd64"), b"stand-in")
    tools = inner / checker.build_installer.TOOL_PACKS
    atomic_write(tools / "a-tool-1.0-win.manifest.json", json.dumps(
        {"name": "a-tool-1.0-win", "tool": "a-tool", "version": "1.0"}).encode())
    atomic_write(tools / "a-tool-1.0-win.pack", b"stand-in")


def receipt(setup, *, app_id=None, app_name="Cyber Controller", dir_name="CyberController",
            version="2.1.0-beta.1"):
    setup.write_bytes(b"stand-in setup")
    path = setup.with_suffix(setup.suffix + ".receipt.json")
    path.write_text(json.dumps({"sha256": hashlib.sha256(setup.read_bytes()).hexdigest(),
                                "app_id": app_id or checker.APP_ID, "app_name": app_name,
                                "dir_name": dir_name, "version": version}), encoding="utf-8")
    return path


@pytest.mark.parametrize("damage", ["missing", "changed"])
def test_receipt_must_match_the_exact_setup_before_any_run(tmp_path, monkeypatch, damage):
    setup = tmp_path / "setup.exe"
    path = receipt(setup)
    if damage == "missing":
        path.unlink()
    else:
        setup.write_bytes(b"changed setup")
    monkeypatch.setattr(checker, "run_to_the_end", lambda *a, **k: pytest.fail("setup ran"))

    assert checker.main([str(setup), "--expect-version", "2.1.0-beta.1",
                         "--dir", str(tmp_path / "absent")]) == 1
    assert not (tmp_path / "absent").exists()


@pytest.mark.parametrize("binary_id,asserted_id", [
    ("{11111111-2222-3333-4444-555555555555}", checker.APP_ID),
    (checker.APP_ID, "{11111111-2222-3333-4444-555555555555}"),
])
def test_app_id_argument_only_asserts_receipt_identity(tmp_path, monkeypatch,
                                                        binary_id, asserted_id):
    setup = tmp_path / "setup.exe"
    name = "Cyber Controller" if binary_id == checker.APP_ID else "Cyber Controller Test"
    folder = "CyberController" if binary_id == checker.APP_ID else "CyberControllerTest"
    receipt(setup, app_id=binary_id, app_name=name, dir_name=folder)
    monkeypatch.setattr(checker, "run_to_the_end", lambda *a, **k: pytest.fail("setup ran"))
    monkeypatch.setattr(checker, "uninstall_command",
                        lambda *a, **k: pytest.fail("uninstaller selected"))

    assert checker.main([str(setup), "--expect-version", "2.1.0-beta.1",
                         "--dir", str(tmp_path / "absent"), "--app-id", asserted_id]) == 1


def test_a_test_installer_cannot_target_the_real_install(tmp_path, monkeypatch):
    setup = tmp_path / "setup.exe"
    test_id = "{11111111-2222-3333-4444-555555555555}"
    receipt(setup, app_id=test_id, app_name="Cyber Controller Test",
            dir_name="CyberControllerTest")
    target = tmp_path / "real-install"
    target.mkdir()
    monkeypatch.setattr(checker, "installed_entry", lambda app_id: (
        {"DisplayName": "Cyber Controller", "InstallLocation": str(target)}
        if app_id == checker.APP_ID else None))
    monkeypatch.setattr(checker, "run_to_the_end", lambda *a, **k: pytest.fail("setup ran"))
    monkeypatch.setattr(checker, "uninstall_command",
                        lambda *a, **k: pytest.fail("uninstaller selected"))

    assert checker.main([str(setup), "--expect-version", "2.1.0-beta.1",
                         "--dir", str(target), "--app-id", test_id]) == 1


def test_test_identity_can_use_a_distinct_folder_beside_a_real_install(tmp_path, monkeypatch):
    test_id = "{11111111-2222-3333-4444-555555555555}"
    real = tmp_path / "real-install"
    monkeypatch.setattr(checker, "installed_entry", lambda app_id: (
        {"DisplayName": "Cyber Controller", "InstallLocation": str(real)}
        if app_id == checker.APP_ID else None))

    assert checker.refusal(tmp_path / "test-install", test_id) is None


def test_version_argument_only_asserts_receipt_identity(tmp_path, monkeypatch):
    setup = tmp_path / "setup.exe"
    receipt(setup)
    monkeypatch.setattr(checker, "run_to_the_end", lambda *a, **k: pytest.fail("setup ran"))

    assert checker.main([str(setup), "--expect-version", "2.0.0",
                         "--dir", str(tmp_path / "absent")]) == 1


def test_test_identity_needs_its_own_name_and_folder(tmp_path, monkeypatch):
    setup = tmp_path / "setup.exe"
    receipt(setup, app_id="{11111111-2222-3333-4444-555555555555}")
    monkeypatch.setattr(checker, "run_to_the_end", lambda *a, **k: pytest.fail("setup ran"))

    assert checker.main([str(setup), "--expect-version", "2.1.0-beta.1",
                         "--dir", str(tmp_path / "absent")]) == 1


@pytest.mark.parametrize("ended", [True, False])
def test_test_identity_is_used_for_installed_entry_and_uninstall(tmp_path, monkeypatch, ended):
    test_id = "{11111111-2222-3333-4444-555555555555}"
    identity = checker.installer_receipt.Identity(test_id, "Cyber Controller Test",
                                                   "CyberControllerTest", "2.1.0-beta.1")
    directory = tmp_path / "installed"
    setup = tmp_path / "setup.exe"
    entry = None
    asked = []

    def installed(app_id):
        assert app_id == test_id
        asked.append(app_id)
        return entry

    def run(command, seconds, visible):
        nonlocal entry
        if command[0] == str(setup):
            directory.mkdir()
            for name in (checker.EXE, "unins000.exe"):
                (directory / name).write_bytes(b"stand-in")
            install_parts(directory / "_internal")
            entry = {"DisplayVersion": identity.version, "InstallLocation": str(directory),
                     "Inno Setup: Icon Group": None}
        else:
            assert command[0] == str(directory / "unins000.exe")
            import shutil
            shutil.rmtree(directory)
            entry = None
        # A launcher can exit successfully while its child times out.
        return {"command": command, "exit_code": 0, "ended_by_itself": ended}

    monkeypatch.setattr(checker, "installed_entry", installed)
    monkeypatch.setattr(checker, "run_to_the_end", run)
    monkeypatch.setattr(checker, "_data_folder", lambda: (False, 0))
    check = checker.Check(setup, directory, identity, logs=tmp_path)

    assert check.install("install") is ended
    assert check.uninstall((False, 0)) is ended
    if not ended:
        for step in check.report["steps"]:
            assert "timed out" in " ".join(step["problems"])
    assert asked == [test_id, test_id, test_id]


def test_a_silent_install_is_to_hold_every_optional_part(tmp_path):
    directory = tmp_path / "installed"
    install_parts(directory / "_internal")
    for name in (checker.EXE, "unins000.exe"):
        (directory / name).write_bytes(b"stand-in")
    check = checker.Check(tmp_path / "setup.exe", directory,
                          checker.installer_receipt.production_identity("2.1.0-beta.1"),
                          logs=tmp_path)

    assert check._files_in_place() == []
    (directory / "_internal" / "usb" / "core.py").unlink()
    (directory / "_internal" / "src" / "config" / "tools" / "a-tool-1.0-win.pack").unlink()
    assert check._files_in_place() == [
        "silent install missing _internal/usb/core.py",
        "silent install missing _internal/src/config/tools/a-tool-1.0-win.pack"]


@pytest.mark.parametrize("found,outcome", [
    ({"ok": True, "cannot_tell": None, "problems": [], "windows": ["main"]}, "passed"),
    ({"ok": False, "cannot_tell": None, "problems": ["no window"], "windows": []}, "failed"),
    ({"ok": False, "cannot_tell": None, "problems": [], "windows": []}, "failed"),
    ({"ok": False, "cannot_tell": "no WebView2 runtime", "problems": [], "windows": []},
     "inconclusive"),
])
def test_installed_window_has_three_outcomes(tmp_path, monkeypatch, found, outcome):
    monkeypatch.setattr(checker.smoke_window, "smoke", lambda *a, **k: found)
    check = checker.Check(tmp_path / "setup.exe", tmp_path / "install",
                          checker.installer_receipt.production_identity("2.1.0-beta.1"),
                          logs=tmp_path)

    passed = check.opens_its_window()

    assert passed is (outcome == "passed")
    assert check.report["steps"][0]["outcome"] == outcome


def test_hidden_desktop_sequence_records_the_evidence(tmp_path, monkeypatch, capsys):
    setup = tmp_path / "setup.exe"
    directory = tmp_path / "installed"
    logs = tmp_path / "logs"
    logs.mkdir()
    entry = None
    running = False
    commands = []

    def installed(app_id):
        assert app_id == checker.APP_ID
        return entry

    def run(command, seconds, visible):
        nonlocal entry
        assert visible is False
        assert 0 < seconds <= (60 if running else 180)
        stage = ("install", "install again", "installer refusal", "uninstaller refusal",
                 "uninstall")[len(commands)]
        assert f"Starting {stage}" in capsys.readouterr().out
        commands.append(command)
        if running:
            return {"command": command, "exit_code": 1, "ended_by_itself": True}
        if command[0] == str(setup):
            directory.mkdir(exist_ok=True)
            inner = directory / "_internal"
            if inner.exists():
                import shutil
                shutil.rmtree(inner)
            install_parts(inner)
            (directory / checker.EXE).write_bytes(b"program")
            (directory / "unins000.exe").write_bytes(b"uninstaller")
            entry = {"DisplayName": "Cyber Controller", "DisplayVersion": "2.1.0-beta.1",
                     "InstallLocation": str(directory), "Inno Setup: Icon Group": None}
        else:
            assert command[0] == str(directory / "unins000.exe")
            import shutil
            shutil.rmtree(directory)
            entry = None
        return {"command": command, "exit_code": 0, "ended_by_itself": True}

    class App:
        def stop(self):
            nonlocal running
            running = False

        def close(self):
            pass

        def poll(self):
            return None

    def start(*args, **kwargs):
        nonlocal running
        running = True
        assert kwargs["visible"] is False
        return App()

    monkeypatch.setattr(checker, "installed_entry", installed)
    monkeypatch.setattr(checker, "run_to_the_end", run)
    monkeypatch.setattr(checker, "_data_folder", lambda: (False, 0))
    monkeypatch.setattr(checker.smoke_web, "start", start)
    monkeypatch.setattr(checker.smoke_web, "wait_for_address", lambda *a: "http://stand-in")
    monkeypatch.setattr(checker.smoke_web, "smoke", lambda *a, **k: {
        "problems": [], "probes": {"/": 200}, "seconds_to_serve": 0.1})
    monkeypatch.setattr(checker.smoke_window, "smoke", lambda *a, **k: {
        "ok": True, "cannot_tell": None, "problems": [], "windows": ["main"]})
    monkeypatch.setattr(checker.check_built_resources, "check", lambda *a, **k: {
        "missing": [], "different": [], "absent_in_source": [], "unwanted": [],
        "files_checked": 1})

    report = checker.Check(setup, directory,
                           checker.installer_receipt.production_identity("2.1.0-beta.1"),
                           source=tmp_path, logs=logs, setup_sha256="stand-in digest").run()

    assert report["ok"] is True
    assert report["setup_sha256"] == "stand-in digest"
    assert [step["step"] for step in report["steps"]] == [
        "install", "every resource is in the installed folder", "the installed app serves",
        "the installed app opens its window", "install again over the first install",
        "nothing of the first install is left in _internal", "the app serves after the upgrade",
        "installer and uninstaller refuse while the app runs", "uninstall"]
    assert report["steps"][0]["entry"]["InstallLocation"] == str(directory)
    assert report["steps"][0]["command"][0] == str(setup)
    assert report["steps"][0]["exit_code"] == 0
    assert report["steps"][2]["probes"] == {"/": 200}
    assert report["steps"][3]["outcome"] == "passed"
    assert report["steps"][5]["entries_after"] < report["steps"][5]["entries_before"]
    assert report["steps"][7]["installer"]["exit_code"] == 1
    assert report["steps"][8]["exit_code"] == 0
    assert len(commands) == 5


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
    assert "C:/Programs/CyberController" in said


def test_nothing_is_tried_while_a_cyber_controller_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(checker.smoke_web, "app_is_running", lambda: True)

    assert checker.refusal(tmp_path / "absent", checker.APP_ID) == checker.smoke_web.RUNNING


def test_a_refused_check_installs_nothing_and_fails(tmp_path, monkeypatch, capsys):
    (tmp_path / "taken").mkdir()
    (tmp_path / "taken" / "a file").write_text("x", encoding="utf-8")
    monkeypatch.setattr(checker, "run_to_the_end",
                        lambda *a, **k: pytest.fail("something was run"))

    report = checker.Check(tmp_path / "setup.exe", tmp_path / "taken",
                           checker.installer_receipt.production_identity("2.1.0-beta.1"),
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
    assert "/NOCLOSEAPPLICATIONS" in command and "/NORESTARTAPPLICATIONS" in command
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
def test_a_successful_launcher_cannot_hide_a_stuck_child():
    first = ("import subprocess, sys; "
             "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], "
             "creationflags=subprocess.CREATE_NO_WINDOW)")

    ran = checker.run_to_the_end([sys.executable, "-c", first], 3, visible=False)

    assert ran["exit_code"] == 0 and not ran["ended_by_itself"]
    assert checker.setup_problems("installer", ran)


@windows_only
def test_a_command_that_does_not_end_is_stopped_and_said_to_have_been():
    ran = checker.run_to_the_end([sys.executable, "-c", "import time; time.sleep(60)"], 1.0,
                                 visible=False)

    assert ran["ended_by_itself"] is False and ran["exit_code"] == 1 and ran["seconds"] < 30
