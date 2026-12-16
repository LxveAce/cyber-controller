#!/usr/bin/env python3
"""Install a built Windows installer, start what it installed, upgrade it and uninstall it.

    python scripts/check_installer.py installer/Output/<setup>.exe --expect-version 2.1.0-beta.1
        --dir <an empty or absent folder> [--source .] [--app-id "{GUID}"] [--with-shortcuts]

In order, and each step is in the report:

1. A silent install for the current user into ``--dir``. The app, its ``_internal`` folder and
   the uninstaller are there, with every optional part: the radio libraries and the tool packs.
   The entry in Installed apps carries the expected version.
2. With ``--source``: every resource the app looks up is in the installed folder.
3. The installed app is started where nothing shows and asked for its pages
   (``smoke_web.py``), then started as a person starts it, to see its window open
   (``smoke_window.py``).
4. A file is planted in ``_internal`` and the installer is run again over the install. The planted
   file is gone, and the app still serves.
5. While the installed app runs, the installer and the uninstaller both refuse and change nothing.
6. A silent uninstall. The folder and the entry are gone and the user's data folder is as it was.

It refuses to start when ``--dir`` holds anything, when the app with that id is already installed
on this computer, or when a Cyber Controller is running: it would replace it and then remove it.
So run it against the real installer only on a machine with no Cyber Controller you care about,
such as a release runner. Anywhere else, build an installer with an identity of its own
(``installer/README.md``). The build receipt must match the setup executable.

Unless --visible-desktop is set, installer, uninstaller and app run on a desktop of their own. If a step
fails after the install, the uninstall is still attempted. Exit 0 only when every step passed.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_installer  # noqa: E402
import check_built_resources  # noqa: E402
import installer_receipt  # noqa: E402
import smoke_web  # noqa: E402
import smoke_window  # noqa: E402

APP_ID = installer_receipt.APP_ID
EXE = "CyberController.exe"
UNINSTALL_KEYS = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
PLANTED = ("left_by_an_older_version.py", "old_package/old_module.pyd")
SETUP_SECONDS = 180
REFUSAL_SECONDS = 60
START_SECONDS = 60


def progress(stage: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} Starting {stage}", flush=True)


def installed_entry(app_id: str) -> dict | None:
    """What Installed apps holds for *app_id*: for this user first, then for all users."""
    import winreg
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, rf"{UNINSTALL_KEYS}\{app_id}_is1") as key:
                entry = {}
                for name in ("DisplayName", "DisplayVersion", "InstallLocation",
                             "UninstallString", "Inno Setup: Icon Group"):
                    try:
                        entry[name] = winreg.QueryValueEx(key, name)[0]
                    except OSError:
                        entry[name] = None
                return entry
        except OSError:
            continue
    return None


def refusal(directory: Path, app_id: str) -> str | None:
    """Why the check must not start, or None when it may."""
    if directory.exists() and (not directory.is_dir() or any(directory.iterdir())):
        return (f"{directory} is not an empty folder. The check installs into a folder of its "
                "own and removes it again.")
    entry = installed_entry(app_id)
    if entry is not None:
        return (f"{entry.get('DisplayName') or 'This app'} is already installed on this computer "
                f"({entry.get('InstallLocation')}). The check would replace it and then remove "
                "it. Build an installer with an identity of its own.")
    if app_id != APP_ID:
        production = installed_entry(APP_ID)
        if production and production.get("InstallLocation"):
            if Path(production["InstallLocation"]).resolve() == directory.resolve():
                return "the check folder is the installed Cyber Controller's folder"
    if smoke_web.app_is_running():
        return smoke_web.RUNNING
    return None


def setup_command(setup: Path, directory: Path, log: Path, shortcuts: bool) -> list[str]:
    """A silent install for the current user that asks nothing and shows nothing."""
    # Never let Restart Manager close or relaunch another process during the check.
    command = [str(setup), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER",
               "/NOCLOSEAPPLICATIONS", "/NORESTARTAPPLICATIONS",
               f"/DIR={directory}", f"/LOG={log}"]
    return command if shortcuts else [*command, "/NOICONS"]


def uninstall_command(directory: Path, log: Path) -> list[str]:
    return [str(directory / "unins000.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
            f"/LOG={log}"]


def run_to_the_end(command: list[str], seconds: float, visible: bool) -> dict:
    """Run *command* off screen until it and everything it started has ended."""
    started = time.monotonic()
    process = smoke_web.start(command, dict(os.environ), str(Path(command[0]).parent),
                              visible=visible)
    try:
        code = process.wait_all(seconds)
        ended = code is not None
        if not ended:
            code = process.stop()
    finally:
        process.close()
    return {"command": command, "exit_code": code, "ended_by_itself": ended,
            "seconds": round(time.monotonic() - started, 1)}


def setup_problems(program: str, ran: dict) -> list[str]:
    # A launcher may have returned zero before we had to stop its child.
    if not ran["ended_by_itself"]:
        return [f"the {program} timed out after {SETUP_SECONDS} seconds"]
    if ran["exit_code"] != 0:
        return [f"the {program} ended with exit code {ran['exit_code']}"]
    return []


def _shortcut_folder(entry: dict | None) -> Path | None:
    group = (entry or {}).get("Inno Setup: Icon Group")
    if not group or not os.environ.get("APPDATA"):
        return None
    return Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / group


def _data_folder() -> tuple[bool, int]:
    """Whether the user's own data folder exists and how many things are in it. Nothing is read."""
    folder = Path.home() / ".cyber-controller"
    return folder.is_dir(), (sum(1 for _ in folder.iterdir()) if folder.is_dir() else 0)


