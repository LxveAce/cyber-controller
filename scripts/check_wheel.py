#!/usr/bin/env python3
"""Build the wheel, check what it holds, install it and start it.

    python scripts/check_wheel.py

``pyproject.toml`` describes a package and its data files: the profiles, the templates, the
scripts of the pages. A wheel can be built without them, and the first to find out is whoever
installs it. This makes the wheel and tries it in six steps, each on what the one before made.

copy     The files git does not ignore are copied to a folder of their own, and the wheel is
         built from the copy. Nothing an earlier build left behind gets into the wheel, and
         nothing is left in the checkout.
build    ``python -m pip wheel <copy> --no-deps`` builds the wheel.
holds    Three looks into the wheel. ``verify_distribution_resources.py`` has a list of data
         files the app needs. Every file under ``src/`` of the copy has to be in the wheel byte
         for byte, but for what ``pyproject.toml`` leaves out on purpose. And every file the app
         looks up with ``resource_path`` has to be where an install puts it, which is what
         ``check_built_resources.py`` asks of a built folder.
install  The wheel is installed, with what it depends on, into a new virtual environment.
places   The installed app is asked where its package is and where it finds four of its data
         files. Every one has to be inside that environment.
start    ``smoke_web.py`` starts the installed app in browser mode with a home of its own, asks
         it for its pages and its version, and reads its log.

It needs git, and the network for what the wheel depends on. Exit 0 only when every step passed.
``--out`` writes the report as JSON. ``--work`` names a folder for the copy, the wheel and the
environment, and keeps it. Without it they are made in a temporary folder and removed.

On Windows the work folder has to be a shallow one. The build puts the wheel together about 135
characters below it, and a path of more than 259 characters cannot be made unless long paths
are switched on.
"""
from __future__ import annotations

import argparse
import contextlib
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_built_resources  # noqa: E402
import smoke_web  # noqa: E402
import verify_distribution_resources  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
#: What the installed app is asked to find: one file that is package data, and one from each
#: folder that is installed beside the package (``[tool.setuptools.data-files]``).
LOOKED_UP = (("src", "config", "profiles", "lxveos.json"), ("assets", "cc-logo.png"),
             ("docs", "HOWTO.md"), ("data", "recon", "device_catalog.json"))
#: Run by the environment's own Python with ``-I``: away from the source, blind to PYTHONPATH.
WHERE = """\
import json, sys
import src
from src.core.resources import resource_path
found = [str(resource_path(*parts)) for parts in json.loads(sys.argv[1])]
print(json.dumps({"package": src.__file__, "resources": found}))
"""
VERSION = re.compile(r"""^__version__\s*=\s*["']([^"']+)["']""", re.M)
#: Under ``src/``, what ``pyproject.toml`` leaves out of the wheel on purpose: the packs of
#: programs and their manifests. It says why beside ``[tool.setuptools.package-data]``.
LEFT_OUT = ("src/config/tools/*",)
#: Where a wheel keeps the files an install puts under ``share/cyber-controller``.
SHARE = ".data/data/share/cyber-controller/"
#: A wheel that lost a folder would fill the screen. So many lines are shown, and the rest counted.
SHOWN = 40
#: Named in the environment, these make Python import from somewhere else than where it is.
ELSEWHERE = ("PYTHONPATH", "PYTHONHOME")
NEEDS_GIT = ("The wheel is built from a copy of the files git does not ignore, so this check "
             "needs git and a checkout.")
#: The longest path Windows makes unless long paths are switched on, and how far below the work
#: folder the build puts the wheel together: ``source/build/bdist.win-amd64/wheel/<name>.data/
#: data/share/cyber-controller/`` and the longest data file's own path. Measured at 131.
WINDOWS_PATH = 259
BUILD_DEPTH = 135


class Failed(Exception):
    """A step did not pass. The message is what the report says."""


def _tail(text: str, lines: int = 30) -> str:
    return "\n".join(text.strip().splitlines()[-lines:])


