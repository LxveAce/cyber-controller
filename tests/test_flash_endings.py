import json
import os
import sys
import threading
from dataclasses import asdict
from functools import cache
from importlib import import_module
from pathlib import Path

import pytest

from src.core import tool_process
from tests.golden.flash.endings.harness import Case, FakeRunner, Run

FOLDER = Path(__file__).parent / "golden/flash/endings"


def _row(case: Case, folder: Path) -> dict:
    folder.mkdir()
    with pytest.MonkeyPatch.context() as patch:
        ended = case.drive(patch, folder)
    run = asdict(case.run) if case.run else None
    if run and run["leaves"] is None:
        del run["leaves"]
    return {"run": run, **asdict(ended)}


def _compare(field, expected, actual):
    if isinstance(expected, dict) and isinstance(actual, dict):
        assert expected.keys() == actual.keys(), f"{field} fields differ: {expected.keys() ^ actual.keys()}"
        for key in expected:
            _compare(f"{field}.{key}", expected[key], actual[key])
        return
    # JSON distinguishes false from 0 and gives tuples the same form as saved lists.
    before = json.dumps(expected)
    after = json.dumps(actual)
    if before != after:
        pytest.fail(f"{field}: {before} became {after}")


def _cases(name):
    return import_module(f"tests.golden.flash.endings.{name}_jobs").CASES


@cache
def _saved(name):
    return json.loads((FOLDER / f"{name}.json").read_text(encoding="utf-8"))


MODULES = {p.stem.removesuffix("_jobs") for p in FOLDER.glob("*_jobs.py")}
FILES = {p.stem for p in FOLDER.glob("*.json")}
UPDATE = os.environ.get("UPDATE_FLASH_ENDINGS")


if UPDATE:
    def test_update_flash_endings(tmp_path):
        assert UPDATE in MODULES, f"No {UPDATE}_jobs.py"
        jobs = {job: {key: _row(case, tmp_path / f"{job}-{key}")
                      for key, case in endings.items()} for job, endings in _cases(UPDATE).items()}
        record = {"shape": 1, "made_from": "fakes", "jobs": jobs}
        path = FOLDER / f"{UPDATE}.json"
        text = json.dumps(record, indent=2, sort_keys=True) + "\n"
        path.write_text(text, encoding="utf-8", newline="\n")
        pytest.skip(f"Updated {path.name}")
else:
    def test_endings_are_paired():
        assert MODULES == FILES, (
            f"Missing JSON for {MODULES - FILES}, missing modules for {FILES - MODULES}")
        for name in sorted(MODULES):
            record = _saved(name)
            header = {k: v for k, v in record.items() if k != "jobs"}
            _compare(name, {"shape": 1, "made_from": "fakes"}, header)
            saved = record["jobs"]
            cases = _cases(name)
            assert saved.keys() == cases.keys(), f"{name} jobs differ: {saved.keys() ^ cases.keys()}"
            for job, rows in cases.items():
                old = saved[job]
                assert old.keys() == rows.keys(), (
                    f"{name}/{job} missing rows {rows.keys() - old.keys()}, "
                    f"missing cases {old.keys() - rows.keys()}")

    @pytest.mark.parametrize("name,job,ending,case", [
        pytest.param(name, job, ending, case, id=f"{name}/{job}/{ending}")
        for name in sorted(MODULES & FILES)
        for job, rows in _cases(name).items()
        for ending, case in rows.items()
    ])
    def test_an_ending(name, job, ending, case, tmp_path):
        expected = _saved(name)["jobs"][job][ending]
        _compare(f"{name}/{job}/{ending}", expected, _row(case, tmp_path / "job"))


def _command(script, *args):
    return tool_process.Command([sys.executable, "-c", script, *args], tool_process.Touch.COMPUTER)


