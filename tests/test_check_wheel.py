"""scripts/check_wheel.py: the wheel is built from a clean copy of the checkout, looked into,
installed and started, and each thing that can be wrong with it stops the check at its step.

git is real here, on a checkout made for the test. pip, the virtual environment and the started
app are stand-ins: nothing is downloaded, built or started. The stand-in for the build makes the
wheel setuptools would make of the copy it is given, so the looks into the wheel are real. The
run on a real wheel is the ``wheel`` job of the Tests workflow.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

from scripts import check_wheel
from scripts import verify_distribution_resources as verify

ROOT = Path(__file__).resolve().parent.parent
VERSION = "9.8.7-beta.6"
WHEEL = "cyber_controller-9.8.7b6-py3-none-any.whl"
DATA = "cyber_controller-9.8.7b6.data/data/share/cyber-controller/"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
PACKS = ["src/config/tools/some.manifest.json", "src/config/tools/some.pack"]
APP = '''from src.core.resources import resource_path

LOGO = resource_path("assets", "cc-logo.png")
HELP = resource_path("docs", "HOWTO.md")
GATE = resource_path("deadmans-switch")
'''
#: What the wheel checker's own list asks for, by the names the files have in a checkout.
LISTED = [name.removeprefix("share/cyber-controller/") for name in verify.REQUIRED_SUFFIXES] + [
    f"{prefix}filler{number}.x" for prefix, count in verify.MINIMUM_PREFIX_COUNTS.items()
    for number in range(count)]
COPIED = {".gitignore", "pyproject.toml", "src/__init__.py", "src/version.py", "src/app.py",
          "src/new_module.py", *PACKS, *LISTED}
pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="the check needs git")


def _git(folder: Path, *words: str) -> None:
    subprocess.run(["git", "-C", str(folder), *words], check=True, capture_output=True,
                   stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)


def _write(folder: Path, name: str, text: str = "x\n") -> Path:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _files(folder: Path) -> set[str]:
    return {path.relative_to(folder).as_posix() for path in folder.rglob("*")
            if path.is_file() and ".git" not in path.relative_to(folder).parts}


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """A checkout with what a real one has: the files the app needs, an app that looks three of
    them up, packs that stay out of a wheel, a new file, what an earlier build left in folders
    git ignores, a file deleted since, and a submodule."""
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    source = tmp_path / "checkout"
    source.mkdir()
    _git(source, "init", "-q")
    _write(source, ".gitignore", "build/\n*.egg-info/\n")
    _write(source, "pyproject.toml")
    _write(source, "src/__init__.py")
    _write(source, "src/version.py", f'"""The version."""\n__version__ = "{VERSION}"\n')
    _write(source, "src/app.py", APP)
    _write(source, "src/deleted.py")
    for name in [*LISTED, *PACKS]:
        _write(source, name, f"the file {name}\n")
    _git(source, "add", ".")
    (source / "src" / "deleted.py").unlink()
    _write(source, "src/new_module.py")
    _write(source, "build/lib/src/gone.py")
    _write(source, "old.egg-info/PKG-INFO")
    _write(source, "deadmans-switch/host/provision.py")
    _git(source, "update-index", "--add", "--cacheinfo", "160000," + "ab" * 20 + ",deadmans-switch")
    return source


def _build(copy: Path, wheel: Path, wrong: str) -> None:
    """The wheel setuptools makes of *copy*, near enough: everything under ``src/`` but the
    packs, and the files an install puts beside the package. *wrong* names what is off."""
    without = {"no template": "src/ui/web/templates/reform.html",
               "a module is not in the wheel": "src/new_module.py",
               "the logo is not in the wheel": "assets/cc-logo.png"}.get(wrong)
    changed = {"a module is another one": "src/app.py",
               "the logo is another one": "assets/cc-logo.png"}.get(wrong)
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("src/", "")
        for file in sorted(path for path in copy.rglob("*") if path.is_file()):
            name = file.relative_to(copy).as_posix()
            if name.startswith("src/"):
                member = name
                if name in PACKS and wrong != "the packs got in":
                    continue
            elif name.split("/")[0] in ("assets", "data") or name == "docs/HOWTO.md":
                member = DATA + name
            else:
                continue
            if name == without or (wrong == "the package is not in the wheel"
                                   and name.startswith("src/")):
                continue
            archive.writestr(member, b"other bytes" if name == changed else file.read_bytes())
        if wrong == "a file nobody has":
            archive.writestr("src/gone.py", "left by an earlier build\n")
        if wrong == "a file that climbs out":
            archive.writestr("src/../../climbed.py", "x\n")
        archive.writestr("cyber_controller-9.8.7b6.dist-info/METADATA", "Name: cyber-controller\n")


class Stage:
    """pip, venv and the environment's Python, stood in for. git is passed on to the real one.

    *wrong* names the one thing that goes wrong. Every command is kept with its options, and
    with what the environment said of ``check_wheel.ELSEWHERE`` when it ran. Nothing is written
    outside *work*: a check that names another folder is a failed test, not a file somewhere.
    """

    def __init__(self, source: Path, work: Path, wrong: str = "") -> None:
        self.source = source
        self.work = work
        self.wrong = wrong
        self.ran: list[tuple[str, list[str], dict]] = []
        self.elsewhere: list[dict] = []

    @staticmethod
    def kind(command: list[str]) -> str:
        if command[0] == "git":
            return "git"
        known = {"venv": ["-m", "venv"], "wheel": ["-m", "pip", "wheel"],
                 "install": ["-m", "pip", "install"], "check": ["-m", "pip", "check"],
                 "places": ["-I", "-c"]}
        for kind, words in known.items():
            if command[1:1 + len(words)] == words:
                return kind
        raise AssertionError(f"a command nobody expected: {command}")

    def kinds(self) -> list[str]:
        return [kind for kind, _, _ in self.ran]

    def command(self, kind: str) -> tuple[list[str], dict]:
        (found,) = [(command, options) for ran, command, options in self.ran if ran == kind]
        return found

    def __call__(self, command, **options):
        kind = self.kind(command)
        self.ran.append((kind, command, options))
        self.elsewhere.append({name: os.environ.get(name) for name in check_wheel.ELSEWHERE})
        if self.wrong == f"{kind} hangs":
            raise subprocess.TimeoutExpired(command, options["timeout"])
        if kind == "git":
            if self.wrong == "no git":
                raise FileNotFoundError(2, "The system cannot find the file specified")
            return subprocess.run(command, **options)
        code, printed = getattr(self, kind)(command)
        return subprocess.CompletedProcess(command, code, printed, "")

    def wheel(self, command):
        if self.wrong == "the build fails":
            return 1, "\n".join(f"line {number}" for number in range(100)) + "\nerror: no src\n"
        house = self._inside(Path(command[command.index("--wheel-dir") + 1]))
        house.mkdir(parents=True, exist_ok=True)
        names = [] if self.wrong == "no wheel" else [WHEEL]
        if self.wrong == "two wheels":
            names.append("another-1.0-py3-none-any.whl")
        for name in names:
            _build(Path(command[4]), house / name, self.wrong)
        return 0, "Successfully built cyber-controller\n"

    def venv(self, command):
        if self.wrong == "no environment":
            return 1, "Error: the environment could not be made\n"
        _write(self._inside(Path(command[3])),
               check_wheel.env_program(Path("."), "python").as_posix(), "")
        return 0, ""

    def _inside(self, folder: Path) -> Path:
        assert self.work in folder.resolve().parents, (
            f"the check named {folder}, which is not in the folder it was given to work in")
        return folder

    def _env(self, command) -> Path:
        """The environment whose Python runs *command*."""
        return self._inside(Path(command[0]).parent.parent)

    def _place(self, env: Path, parts: list[str]) -> Path:
        """Where the stand-in install puts a file: the package's own under ``site``, the rest
        under ``share``, as pip does."""
        if parts[0] == "src":
            return env.joinpath("site", *parts)
        return env.joinpath("share", "cyber-controller", *parts)

    def install(self, command):
        if self.wrong == "the install fails":
            return 1, "ERROR: No matching distribution found for flask>=3.0\n"
        env = self._env(command)
        if self.wrong != "no program":
            _write(env, check_wheel.env_program(Path("."), "cyber-controller").as_posix(), "")
        _write(env, "site/src/__init__.py")
        for parts in check_wheel.LOOKED_UP:
            if not (self.wrong == "a file is not there" and parts[0] == "assets"):
                self._place(env, list(parts)).parent.mkdir(parents=True, exist_ok=True)
                self._place(env, list(parts)).write_text("x", encoding="utf-8")
        return 0, "Successfully installed cyber-controller\n"

    def check(self, command):
        if self.wrong == "pip check complains":
            return 1, "cyber-controller 9.8.7b6 requires flask, which is not installed.\n"
        return 0, "No broken requirements found.\n"

    def places(self, command):
        if self.wrong == "the probe fails":
            return 1, "Traceback (most recent call last):\nModuleNotFoundError: No module 'src'\n"
        if self.wrong == "no answer":
            return 0, "nothing that can be read\n"
        env = self._env(command)
        found = [self._place(env, parts) for parts in json.loads(command[4])]
        package = env / "site" / "src" / "__init__.py"
        if self.wrong == "the package is the checkout's":
            package = self.source / "src" / "__init__.py"
        if self.wrong == "a file is elsewhere":
            found[2] = self.source / "docs" / "HOWTO.md"
        if self.wrong == "a short answer":
            found = found[:-1]
        answer = {"package": str(package), "resources": [str(place) for place in found]}
        if self.wrong == "an answer without the package":
            del answer["package"]
        return 0, "a warning nobody asked for\n" + json.dumps(answer) + "\n"


class Smoke:
    """``smoke_web.smoke``, stood in for. *problems* is what it finds wrong with the app."""

    def __init__(self, problems=(), ok=None) -> None:
        self.problems = list(problems)
        self.ok = not self.problems if ok is None else ok
        self.calls: list[tuple] = []
        self.elsewhere: list[dict] = []

    def __call__(self, command, version, **options):
        self.calls.append((command, version, options))
        self.elsewhere.append({name: os.environ.get(name) for name in check_wheel.ELSEWHERE})
        return {"ok": self.ok, "problems": self.problems, "address": "http://127.0.0.1:50123",
                "seconds_to_serve": 2.5, "screen": "a desktop of its own",
                "probes": [{"path": "/reform", "status": 200}]}


def run_check(checkout, tmp_path, wrong="", smoke=None, **options):
    work = tmp_path / "work"
    work.mkdir()
    stage, smoke = Stage(checkout, work.resolve(), wrong), smoke or Smoke()
    report = check_wheel.check(checkout, work, python="the-python", run=stage, smoke=smoke,
                               **options)
    return report, stage, smoke, work


def _program(work: Path, name: str) -> str:
    return str(check_wheel.env_program(work / "env", name))


# -- a wheel that is right ------------------------------------------------------------------

def test_a_good_wheel_passes_all_six_steps(checkout, tmp_path):
    report, stage, smoke, work = run_check(checkout, tmp_path)

    assert report["problems"] == [] and report["ok"] is True and "failed_step" not in report
    assert report["source"] == str(checkout)
    assert [step["step"] for step in report["steps"]] == [
        "copy", "build", "holds", "install", "places", "start"]
    copy, build, holds, install, places, start = report["steps"]
    assert copy == {"step": "copy", "files": len(COPIED), "version": VERSION}
    assert build == {"step": "build", "wheel": WHEEL,
                     "bytes": (work / "wheelhouse" / WHEEL).stat().st_size}
    under_src = sorted(name for name in COPIED if name.startswith("src/"))
    beside = [name for name in LISTED if not name.startswith("src/")]
    assert holds == {
        "step": "holds", "members": len(under_src) - len(PACKS) + len(beside) + 1,
        "source_files": len(under_src), "left_out": PACKS, "looked_up": 2,
        "not_in_source": ["deadmans-switch/host", "deadmans-switch/firmware/partitions"]}
    assert install == {"step": "install", "environment": str(work / "env")}
    assert places["package"] == str(work / "env" / "site" / "src" / "__init__.py")
    assert len(places["resources"]) == len(check_wheel.LOOKED_UP) == 4
    assert all(Path(place).is_file() for place in places["resources"])
    assert start == {"step": "start", "address": "http://127.0.0.1:50123", "seconds_to_serve": 2.5,
                     "probes": [{"path": "/reform", "status": 200}],
                     "screen": "a desktop of its own"}
    assert stage.kinds() == ["git", "wheel", "venv", "install", "check", "places"]
    assert len(smoke.calls) == 1


def test_the_wheel_is_built_from_a_copy_that_holds_only_what_git_does_not_ignore(
        checkout, tmp_path):
    before = _files(checkout)
    assert {"build/lib/src/gone.py", "old.egg-info/PKG-INFO",
            "deadmans-switch/host/provision.py"} <= before and "src/deleted.py" not in before

    _, stage, _, work = run_check(checkout, tmp_path)

    assert _files(work / "source") == COPIED, (
        "what an earlier build left, a deleted file or a submodule got into the copy")
    for name in ("src/version.py", "src/app.py", "assets/cc-logo.png"):
        assert (work / "source" / name).read_bytes() == (checkout / name).read_bytes(), name
    command, options = stage.command("wheel")
    assert command == ["the-python", "-m", "pip", "wheel", str(work / "source"), "--no-deps",
                       "--wheel-dir", str(work / "wheelhouse"), "--no-input",
                       "--disable-pip-version-check"]
    assert options["cwd"] == str(work), "the build is started away from the checkout"
    assert _files(checkout) == before, "the check left something in the checkout, or took it"


def test_git_is_asked_for_tracked_and_new_files_and_not_for_ignored_ones(checkout, tmp_path):
    _, stage, _, _ = run_check(checkout, tmp_path)

    command, options = stage.command("git")
    assert command == ["git", "-C", str(checkout), "ls-files", "-z", "--cached", "--others",
                       "--exclude-standard"]
    assert options["cwd"] == str(checkout)


def test_the_wheel_is_laid_out_as_an_install_lays_it_out_for_the_third_look(checkout, tmp_path):
    _, _, _, work = run_check(checkout, tmp_path)

    view = _files(work / "view")
    assert view == {name for name in COPIED - set(PACKS)
                    if name.startswith(("src/", "assets/", "data/")) or name == "docs/HOWTO.md"}
    assert (work / "view" / "assets" / "cc-logo.png").read_bytes() == (
        checkout / "assets" / "cc-logo.png").read_bytes()


def test_the_wheel_that_was_built_goes_into_a_new_environment_with_what_it_depends_on(
        checkout, tmp_path):
    _, stage, _, work = run_check(checkout, tmp_path)

    assert stage.command("venv")[0] == ["the-python", "-m", "venv", str(work / "env")]
    install = stage.command("install")[0]
    assert install == [_program(work, "python"), "-m", "pip", "install",
                       str(work / "wheelhouse" / WHEEL), "--no-input",
                       "--disable-pip-version-check"]
    assert "--no-deps" not in install, "a bare install has to be able to start the app"
    assert stage.command("check")[0] == [_program(work, "python"), "-m", "pip", "check"]
    assert all(options["cwd"] == str(work) for kind, _, options in stage.ran
               if kind in ("venv", "install", "check"))


def test_the_installed_app_is_asked_where_its_files_are_blind_to_everything_but_itself(
        checkout, tmp_path):
    _, stage, _, work = run_check(checkout, tmp_path)

    command, options = stage.command("places")
    assert command == [_program(work, "python"), "-I", "-c", check_wheel.WHERE,
                       json.dumps(check_wheel.LOOKED_UP)]
    assert options["cwd"] == str(work / "env"), "asked from inside the environment"


def test_the_installed_program_is_started_and_has_to_report_the_version_of_the_source(
        checkout, tmp_path):
    _, _, smoke, work = run_check(checkout, tmp_path)
    assert smoke.calls == [([_program(work, "cyber-controller")], VERSION,
                            {"wait": 90.0, "visible": False})]


def test_the_wait_and_the_desktop_are_passed_on_to_the_smoke(checkout, tmp_path):
    _, _, smoke, _ = run_check(checkout, tmp_path, wait=7.5, visible=True)
    assert smoke.calls[0][2] == {"wait": 7.5, "visible": True}


def test_no_command_shows_a_window_waits_for_input_or_runs_without_a_limit(checkout, tmp_path):
    _, stage, _, _ = run_check(checkout, tmp_path)

    assert len(stage.ran) == 6
    for kind, _, options in stage.ran:
        assert options["capture_output"] is True and options["stdin"] is subprocess.DEVNULL, kind
        assert options["creationflags"] == NO_WINDOW, kind
        assert 0 < options["timeout"] <= 1800, kind
        assert options["text"] is True and options["errors"] == "replace", kind


def test_python_is_not_told_to_import_from_elsewhere_while_the_check_runs(
        checkout, tmp_path, monkeypatch):
    """With PYTHONPATH naming a checkout the installed app would run the checkout's modules."""
    monkeypatch.setenv("PYTHONPATH", str(checkout))
    monkeypatch.setenv("PYTHONHOME", "somewhere")

    report, stage, smoke, _ = run_check(checkout, tmp_path)

    nothing = {"PYTHONPATH": None, "PYTHONHOME": None}
    assert report["ok"] and stage.elsewhere == [nothing] * 6 and smoke.elsewhere == [nothing]
    assert os.environ["PYTHONPATH"] == str(checkout) and os.environ["PYTHONHOME"] == "somewhere"