def _run(run, what: str, command: list, cwd: Path, seconds: float) -> str:
    """Run *command* with nothing shown and return what it printed.

    Raises Failed, naming the step as *what*, when the command cannot be started, does not end
    within *seconds* or ends with an error.
    """
    try:
        done = run([str(part) for part in command], cwd=str(cwd), capture_output=True, text=True,
                   encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=seconds,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise Failed(f"{what} did not end within {seconds:g} seconds") from None
    except OSError as error:
        raise Failed(f"{what} could not be started: {error}") from None
    printed = (done.stdout or "") + (done.stderr or "")
    if done.returncode != 0:
        raise Failed(f"{what} ended with exit code {done.returncode}:\n{_tail(printed)}")
    return printed


@contextlib.contextmanager
def only_what_is_installed():
    """While this is open, nothing started from here is told to import from somewhere else.

    The installed app has to run from where it was installed. With PYTHONPATH naming a checkout
    it would run the checkout's modules, and the check would pass on a wheel that holds none.
    """
    kept = {name: os.environ.pop(name) for name in ELSEWHERE if name in os.environ}
    try:
        yield
    finally:
        os.environ.update(kept)


def copy_source(source: Path, to: Path, run=subprocess.run) -> int:
    """Copy the files of *source* that git does not ignore to *to*. Returns how many.

    Tracked files and new ones alike, as they are on disk. What git ignores stays behind,
    ``build/`` among it: a wheel takes whatever modules an earlier build left there.
    """
    try:
        listed = _run(run, "listing the files of the source with git",
                      ["git", "-C", source, "ls-files", "-z", "--cached", "--others",
                       "--exclude-standard"], source, 120)
    except Failed as failed:
        raise Failed(f"{failed}\n{NEEDS_GIT}") from None
    copied = 0
    for name in sorted(set(filter(None, listed.split("\0")))):
        file = source / name
        if file.is_file():  # not the folder of a submodule, and not a file deleted since
            target = to / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, target)
            copied += 1
    if not copied:
        raise Failed(f"git lists no file in {source}\n{NEEDS_GIT}")
    return copied


def source_version(source: Path) -> str:
    """The version ``src/version.py`` of *source* declares, which the started app must report."""
    try:
        found = VERSION.search((source / "src" / "version.py").read_text(encoding="utf-8"))
    except OSError as error:
        raise Failed(f"src/version.py of the source could not be read: {error}") from None
    if found is None:
        raise Failed("src/version.py of the source declares no __version__")
    return found.group(1)


def too_deep(work: Path) -> str:
    """What to say of a build that failed in *work*, when the length of its path can be why."""
    if sys.platform != "win32" or len(str(work)) + BUILD_DEPTH <= WINDOWS_PATH:
        return ""
    return (f"\nThe work folder's path is {len(str(work))} characters long. The build makes paths "
            f"about {BUILD_DEPTH} characters longer, and Windows makes none of more than "
            f"{WINDOWS_PATH} unless long paths are switched on. \"No such file or directory\" "
            "above is that. Name a shallower folder with --work, or none.")


def build_wheel(copy: Path, wheelhouse: Path, python: str, run=subprocess.run) -> Path:
    """Build the wheel of the source in *copy* into *wheelhouse*. Returns the one wheel made."""
    try:
        _run(run, "building the wheel",
             [python, "-m", "pip", "wheel", copy, "--no-deps", "--wheel-dir", wheelhouse,
              "--no-input", "--disable-pip-version-check"], copy.parent, 900)
    except Failed as failed:
        raise Failed(f"{failed}{too_deep(copy.parent)}") from None
    wheels = sorted(wheelhouse.glob("*.whl"))
    if len(wheels) != 1:
        raise Failed(f"the build made {len(wheels)} wheels, not one: "
                     f"{', '.join(wheel.name for wheel in wheels) or 'none'}")
    return wheels[0]


def left_out(name: str) -> bool:
    """True for a file under ``src/`` that the wheel is to be without."""
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in LEFT_OUT)