@pytest.mark.parametrize("gone", [True, False])
@pytest.mark.parametrize("end", [0, 2, "silent", "timed out", "cancelled", "output held"])
def test_runner_end(monkeypatch, tmp_path, end, gone):
    if not gone:
        monkeypatch.setattr(tool_process._Tree, "gone", lambda self: False)
        monkeypatch.setattr(tool_process, "GONE_WAIT", 0.1)
    monkeypatch.setattr(tool_process, "LEFT_OPEN", 0.2)
    path = str(tmp_path / "image.bin")
    sleep = "import time; time.sleep(10)"
    lines = ()
    if end == "output held":
        script = ("import subprocess, sys; "
                  f"subprocess.Popen([sys.executable, '-c', {sleep!r}], stdout=sys.stdout)")
    elif end in ("silent", "timed out"):
        script = sleep
    else:
        lines = (path,)
        then = sleep if end == "cancelled" else f"sys.exit({end})"
        script = f"import sys; print(sys.argv[1], flush=True); {then}"
    command = _command(script, path)
    stop = threading.Event()
    fake = FakeRunner(Run(lines, end, gone), cancel=stop.set)

    def observe(runner):
        stop.clear()
        heard = []

        def say(line):
            heard.append((type(line), str(line)))
            if runner is tool_process.run and end == "cancelled" and type(line) is str:
                stop.set()

        with tool_process.for_work(stop):
            code = runner(command, say, echo=f"$ read {path}", name=path,
                          silence=0.2 if end == "silent" else 10,
                          whole=0.2 if end == "timed out" else None)
        return type(code), code, heard, stop.is_set()

    assert observe(fake) == observe(tool_process.run)
    assert fake.started == [list(command)]


@pytest.mark.parametrize("end", ["not started", "stopped before the start", "another board",
                                 "spent", "already stopped", "stop at echo", "change at echo"])
def test_runner_refusal(tmp_path, end):
    def observe(real):
        stop = threading.Event()
        command = _command("pass")
        if end == "not started":
            command[0] = str(tmp_path / "missing.exe")
        mark = tool_process._write_mark("test", lambda: True)
        command = tool_process.Command(command, mark)
        if end == "spent":
            mark._spend()
        if end in ("spent", "already stopped") or (real and end == "stopped before the start"):
            stop.set()
        fake_end = end if end in ("not started", "stopped before the start", "another board") else 0
        fake = FakeRunner(Run((), fake_end), cancel=stop.set)
        runner = tool_process.run if real else fake
        heard = []

        def check():
            if end == "change at echo" and heard:
                return False
            return end != "another board" if real else fake.same_board()

        def say(line):
            if end == "stop at echo":
                stop.set()
            if end == "not started" and line.startswith("[error] "):
                assert line.removeprefix("[error] ")
                heard.append((type(line), "[error]"))
            else:
                heard.append((type(line), str(line)))

        with tool_process.for_work(stop, check=check):
            try:
                code = runner(command, say, echo="$ test", name="test", silence=10)
            except (tool_process.PortChanged, tool_process.StaleMark) as exc:
                code = type(exc), str(exc)
        assert not fake.started
        return type(code), code, heard, mark._why_not(), stop.is_set()

    assert observe(False) == observe(True)


def test_timeout_needs_a_limit():
    fake = FakeRunner(Run((), "timed out"))
    with pytest.raises(pytest.fail.Exception, match="whole-run limit"):
        fake(_command("pass"), print, echo="$ test", name="test", silence=10)


def _play(fake):
    return fake(_command("pass"), lambda line: None, echo="$ test", name="test", silence=10)


def test_no_run_left():
    with pytest.raises(pytest.fail.Exception, match="no run left"):
        _play(FakeRunner())


def test_unplayed_run():
    fake = FakeRunner(Run((), 0), Run((), 2))
    _play(fake)
    with pytest.raises(pytest.fail.Exception, match="run was never played"):
        fake.check_played()


@pytest.mark.parametrize("end", ["cancelled", "stopped before the start"])
def test_cancel_must_reach_the_work(end):
    with tool_process.for_work(threading.Event()):
        with pytest.raises(pytest.fail.Exception, match="stop did not reach the work"):
            _play(FakeRunner(Run((), end)))


def test_a_tool_not_seen_gone_may_still_hold_the_port():
    fake = FakeRunner(Run((), 0, gone=False), Run((), 0), Run((), 0))
    _play(fake)
    with tool_process.off_the_port():
        assert _play(fake) == 0
    with pytest.raises(pytest.fail.Exception, match="may still hold the port"):
        _play(fake)


def test_a_tool_off_the_port_cannot_hold_it():
    fake = FakeRunner(Run((), 0, gone=False), Run((), 0))
    with tool_process.off_the_port():
        _play(fake)
    assert _play(fake) == 0