class Check:
    def __init__(self, setup: Path, directory: Path, identity: installer_receipt.Identity, *,
                 source: Path | None = None, shortcuts: bool = False, visible: bool = False,
                 logs: Path | None = None, setup_sha256: str | None = None) -> None:
        self.setup, self.directory, self.identity = setup, directory, identity
        self.source, self.shortcuts, self.visible = source, shortcuts, visible
        self.logs = logs or Path(tempfile.mkdtemp(prefix="cc-installer-check-"))
        self.report: dict = {"setup": str(setup), "setup_sha256": setup_sha256,
                             "dir": str(directory), "app_id": identity.app_id,
                             "app_name": identity.app_name, "dir_name": identity.dir_name,
                             "expect_version": identity.version, "logs": str(self.logs),
                             "steps": [], "ok": False}

    def step(self, name: str, problems: list[str], *, outcome: str | None = None, **detail) -> bool:
        outcome = outcome or ("failed" if problems else "passed")
        passed = outcome == "passed"
        self.report["steps"].append({"step": name, "ok": passed, "outcome": outcome,
                                     "problems": problems, **detail})
        print(({"passed": "ok    ", "failed": "FAIL  ",
                "inconclusive": "?     "}[outcome]) + name)
        for problem in problems:
            print("        " + problem)
        return passed

    def _files_in_place(self) -> list[str]:
        problems = [f"{name} is not in {self.directory}"
                    for name in (EXE, "_internal", "unins000.exe")
                    if not (self.directory / name).exists()]
        problems.extend(f"silent install missing _internal/{name}"
                        for name in (*build_installer.missing_radio_files(self.directory),
                                     *build_installer.tool_packs(self.directory)[1]))
        return problems

    def install(self, name: str) -> bool:
        progress(name)
        log = self.logs / (name.replace(" ", "-") + ".log")
        ran = run_to_the_end(setup_command(self.setup, self.directory, log, self.shortcuts),
                             SETUP_SECONDS, self.visible)
        problems = setup_problems("installer", ran)
        problems += self._files_in_place()
        entry = installed_entry(self.identity.app_id)
        if entry is None:
            problems.append("there is no entry in Installed apps")
        else:
            if entry["DisplayVersion"] != self.identity.version:
                problems.append(f"Installed apps says version {entry['DisplayVersion']!r}, "
                                f"not {self.identity.version!r}")
            where = Path(entry["InstallLocation"] or ".").resolve()
            if where != self.directory.resolve():
                problems.append(f"Installed apps says it is in {where}")
            folder = _shortcut_folder(entry)
            has = bool(folder and folder.is_dir() and any(folder.glob("*.lnk")))
            if has != self.shortcuts:
                problems.append("the Start-menu shortcuts are missing" if self.shortcuts else
                                f"shortcuts were made in {folder} although none were asked for")
        return self.step(name, problems, **ran, entry=entry)

    def resources(self) -> bool:
        progress("installed resource check")
        assert self.source is not None
        found = check_built_resources.check(self.source, self.directory, strict=True,
                                            system="windows")
        problems = ([f"{item['file']} is missing" for item in found["missing"]]
                    + [f"{item['file']} is not the source's file" for item in found["different"]]
                    + [f"{item['resource']} is not in the source tree"
                       for item in found["absent_in_source"]]
                    + [f"{item['file']} is for {item['made_for']}" for item in found["unwanted"]])
        return self.step("every resource is in the installed folder", problems,
                         files_checked=found["files_checked"])

    def serves(self, name: str) -> bool:
        progress(name)
        found = smoke_web.smoke([str(self.directory / EXE)], self.identity.version,
                                wait=START_SECONDS, visible=self.visible)
        return self.step(name, found["problems"], probes=found["probes"],
                         seconds_to_serve=found.get("seconds_to_serve"))

    def opens_its_window(self) -> bool:
        progress("installed window check")
        found = smoke_window.smoke([str(self.directory / EXE)], wait=START_SECONDS,
                                   visible=self.visible)
        outcome = ("inconclusive" if found["cannot_tell"] else
                   "passed" if found["ok"] and not found["problems"] else "failed")
        return self.step("the installed app opens its window", found["problems"],
                         outcome=outcome, cannot_tell=found["cannot_tell"],
                         windows=found["windows"], seconds=found.get("seconds"))

    def upgrade(self) -> bool:
        progress("upgrade preparation")
        inner = self.directory / "_internal"
        for name in PLANTED:
            (inner / name).parent.mkdir(parents=True, exist_ok=True)
            (inner / name).write_text("left behind", encoding="utf-8")
        before = sum(1 for _ in inner.rglob("*"))
        if not self.install("install again over the first install"):
            return False
        progress("upgrade cleanup check")
        left = [name for name in PLANTED if (inner / name).exists()]
        left += [name for name in ("old_package",) if (inner / name).exists()]
        return self.step("nothing of the first install is left in _internal",
                         [f"_internal/{name} survived the upgrade" for name in left],
                         entries_before=before, entries_after=sum(1 for _ in inner.rglob("*")))

    def refuses_while_running(self) -> bool:
        progress("app for refusal checks")
        problems: list[str] = []
        detail: dict = {}
        with tempfile.TemporaryDirectory(prefix="cc-running-", ignore_cleanup_errors=True) as home:
            log = Path(home) / "app.log"
            app = smoke_web.start(
                [str(self.directory / EXE), "--ui", "web", "--no-browser", "--port", "0",
                 "--log-file", str(log)],
                dict(smoke_web.own_home(home), CC_WEB_USER="check", CC_WEB_PASS="check-only"),
                home, visible=self.visible)
            try:
                if smoke_web.wait_for_address(log, app, START_SECONDS) is None:
                    problems.append("the installed app did not start, so nothing was tried")
                else:
                    exe = self.directory / EXE
                    stamp = exe.stat().st_mtime_ns
                    refused = self.logs / "refused-install.log"
                    kept = self.logs / "refused-uninstall.log"
                    for name, command in (
                            ("installer", setup_command(self.setup, self.directory, refused,
                                                        self.shortcuts)),
                            ("uninstaller", uninstall_command(self.directory, kept))):
                        progress(f"{name} refusal check")
                        ran = run_to_the_end(command, REFUSAL_SECONDS, self.visible)
                        detail[name] = ran
                        if not ran["ended_by_itself"]:
                            problems.append(f"the {name} timed out after {REFUSAL_SECONDS} seconds")
                        elif ran["exit_code"] == 0:
                            problems.append(f"the {name} did not refuse while the app was running "
                                            f"(exit code {ran['exit_code']})")
                    problems += self._files_in_place()
                    if exe.exists() and exe.stat().st_mtime_ns != stamp:
                        problems.append("the app's program was replaced while it was running")
                    if app.poll() is not None:
                        problems.append("the running app was ended")
            finally:
                app.stop()
                app.close()
        return self.step("installer and uninstaller refuse while the app runs", problems, **detail)

    def uninstall(self, data_before: tuple[bool, int]) -> bool:
        progress("uninstall")
        folder = _shortcut_folder(installed_entry(self.identity.app_id))
        ran = run_to_the_end(uninstall_command(self.directory, self.logs / "uninstall.log"),
                             SETUP_SECONDS, self.visible)
        problems = setup_problems("uninstaller", ran)
        if self.directory.exists():
            left = sorted(path.relative_to(self.directory).as_posix()
                          for path in self.directory.rglob("*"))[:10]
            problems.append(f"{self.directory} is still there, holding {left}")
        if installed_entry(self.identity.app_id) is not None:
            problems.append("the entry in Installed apps is still there")
        if folder is not None and folder.exists():
            problems.append(f"the Start-menu folder {folder} is still there")
        if _data_folder() != data_before:
            problems.append("the user's data folder changed: it was "
                            f"{data_before}, and is {_data_folder()} (exists, entries)")
        return self.step("uninstall", problems, **ran, data_folder_exists=data_before[0])

    def run(self) -> dict:
        progress("installation safety checks")
        why = refusal(self.directory, self.identity.app_id)
        if why:
            self.step("this computer is free for the check", [why])
            return self.report
        data_before = _data_folder()
        installed = passed = False
        try:
            installed = self.install("install")
            passed = (installed
                      and (self.source is None or self.resources())
                      and self.serves("the installed app serves")
                      and self.opens_its_window()
                      and self.upgrade()
                      and self.serves("the app serves after the upgrade")
                      and self.refuses_while_running())
        finally:
            if installed or (self.directory / "unins000.exe").is_file():
                removed = self.uninstall(data_before)
            else:
                progress("partial install cleanup")
                removed = True
                shutil.rmtree(self.directory, ignore_errors=True)
        self.report["ok"] = bool(passed and removed)
        return self.report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("setup", type=Path, help="the installer")
    parser.add_argument("--expect-version", required=True)
    parser.add_argument("--dir", type=Path, required=True,
                        help="where to install: a folder that is absent or empty")
    parser.add_argument("--app-id", help="assert the AppId recorded by the installer build")
    parser.add_argument("--source", type=Path,
                        help="the repository the installer was built from: also check that "
                             "every resource is in the installed folder")
    parser.add_argument("--with-shortcuts", action="store_true",
                        help="let the installer make its Start-menu shortcuts and check them")
    parser.add_argument("--visible-desktop", action="store_true",
                        help="run everything on the ordinary desktop")
    parser.add_argument("--logs", type=Path, help="where the installer's own logs go")
    parser.add_argument("--out", type=Path, help="write the report here as JSON")
    args = parser.parse_args(argv)
    progress("installer receipt check")
    if sys.platform != "win32":
        print("INSTALLER CHECK FAIL: a Windows installer can only be checked on Windows")
        return 1
    if not args.setup.is_file():
        print(f"INSTALLER CHECK FAIL: {args.setup} is not a file")
        return 1
    try:
        identity, digest = installer_receipt.read_receipt(args.setup)
        if args.app_id is not None and args.app_id != identity.app_id:
            raise ValueError("--app-id does not match the installer receipt")
        if args.expect_version != identity.version:
            raise ValueError("--expect-version does not match the installer receipt")
    except ValueError as exc:
        print(f"INSTALLER CHECK FAIL: {exc}")
        return 1
    if args.logs:
        args.logs.mkdir(parents=True, exist_ok=True)
    report = Check(args.setup.resolve(), args.dir.resolve(), identity,
                   source=args.source.resolve() if args.source else None,
                   shortcuts=args.with_shortcuts, visible=args.visible_desktop,
                   logs=args.logs.resolve() if args.logs else None, setup_sha256=digest).run()
    if args.out:
        args.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("installer check OK" if report["ok"] else "installer check FAILED")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