def lay_out(archive: zipfile.ZipFile, view: Path) -> None:
    """Write the files of the wheel to *view* under the names the app looks them up by.

    The package's own keep their names. The ones an install puts under ``share/cyber-controller``
    lose that prefix, because ``resource_path("assets", "cc-logo.png")`` is how the app asks.
    """
    for name in archive.namelist():
        if name.startswith("src/"):
            parts = name.split("/")
        elif SHARE in name:
            parts = name.split(SHARE, 1)[1].split("/")
        else:
            continue
        if not parts[-1]:
            continue
        if ".." in parts:
            raise Failed(f"the wheel holds a file that names a folder above it: {name}")
        target = view.joinpath(*parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(archive.read(name))


def check_holds(wheel: Path, copy: Path, view: Path) -> dict:
    """Raise Failed unless *wheel* holds what the app needs. Returns what was compared.

    Three looks. The list of ``verify_distribution_resources.py``. Every file under ``src/`` of
    *copy*, the source the wheel was built from, byte for byte, but for what is left out on
    purpose, which has to be absent. And every file the app looks up with ``resource_path``,
    for which the wheel is laid out in *view* the way an install lays it out.
    """
    wrong = verify_distribution_resources.missing_resources(wheel)
    ours = {path.relative_to(copy).as_posix(): path
            for path in sorted((copy / "src").rglob("*")) if path.is_file()}
    with zipfile.ZipFile(wheel) as archive:
        held = {name for name in archive.namelist() if not name.endswith("/")}
        for name, path in ours.items():
            if left_out(name):
                if name in held:
                    wrong.append(f"{name} is in the wheel, and pyproject.toml leaves it out on "
                                 "purpose")
            elif name not in held:
                wrong.append(f"{name} is in the source and not in the wheel: no line of "
                             "[tool.setuptools.package-data] in pyproject.toml takes it")
            elif archive.read(name) != path.read_bytes():
                wrong.append(f"{name} in the wheel is not the file of the source")
        wrong += [f"{name} is in the wheel and not in the source"
                  for name in sorted(held) if name.startswith("src/") and name not in ours]
        lay_out(archive, view)
    looked = check_built_resources.check(copy, view)
    for item in looked["missing"]:
        if not item["file"].startswith("src/"):  # the files under src/ were judged above
            wrong.append(f"{item['file']} is looked up by the app ({', '.join(item['asked_at'])}) "
                         "and is not in the wheel: [tool.setuptools.data-files] in "
                         "pyproject.toml does not take it")
    wrong += [f"{item['file']} in the wheel is not the file of the source"
              for item in looked["different"] if not item["file"].startswith("src/")]
    wrong += [f"the resource_path call at {where} cannot be read from the source"
              for where in looked["unreadable_calls"]]
    if wrong:
        more = [f"and {len(wrong) - SHOWN} more"] if len(wrong) > SHOWN else []
        raise Failed("the wheel does not hold what the app needs:\n"
                     + "\n".join(wrong[:SHOWN] + more))
    return {"members": len(held), "source_files": len(ours),
            "left_out": sorted(name for name in ours if left_out(name)),
            "looked_up": looked["files_checked"],
            "not_in_source": [item["resource"] for item in looked["absent_in_source"]]}


def env_program(env: Path, name: str) -> Path:
    """Where the virtual environment *env* keeps the program *name* on this system."""
    return env / "Scripts" / f"{name}.exe" if sys.platform == "win32" else env / "bin" / name


def install(wheel: Path, env: Path, python: str, run=subprocess.run) -> None:
    """Make the virtual environment *env* and install *wheel* into it with what it depends on."""
    _run(run, "making the virtual environment", [python, "-m", "venv", env], env.parent, 600)
    own = env_program(env, "python")
    _run(run, "installing the wheel",
         [own, "-m", "pip", "install", wheel, "--no-input", "--disable-pip-version-check"],
         env.parent, 1800)
    _run(run, "checking what was installed (pip check)", [own, "-m", "pip", "check"],
         env.parent, 300)


def installed_places(env: Path, run=subprocess.run) -> dict:
    """Where the app installed in *env* finds its package and the files of ``LOOKED_UP``.

    Raises Failed when the package or one of the files is not inside *env*, or is not there.
    """
    printed = _run(run, "asking the installed app where its files are",
                   [env_program(env, "python"), "-I", "-c", WHERE, json.dumps(LOOKED_UP)], env, 300)
    try:
        places = json.loads(printed.strip().splitlines()[-1])
        package = Path(places["package"])
        resources = [Path(place) for place in places["resources"]]
        if len(resources) != len(LOOKED_UP):
            raise ValueError("not one place for each file asked for")
    except (ValueError, KeyError, IndexError, TypeError):
        raise Failed("the installed app did not say where its files are:\n"
                     + _tail(printed)) from None
    inside = env.resolve()
    wrong = []
    if inside not in package.resolve().parents:
        wrong.append(f"the package was imported from {package}, which is not in the environment")
    for parts, found in zip(LOOKED_UP, resources):
        name = "/".join(parts)
        if not found.is_file():
            wrong.append(f"{name} is looked for at {found}, and is not there")
        elif inside not in found.resolve().parents:
            wrong.append(f"{name} was found at {found}, which is not in the environment")
    if wrong:
        raise Failed("\n".join(wrong))
    return {"package": str(package), "resources": [str(found) for found in resources]}


def start(env: Path, version: str, wait: float, *, visible: bool = False,
          smoke=smoke_web.smoke) -> dict:
    """Start the app installed in *env* and ask it for its pages. Returns the smoke's report."""
    program = env_program(env, "cyber-controller")
    if not program.is_file():
        raise Failed(f"the install made no {program.name}, which [project.scripts] names")
    served = smoke([str(program)], version, wait=wait, visible=visible)
    if not served.get("ok"):
        raise Failed("the installed app did not pass:\n"
                     + "\n".join(served.get("problems") or ["the smoke gave no reason"]))
    return served


def check(source: Path, work: Path, *, python: str = sys.executable, wait: float = 90.0,
          visible: bool = False, run=subprocess.run, smoke=smoke_web.smoke) -> dict:
    """Run the six steps on *source*, in the empty folder *work*, and return the report.

    ``report["ok"]`` is the verdict. A step that fails ends the run: ``report["failed_step"]``
    names it and ``report["problems"]`` says why. ``report["steps"]`` holds the ones that passed.
    """
    report: dict = {"source": str(source), "ok": False, "steps": [], "problems": []}
    done = report["steps"]
    copy, wheelhouse, env = work / "source", work / "wheelhouse", work / "env"
    # work / "view" is the wheel laid out as an install lays it out, for the third look of "holds".
    step = "copy"
    try:
        with only_what_is_installed():
            files = copy_source(source, copy, run)
            version = source_version(copy)
            done.append({"step": "copy", "files": files, "version": version})
            step = "build"
            wheel = build_wheel(copy, wheelhouse, python, run)
            done.append({"step": "build", "wheel": wheel.name, "bytes": wheel.stat().st_size})
            step = "holds"
            done.append({"step": "holds", **check_holds(wheel, copy, work / "view")})
            step = "install"
            install(wheel, env, python, run)
            done.append({"step": "install", "environment": str(env)})
            step = "places"
            done.append({"step": "places", **installed_places(env, run)})
            step = "start"
            served = start(env, version, wait, visible=visible, smoke=smoke)
            done.append({"step": "start", "address": served.get("address"),
                         "seconds_to_serve": served.get("seconds_to_serve"),
                         "probes": served.get("probes"), "screen": served.get("screen")})
    except Failed as failed:
        report["failed_step"] = step
        report["problems"].append(str(failed))
    report["ok"] = not report["problems"]
    return report


def _said(step: dict) -> str:
    """One step of the report as a line for a person."""
    facts = {"copy": lambda: f"{step['files']:,} files, version {step['version']}",
             "build": lambda: f"{step['wheel']}, {step['bytes']:,} bytes",
             "holds": lambda: f"{step['members']:,} files in the wheel. Of the source's "
                              f"{step['source_files']:,} under src/ all are in it byte for byte "
                              f"but {len(step['left_out'])} left out on purpose, and the "
                              f"{step['looked_up']:,} files the app looks up are in place",
             "install": lambda: "with what it depends on, and pip check is content",
             "places": lambda: f"the package and {len(step['resources'])} data files, "
                               "all in the environment",
             "start": lambda: f"served at {step['address']} "
                              f"after {step['seconds_to_serve']} seconds"}
    return f"  ok  {step['step']:<8} {facts[step['step']]()}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--source", default=str(ROOT),
                        help="the checkout to build the wheel of (default: this one)")
    parser.add_argument("--work", help="a new or empty folder, outside the source, for the copy, "
                        "the wheel and the environment. It is kept. On Windows, a shallow one")
    parser.add_argument("--wait", type=float, default=90.0,
                        help="seconds to wait for the app to name its address (default 90)")
    parser.add_argument("--visible-desktop", action="store_true",
                        help="Windows: start the app on the ordinary desktop")
    parser.add_argument("--out", help="write the report here as JSON")
    args = parser.parse_args(argv)
    source = Path(args.source).resolve()
    asked = {"wait": args.wait, "visible": args.visible_desktop}
    if args.work:
        work = Path(args.work).resolve()
        if work == source or source in work.parents:
            print(f"wheel FAILED: the work folder {work} is inside the source")
            return 1
        if work.exists() and (not work.is_dir() or any(work.iterdir())):
            print(f"wheel FAILED: the work folder {work} is not an empty folder")
            return 1
        work.mkdir(parents=True, exist_ok=True)
        report = check(source, work, **asked)
    else:
        with tempfile.TemporaryDirectory(prefix="cc-wheel-", ignore_cleanup_errors=True) as temp:
            report = check(source, Path(temp).resolve(), **asked)
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    for step in report["steps"]:
        print(_said(step))
        for resource in step.get("not_in_source", []):
            print(f"      note: the app looks up {resource}, which this source does not have, so "
                  "it is not in the wheel")
    for problem in report["problems"]:
        print(f"WHEEL FAIL ({report['failed_step']}): " + problem.replace("\n", "\n    "))
    print("wheel OK: built, installed and started" if report["ok"] else "wheel FAILED")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