def test_the_environment_is_put_back_after_a_check_that_failed(checkout, tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", "kept")
    monkeypatch.delenv("PYTHONHOME", raising=False)

    report, stage, _, _ = run_check(checkout, tmp_path, wrong="the build fails")

    assert not report["ok"] and stage.elsewhere[-1]["PYTHONPATH"] is None
    assert os.environ["PYTHONPATH"] == "kept" and "PYTHONHOME" not in os.environ


def test_the_environment_is_put_back_when_the_body_raises(monkeypatch):
    monkeypatch.setenv("PYTHONPATH", "kept")
    with pytest.raises(RuntimeError), check_wheel.only_what_is_installed():
        assert "PYTHONPATH" not in os.environ
        raise RuntimeError("something else went wrong")
    assert os.environ["PYTHONPATH"] == "kept"


# -- a wheel that is wrong, each way it can be ----------------------------------------------

ALL = ["git", "wheel", "venv", "install", "check", "places"]
NOT_TAKEN = ("is in the source and not in the wheel: no line of [tool.setuptools.package-data] "
             "in pyproject.toml takes it")
WRONG = [
    # what goes wrong, the step it stops at, what the report says, how many commands ran
    ("no git", "copy", "listing the files of the source with git could not be started", 1),
    ("git hangs", "copy", "listing the files of the source with git did not end within 120", 1),
    ("the build fails", "build", "building the wheel ended with exit code 1:", 2),
    ("wheel hangs", "build", "building the wheel did not end within 900 seconds", 2),
    ("no wheel", "build", "the build made 0 wheels, not one: none", 2),
    ("two wheels", "build", f"the build made 2 wheels, not one: another-1.0-py3-none-any.whl, "
                            f"{WHEEL}", 2),
    ("no template", "holds", "the wheel does not hold what the app needs:\n"
                             "missing resource: src/ui/web/templates/reform.html", 2),
    ("a module is not in the wheel", "holds", f"src/new_module.py {NOT_TAKEN}", 2),
    ("a module is another one", "holds", "src/app.py in the wheel is not the file of the "
                                         "source", 2),
    ("a file nobody has", "holds", "src/gone.py is in the wheel and not in the source", 2),
    ("the packs got in", "holds", "src/config/tools/some.manifest.json is in the wheel, and "
                                  "pyproject.toml leaves it out on purpose", 2),
    ("the logo is not in the wheel", "holds",
     "assets/cc-logo.png is looked up by the app (src/app.py:3) and is not in the wheel: "
     "[tool.setuptools.data-files] in pyproject.toml does not take it", 2),
    ("the logo is another one", "holds", "assets/cc-logo.png in the wheel is not the file of "
                                         "the source", 2),
    ("a file that climbs out", "holds", "the wheel holds a file that names a folder above it: "
                                        "src/../../climbed.py", 2),
    ("no environment", "install", "making the virtual environment ended with exit code 1:\n"
                                  "Error: the environment could not be made", 3),
    ("venv hangs", "install", "making the virtual environment did not end within 600 seconds", 3),
    ("the install fails", "install", "installing the wheel ended with exit code 1:\n"
                                     "ERROR: No matching distribution found for flask>=3.0", 4),
    ("install hangs", "install", "installing the wheel did not end within 1800 seconds", 4),
    ("pip check complains", "install", "checking what was installed (pip check) ended with exit "
                                       "code 1:\ncyber-controller 9.8.7b6 requires flask", 5),
    ("the probe fails", "places", "asking the installed app where its files are ended with exit "
                                  "code 1:\nTraceback", 6),
    ("no answer", "places", "the installed app did not say where its files are:\n"
                            "nothing that can be read", 6),
    ("a short answer", "places", "the installed app did not say where its files are:", 6),
    ("an answer without the package", "places", "the installed app did not say where its files "
                                                "are:", 6),
    ("the package is the checkout's", "places", "which is not in the environment", 6),
    ("a file is not there", "places", "assets/cc-logo.png is looked for at", 6),
    ("a file is elsewhere", "places", "docs/HOWTO.md was found at", 6),
    ("no program", "start", "the install made no cyber-controller", 6),
]


@pytest.mark.parametrize("wrong, step, says, ran", WRONG, ids=[row[0] for row in WRONG])
def test_what_is_wrong_stops_the_check_at_its_step(checkout, tmp_path, wrong, step, says, ran):
    report, stage, smoke, _ = run_check(checkout, tmp_path, wrong=wrong)

    assert report["ok"] is False and report["failed_step"] == step
    assert len(report["problems"]) == 1 and says in report["problems"][0]
    assert stage.kinds() == ALL[:ran], "a step went on after the one that failed"
    assert smoke.calls == [], "the app was started although a step before had failed"
    names = ["copy", "build", "holds", "install", "places", "start"]
    assert [done["step"] for done in report["steps"]] == names[:names.index(step)]


def test_each_look_into_the_wheel_says_all_it_found(checkout, tmp_path):
    """A missing template is on the hand-kept list and under ``src/``, so two looks name it. A
    pack is forbidden by the list and left out on purpose, and its manifest only the second."""
    report = run_check(checkout, tmp_path, wrong="no template")[0]
    assert report["problems"] == [
        "the wheel does not hold what the app needs:\n"
        "missing resource: src/ui/web/templates/reform.html\n"
        f"src/ui/web/templates/reform.html {NOT_TAKEN}"]

    shutil.rmtree(tmp_path / "work")
    report = run_check(checkout, tmp_path, wrong="the packs got in")[0]
    on_purpose = "is in the wheel, and pyproject.toml leaves it out on purpose"
    assert report["problems"] == [
        "the wheel does not hold what the app needs:\n"
        "forbidden distribution member (.pack): src/config/tools/some.pack\n"
        f"src/config/tools/some.manifest.json {on_purpose}\n"
        f"src/config/tools/some.pack {on_purpose}"]

    shutil.rmtree(tmp_path / "work")
    report = run_check(checkout, tmp_path, wrong="the logo is not in the wheel")[0]
    assert report["problems"][0].count("assets/cc-logo.png") == 2, (
        "once by the list, once as a file the app looks up")


def test_a_wheel_that_lost_its_package_is_told_in_a_screenful(checkout, tmp_path):
    report = run_check(checkout, tmp_path, wrong="the package is not in the wheel")[0]

    lines = report["problems"][0].splitlines()
    under_src = len([name for name in COPIED if name.startswith("src/")]) - len(PACKS)
    listed = len([name for name in verify.REQUIRED_SUFFIXES if name.startswith("src/")]) + len(
        verify.MINIMUM_PREFIX_COUNTS)
    assert lines[0] == "the wheel does not hold what the app needs:"
    assert len(lines) == 1 + check_wheel.SHOWN + 1
    assert lines[-1] == f"and {listed + under_src - check_wheel.SHOWN} more"


def test_a_file_the_app_looks_up_has_to_be_in_the_wheel_wherever_it_is(checkout, tmp_path):
    """The tie that was missing: a lookup added to the app with no line in pyproject.toml."""
    _write(checkout, "docs/RECON.md")
    _write(checkout, "src/app.py", APP + 'GUIDE = resource_path("docs", "RECON.md")\n')

    report = run_check(checkout, tmp_path)[0]

    assert report["failed_step"] == "holds" and report["problems"] == [
        "the wheel does not hold what the app needs:\n"
        "docs/RECON.md is looked up by the app (src/app.py:6) and is not in the wheel: "
        "[tool.setuptools.data-files] in pyproject.toml does not take it"]


def test_a_lookup_that_cannot_be_read_from_the_source_fails_the_look(checkout, tmp_path):
    _write(checkout, "src/app.py", APP + "ANY = resource_path(*NAMES)\n")

    report = run_check(checkout, tmp_path)[0]

    assert report["failed_step"] == "holds" and report["problems"] == [
        "the wheel does not hold what the app needs:\n"
        "the resource_path call at src/app.py:6 cannot be read from the source"]


def test_the_package_and_each_file_are_named_with_where_they_were_found(checkout, tmp_path):
    report = run_check(checkout, tmp_path, wrong="the package is the checkout's")[0]
    assert report["problems"] == [
        f"the package was imported from {checkout / 'src' / '__init__.py'}, which is not in the "
        "environment"]

    work = tmp_path / "work"
    shutil.rmtree(work)
    report = run_check(checkout, tmp_path, wrong="a file is not there")[0]
    logo = work / "env" / "share" / "cyber-controller" / "assets" / "cc-logo.png"
    assert report["problems"] == [f"assets/cc-logo.png is looked for at {logo}, and is not there"]

    shutil.rmtree(work)
    report = run_check(checkout, tmp_path, wrong="a file is elsewhere")[0]
    assert report["problems"] == [
        f"docs/HOWTO.md was found at {checkout / 'docs' / 'HOWTO.md'}, which is not in the "
        "environment"]


def test_a_long_output_is_cut_to_its_last_lines(checkout, tmp_path, monkeypatch):
    monkeypatch.setattr(check_wheel, "BUILD_DEPTH", 0)
    report = run_check(checkout, tmp_path, wrong="the build fails")[0]

    lines = report["problems"][0].splitlines()
    assert lines[0] == "building the wheel ended with exit code 1:"
    assert lines[1:] == [f"line {number}" for number in range(71, 100)] + ["error: no src"]


@pytest.mark.parametrize("platform, length, said", [
    ("win32", 125, True), ("win32", 124, False), ("win32", 40, False),
    ("linux", 200, False), ("darwin", 200, False),
], ids=["Windows, too deep", "Windows, just fits", "Windows, shallow", "Linux", "macOS"])
def test_a_build_that_failed_in_a_deep_folder_on_windows_is_told_why(
        monkeypatch, platform, length, said):
    """Seen on the first real run: setuptools reports the limit on the length of a path as
    "No such file or directory", for a file in a folder it has just made."""
    monkeypatch.setattr(check_wheel.sys, "platform", platform)
    work = Path("C:/" + "w" * (length - 3))
    assert len(str(work)) == length

    def no_build(command, **options):
        return subprocess.CompletedProcess(command, 1, "error: could not create 'x'\n", "")

    with pytest.raises(check_wheel.Failed) as failed:
        check_wheel.build_wheel(work / "source", work / "wheelhouse", "the-python", run=no_build)

    problem = str(failed.value)
    assert problem.startswith("building the wheel ended with exit code 1:\nerror: could not")
    assert ("characters longer" in problem) is said
    if said:
        assert problem.endswith(
            "\nThe work folder's path is 125 characters long. The build makes paths about 135 "
            "characters longer, and Windows makes none of more than 259 unless long paths are "
            'switched on. "No such file or directory" above is that. Name a shallower folder '
            "with --work, or none.")


def test_a_build_that_passed_in_a_deep_folder_is_told_nothing(checkout, tmp_path, monkeypatch):
    monkeypatch.setattr(check_wheel, "BUILD_DEPTH", 10_000)
    report = run_check(checkout, tmp_path)[0]
    assert report["ok"] is True and report["problems"] == []


@pytest.mark.parametrize("smoke, says", [
    (Smoke(["/reform answered 500, not 200 with a body", "the app's log has 1 error(s)"]),
     "the installed app did not pass:\n/reform answered 500, not 200 with a body\n"
     "the app's log has 1 error(s)"),
    (Smoke(ok=False), "the installed app did not pass:\nthe smoke gave no reason"),
], ids=["with reasons", "with none"])
def test_an_app_that_does_not_serve_fails_the_last_step(checkout, tmp_path, smoke, says):
    report, stage, _, _ = run_check(checkout, tmp_path, smoke=smoke)

    assert report["ok"] is False and report["failed_step"] == "start"
    assert report["problems"] == [says]
    assert [done["step"] for done in report["steps"]] == [
        "copy", "build", "holds", "install", "places"]


# -- what is left out of the wheel on purpose -------------------------------------------------

@pytest.mark.parametrize("name, out", [
    ("src/config/tools/aircrack-ng-1.7-win.pack", True),
    ("src/config/tools/aircrack-ng-1.7-win.manifest.json", True),
    ("src/config/tools/deeper/any.file", True),
    ("src/config/toolset.json", False),
    ("src/config/profiles/lxveos.json", False),
    ("src/config/ble_company_ids.SOURCE.md", False),
    ("other/src/config/tools/x.pack", False),
])
def test_what_is_left_out_of_the_wheel(name, out):
    assert check_wheel.left_out(name) is out


def test_what_is_left_out_is_there_to_leave_out_and_pyproject_says_why():
    tracked = [path.relative_to(ROOT).as_posix() for path in (ROOT / "src").rglob("*")
               if path.is_file()]
    for pattern in check_wheel.LEFT_OUT:
        assert any(check_wheel.fnmatch.fnmatchcase(name, pattern) for name in tracked), (
            f"nothing under src/ is left out by {pattern}: take it off the list")
    project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "tool pack is\n# intentionally not added to Python distributions" in project
    assert not [name for name in tracked if check_wheel.left_out(name)
                and "/tools/" not in name], "something other than a tool pack is left out"


# -- a source that cannot be checked --------------------------------------------------------

def test_a_folder_that_is_no_checkout_is_refused_with_what_is_needed(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    plain = tmp_path / "plain"
    _write(plain, "src/version.py", f'__version__ = "{VERSION}"\n')

    report, stage, smoke, work = run_check(plain, tmp_path)

    assert report["failed_step"] == "copy" and report["steps"] == []
    assert "ended with exit code 128" in report["problems"][0]
    assert report["problems"][0].endswith(check_wheel.NEEDS_GIT)
    assert stage.kinds() == ["git"] and smoke.calls == [] and _files(work) == set()


def test_a_checkout_in_which_git_lists_no_file_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    empty = tmp_path / "empty"
    empty.mkdir()
    _git(empty, "init", "-q")

    report, stage, _, _ = run_check(empty, tmp_path)

    assert report["failed_step"] == "copy"
    assert report["problems"] == [f"git lists no file in {empty}\n{check_wheel.NEEDS_GIT}"]
    assert stage.kinds() == ["git"]


def test_without_git_the_report_says_what_is_needed(checkout, tmp_path):
    report = run_check(checkout, tmp_path, wrong="no git")[0]
    assert report["problems"][0].endswith(check_wheel.NEEDS_GIT)


@pytest.mark.parametrize("version_file, says", [
    (None, "src/version.py of the source could not be read:"),
    ('"""No version here."""\n', "src/version.py of the source declares no __version__"),
    ('version = "1.2.3"\n', "src/version.py of the source declares no __version__"),
], ids=["absent", "empty", "another name"])
def test_a_source_that_does_not_say_its_version_is_refused_before_anything_is_built(
        checkout, tmp_path, version_file, says):
    if version_file is None:
        (checkout / "src" / "version.py").unlink()
    else:
        _write(checkout, "src/version.py", version_file)

    report, stage, _, _ = run_check(checkout, tmp_path)

    assert report["failed_step"] == "copy" and says in report["problems"][0]
    assert stage.kinds() == ["git"], "a wheel was built of a source with no version to compare"


@pytest.mark.parametrize("text, version", [
    ('__version__ = "2.1.0-beta.1"\n', "2.1.0-beta.1"),
    ("import re\n\n__version__ = '3.0.0'\n", "3.0.0"),
    ('__version__="1.2.3"  # the one place\n', "1.2.3"),
])
def test_the_version_is_read_as_the_release_job_reads_it(tmp_path, text, version):
    _write(tmp_path, "src/version.py", text)
    assert check_wheel.source_version(tmp_path) == version


def test_the_real_source_says_the_version_the_app_reports():
    from src.version import __version__
    assert check_wheel.source_version(ROOT) == __version__


# -- what is asked of the installed app -----------------------------------------------------

def test_every_file_looked_up_is_one_the_source_has_and_the_wheel_is_checked_for():
    for parts in check_wheel.LOOKED_UP:
        assert ROOT.joinpath(*parts).is_file(), parts
        held = "/".join(parts) if parts[0] == "src" else "share/cyber-controller/" + "/".join(parts)
        assert held in verify.REQUIRED_SUFFIXES, f"the wheel is not checked for {held}"
    assert {parts[0] for parts in check_wheel.LOOKED_UP} == {"src", "assets", "docs", "data"}, (
        "one of the package's own, and one of each folder installed beside the package")


def test_the_question_put_to_the_installed_app_runs_and_is_understood(monkeypatch, capsys):
    """Run here, the question finds this checkout's package and files, and the answer is read
    as one that is inside the place it came from."""
    monkeypatch.setattr(sys, "argv", ["-c", json.dumps(check_wheel.LOOKED_UP)])
    exec(compile(check_wheel.WHERE, "<the question>", "exec"), {})  # noqa: S102
    printed = capsys.readouterr().out

    answer = json.loads(printed)
    assert Path(answer["package"]) == ROOT / "src" / "__init__.py"
    assert [Path(place) for place in answer["resources"]] == [
        ROOT.joinpath(*parts) for parts in check_wheel.LOOKED_UP]

    def the_answer(command, **options):
        return subprocess.CompletedProcess(command, 0, printed, "")

    assert check_wheel.installed_places(ROOT, run=the_answer) == answer
    with pytest.raises(check_wheel.Failed, match="which is not in the environment"):
        check_wheel.installed_places(ROOT / "tests", run=the_answer)


@pytest.mark.parametrize("platform, python, program", [
    ("win32", "env/Scripts/python.exe", "env/Scripts/cyber-controller.exe"),
    ("linux", "env/bin/python", "env/bin/cyber-controller"),
    ("darwin", "env/bin/python", "env/bin/cyber-controller"),
])
def test_where_an_environment_keeps_its_programs(monkeypatch, platform, python, program):
    monkeypatch.setattr(check_wheel.sys, "platform", platform)
    assert check_wheel.env_program(Path("env"), "python").as_posix() == python
    assert check_wheel.env_program(Path("env"), "cyber-controller").as_posix() == program


# -- the command ----------------------------------------------------------------------------

GOOD = {"source": "the source", "ok": True, "problems": [], "steps": [
    {"step": "copy", "files": 1234, "version": VERSION},
    {"step": "build", "wheel": WHEEL, "bytes": 7654321},
    {"step": "holds", "members": 1100, "source_files": 1050, "left_out": PACKS,
     "looked_up": 152, "not_in_source": ["deadmans-switch/host"]},
    {"step": "install", "environment": "the environment"},
    {"step": "places", "package": "a", "resources": ["b", "c", "d", "e"]},
    {"step": "start", "address": "http://127.0.0.1:50123", "seconds_to_serve": 2.5,
     "probes": [], "screen": "a desktop of its own"}]}
BAD = {"source": "the source", "ok": False, "failed_step": "holds",
       "problems": ["the wheel does not hold what the app needs:\nmissing resource: one\n"
                    "missing resource: two"],
       "steps": GOOD["steps"][:2]}


@pytest.fixture
def checked(monkeypatch):
    """``check`` stood in for: it passes every wheel. Returns what ``main`` asked of it."""
    asked = []

    def check(source, work, **options):
        asked.append({"source": source, "work": work, "options": options,
                      "work_was_empty": work.is_dir() and not any(work.iterdir())})
        return GOOD

    monkeypatch.setattr(check_wheel, "check", check)
    return asked


def _main(*words: str) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = check_wheel.main(list(words))
    return code, out.getvalue()


def test_a_wheel_that_passed_is_said_step_by_step_and_the_command_ends_with_0(checked):
    code, said = _main()

    assert code == 0
    assert said.splitlines() == [
        f"  ok  copy     1,234 files, version {VERSION}",
        f"  ok  build    {WHEEL}, 7,654,321 bytes",
        "  ok  holds    1,100 files in the wheel. Of the source's 1,050 under src/ all are in it "
        "byte for byte but 2 left out on purpose, and the 152 files the app looks up are in place",
        "      note: the app looks up deadmans-switch/host, which this source does not have, so "
        "it is not in the wheel",
        "  ok  install  with what it depends on, and pip check is content",
        "  ok  places   the package and 4 data files, all in the environment",
        "  ok  start    served at http://127.0.0.1:50123 after 2.5 seconds",
        "wheel OK: built, installed and started"]


def test_a_wheel_that_failed_names_its_step_and_the_command_ends_with_1(monkeypatch):
    monkeypatch.setattr(check_wheel, "check", lambda source, work, **options: BAD)

    code, said = _main()

    assert code == 1
    assert said.splitlines() == [
        f"  ok  copy     1,234 files, version {VERSION}",
        f"  ok  build    {WHEEL}, 7,654,321 bytes",
        "WHEEL FAIL (holds): the wheel does not hold what the app needs:",
        "    missing resource: one",
        "    missing resource: two",
        "wheel FAILED"]


def test_this_checkout_is_what_is_built_unless_another_is_named(checked, tmp_path):
    _main()
    _main("--source", str(tmp_path))

    assert checked[0]["source"] == ROOT == check_wheel.ROOT
    assert checked[1]["source"] == tmp_path.resolve()
    assert checked[0]["options"] == {"wait": 90.0, "visible": False}


def test_the_wait_and_the_desktop_can_be_asked_for(checked):
    _main("--wait", "12", "--visible-desktop")
    assert checked[0]["options"] == {"wait": 12.0, "visible": True}


def test_without_a_work_folder_a_temporary_one_is_made_and_removed(checked):
    _main()

    work = checked[0]["work"]
    assert checked[0]["work_was_empty"] and not work.exists()
    assert work != ROOT and ROOT not in work.parents, "the work folder was inside the checkout"
    assert work.name.startswith("cc-wheel-")


def test_a_work_folder_that_is_named_is_made_and_kept(checked, tmp_path):
    work = tmp_path / "kept" / "here"

    assert _main("--source", str(ROOT), "--work", str(work))[0] == 0
    assert checked[0]["work"] == work and checked[0]["work_was_empty"] and work.is_dir()


def test_an_empty_work_folder_that_exists_is_used(checked, tmp_path):
    assert _main("--work", str(tmp_path))[0] == 0
    assert checked[0]["work"] == tmp_path.resolve()


@pytest.mark.parametrize("make, says", [
    (lambda tmp: _write(tmp, "work/kept.txt").parent, "is not an empty folder"),
    (lambda tmp: _write(tmp, "work"), "is not an empty folder"),
    (lambda tmp: tmp / "source" / "work", "is inside the source"),
    (lambda tmp: tmp / "source", "is inside the source"),
], ids=["it holds a file", "it is a file", "inside the source", "the source itself"])
def test_a_work_folder_that_cannot_be_used_is_refused_and_left_alone(
        checked, tmp_path, make, says):
    (tmp_path / "source").mkdir()
    work = make(tmp_path)
    before = _files(tmp_path)

    code, said = _main("--source", str(tmp_path / "source"), "--work", str(work))

    assert code == 1 and checked == []
    assert said.splitlines() == [f"wheel FAILED: the work folder {work.resolve()} {says}"]
    assert _files(tmp_path) == before and not (tmp_path / "source" / "work").exists()


def test_the_report_is_written_where_it_is_asked_for(checked, tmp_path):
    out = tmp_path / "report.json"

    _main("--out", str(out))

    assert json.loads(out.read_text(encoding="utf-8")) == GOOD


# -- the job that runs it ---------------------------------------------------------------------

TESTS_WORKFLOW = yaml.safe_load(
    (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8"))


def test_the_tests_workflow_checks_the_wheel_on_every_push():
    triggers = TESTS_WORKFLOW.get("on", TESTS_WORKFLOW.get(True))
    assert {"push", "pull_request"} <= set(triggers)
    assert triggers["push"] is None, "a filter on push would leave tags or branches unchecked"
    job = TESTS_WORKFLOW["jobs"]["wheel"]
    runs = [step["run"].strip() for step in job["steps"] if "run" in step]
    assert runs == ["python scripts/check_wheel.py --out wheel-check.json"]
    assert "needs" not in job and "if" not in job and "continue-on-error" not in job
    assert all("continue-on-error" not in step for step in job["steps"])


def test_the_wheel_job_has_python_312_a_time_limit_and_no_more_rights_than_reading():
    job = TESTS_WORKFLOW["jobs"]["wheel"]

    assert job["permissions"] == {"contents": "read"}
    assert 0 < job["timeout-minutes"] <= 30
    checkout, python = job["steps"][0], job["steps"][1]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"] == {"persist-credentials": False}
    assert python["uses"].startswith("actions/setup-python@")
    assert python["with"] == {"python-version": "3.12"}
    assert "secrets." not in json.dumps(job) and "github.token" not in json.dumps(job)


def test_the_wheel_job_keeps_its_report_whether_it_passed_or_not():
    upload = TESTS_WORKFLOW["jobs"]["wheel"]["steps"][-1]

    assert upload["uses"].startswith("actions/upload-artifact@")
    assert upload["if"] == "always()"
    assert upload["with"]["path"] == "wheel-check.json"
