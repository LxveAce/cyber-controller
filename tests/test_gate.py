import json
import os
import subprocess
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tools import gate, gate_proc


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("tests").mkdir()

    def write(code, extra="", workers=1):
        cmd = [sys.executable, "-c", code]
        if "files =" in extra:
            cmd.append("{files}")
        Path("tests/lanes.toml").write_text(f"""
[gate]
worker_budget = 2
mode = "once"
workers = {workers}
memory_mb = 128
timeout_s = 60
[lane.example]
cmd = {json.dumps(cmd)}
{extra}
[profile.check]
lanes = ["example"]
""", encoding="utf-8")
    return write


def invoke(capsys, *args, expected=0, console=()):
    if not args:
        args = ("--profile", "check")
    assert gate.main(["run", "--runs", "runs", *args]) == expected
    out = capsys.readouterr().out
    for text in console:
        assert text in out
    tag, verdict, path = out.splitlines()[-1].split(" ", 2)
    assert tag == "GATE"
    assert verdict == {0: "pass", 1: "fail", 3: "partial"}[expected]
    assert ("PARTIAL" in out) == (expected == 3)
    report = json.loads((Path(path) / "gate.json").read_text())
    assert report["run_id"] == Path(path).name
    assert report["verdict"] == verdict
    assert report["profile"] == (None if "--lane" in args else "check")
    assert report["end"] >= report["start"]
    return Path(path), report["lanes"]["example"]


def test_manifest_and_profiles(repo, capsys):
    repo("print('3 passed, 2 skipped in 1.0s')")
    assert gate.main(["list"]) == 0
    assert "check: example" in capsys.readouterr().out
    _, lane = invoke(capsys)
    assert (lane["passed"], lane["skipped"], lane["exit_code"]) == (3, 2, 0)
    assert lane["peak_memory_mb"] > 0
    invoke(capsys, "--lane", "example", expected=3)
    repo("raise SystemExit(7)")
    _, lane = invoke(capsys, expected=1)
    assert lane["exit_code"] == 7
    invoke(capsys, "--lane", "example", expected=1)


@pytest.mark.parametrize(("args", "error"), [
    (["--profile", "absent"], "unknown profile absent"),
    (["--lane", "missing"], "unknown lane missing"),
    (["--profile", "check", "--only", "*"], "--only requires"),
])
def test_usage(repo, capsys, args, error):
    repo("pass")
    with pytest.raises(SystemExit) as exc:
        gate.main(["run", *args])
    assert exc.value.code == 2
    assert error in capsys.readouterr().err


def test_invalid_manifest(repo, capsys):
    repo("pass", workers=3)
    with pytest.raises(SystemExit) as exc:
        gate.main(["list"])
    assert exc.value.code == 2
    assert "worker_budget" in capsys.readouterr().err


def test_failed_lane_does_not_hide_later_results(repo, capsys):
    repo("raise SystemExit(1)")
    path = Path("tests/lanes.toml")
    data = path.read_text().replace('["example"]', '["example", "second"]')
    path.write_text(data + f'\n[lane.second]\ncmd = {json.dumps([sys.executable, "-c", "pass"])}')
    folder, _ = invoke(capsys, expected=1)
    lanes = json.loads((folder / "gate.json").read_text())["lanes"]
    assert list(lanes) == ["example", "second"]
    assert lanes["second"]["exit_code"] == 0


def test_complement_and_argument_file(repo):
    repo("pass", 'files = ["tests/*.txt"]\nselect = { excludes = "other" }')
    with Path("tests/lanes.toml").open("a") as stream:
        stream.write('''
[lane.other]
files = ["tests/*.txt"]
cmd = ["echo", "@{files}", "{workers}"]
select = { contains = "marker" }
''')
    Path("tests/a.txt").write_text("marker")
    Path("tests/b.txt").write_text("plain")
    _, lanes, _, _ = gate.manifest()
    assert lanes["example"].selected == ["tests/b.txt"]
    other = lanes["other"]
    files = other.selected
    assert files == ["tests/a.txt"]
    assert other.argv(files, Path()) == ["echo", "@files.txt", "1"]
    assert Path("files.txt").read_text().splitlines() == files


PER_FILE = 'mode = "per-file"\nfiles = ["tests/*.txt"]'


def invalid_inventory(capsys, *names):
    with pytest.raises(SystemExit) as exc:
        gate.main(["run", "--profile", "check"])
    assert exc.value.code == 2
    error = capsys.readouterr().err
    for name in names:
        assert name in error
    assert not Path(".gate-runs").exists()


def test_inventory_checks_lanes_outside_profile(repo, capsys):
    repo("pass")
    Path("tests/a.t").touch()
    with Path("tests/lanes.toml").open("a") as stream:
        stream.write('''
[lane.unrequested]
cmd = ["echo", "{files}"]
files = ["tests/*.t", "tests/missing.t", "tests/*.absent"]
''')
    invalid_inventory(capsys, "tests/missing.t", "tests/*.absent")


def test_inventory_reports_orphans_and_requires_exclusion_reasons(repo, capsys):
    repo("pass", 'files = ["tests/*.t"]')
    Path("tests/a.t").touch()
    Path("tests/sub").mkdir()
    Path("tests/sub/helper.t").touch()
    names = ["tests/sub/orphan.spec.js", "tests/orphan.test.cjs", "tests/sub/other.test.mjs",
             "tests/test_a.py", "tests/sub/b_test.py"]
    for name in names:
        Path(name).touch()
    invalid_inventory(capsys, *names)
    path = Path("tests/lanes.toml")
    with path.open("a") as stream:
        stream.write("\n[excluded]\n")
        for name in names:
            stream.write(f'"{name}" = " "\n')
    invalid_inventory(capsys, names[0])
    path.write_text(path.read_text().replace('" "', '"loaded by tests/a.t"'))
    _, lane = invoke(capsys)
    assert lane["selected"] == ["tests/a.t"]


def test_inventory_rejects_shared_tests(repo, capsys):
    repo("pass", 'files = ["tests/*.py"]')
    Path("tests/test_a.py").touch()
    with Path("tests/lanes.toml").open("a") as stream:
        stream.write('\n[lane.other]\nfiles = ["tests/test_a.py"]\ncmd = ["echo", "{files}"]')
    invalid_inventory(capsys, "tests/test_a.py", "example", "other")


def test_inventory_rejects_stale_flaky_entries(repo, capsys):
    repo("pass", PER_FILE)
    Path("tests/a.txt").touch()
    Path("tests/flaky.toml").write_text(
        '[flaky."tests/gone.txt"]\nreason = "intermittent"\nsince = 2025-01-01\n')
    invalid_inventory(capsys, "tests/gone.txt")


def test_lane_can_resolve_windows_user(repo, capsys, monkeypatch):
    monkeypatch.setenv("USERNAME", "test-user")
    monkeypatch.setenv("USERDOMAIN", "test-domain")
    monkeypatch.setenv("COMPUTERNAME", "test-host")
    repo("import getpass,os,tempfile; from pathlib import Path; "
         "assert getpass.getuser() == 'test-user'; "
         "assert os.environ['USERDOMAIN'] == 'test-domain'; "
         "assert os.environ['COMPUTERNAME'] == 'test-host'; "
         "assert Path.home() == Path(os.environ['CC_ISO_HOME']); "
         "assert Path(tempfile.gettempdir()) == Path.home() / 'tmp'")
    invoke(capsys)


def test_run_drops_caller_options(repo, capsys, monkeypatch):
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k test_ok")
    monkeypatch.setenv("NODE_OPTIONS", "--no-warnings")
    monkeypatch.setenv("UNRELATED_SETTING", "inherited")
    monkeypatch.setenv("NODE_PATH", "modules")
    repo("import os; assert os.environ['NODE_PATH'] == 'modules'; "
         "assert not {'PYTEST_ADDOPTS','NODE_OPTIONS','UNRELATED_SETTING'} & os.environ.keys()")
    invoke(capsys)


def test_compile_from_deep_folder(tmp_path, monkeypatch, capsys):
    manifest = Path(gate.__file__).resolve().parents[1] / "tests/lanes.toml"
    with manifest.open("rb") as stream:
        cmd = tomllib.load(stream)["lane"]["compile"]["cmd"]
    deep = tmp_path / ("n" * max(0, 120 - len(str(tmp_path))))
    (deep / "tests").mkdir(parents=True)
    (deep / "src").mkdir()
    monkeypatch.chdir(deep)
    Path("tests/lanes.toml").write_text(f"""
[gate]
worker_budget = 1
mode = "once"
workers = 1
memory_mb = 128
timeout_s = 60
[lane.compile]
cmd = {json.dumps(cmd)}
[profile.quick]
lanes = ["compile"]
""")
    source = Path("src/example.py")
    source.write_text("x = 1")
    assert gate.main(["run", "--profile", "quick"]) == 0
    assert "Running compile (standalone command)" in capsys.readouterr().out
    assert not list(deep.rglob("*.pyc"))
    source.write_text("x =")
    assert gate.main(["run", "--profile", "quick"]) == 1


def test_once_names_failed_tests(repo, capsys):
    repo("import pytest,sys; sys.exit(pytest.main(['-p','no:cacheprovider','-q','-rfE',"
         "*sys.argv[1:]]))", 'files = ["tests/test_*.py"]\n'
         'env_set = { PYTEST_DISABLE_PLUGIN_AUTOLOAD = "1" }')
    Path("tests/test_a.py").write_text("def test_setup(missing_fixture): pass")
    Path("tests/test_b.py").write_text("class TestCase:\n    def test_broken(self): assert False")
    names = ["tests/test_b.py::TestCase::test_broken", "tests/test_a.py::test_setup"]
    _, lane = invoke(capsys, expected=1, console=[*names, "Running example (2 files)"])
    assert lane["selected"] == ["tests/test_a.py", "tests/test_b.py"]
    assert {f["test"]: f["file"] for f in lane["failures"]} == {
        test: test.split("::")[0] for test in names
    }


def test_environment(repo, capsys, monkeypatch):
    for key in ("CC_LIVE_PORT", "CC_WEB_USER", "CC_WEB_PASS", "NODE_PATH"):
        monkeypatch.setenv(key, "inherited")
    keys = ("HOME", "USERPROFILE", "HOMEPATH", "HOMEDRIVE", "APPDATA", "LOCALAPPDATA",
            "TMP", "TEMP", "TMPDIR", "CC_GATE_CONFIG", "CC_ISO_HOME")
    flags = ("QT_QPA_PLATFORM", "QT_OPENGL", "QTWEBENGINE_DISABLE_SANDBOX",
             "PYTHONDONTWRITEBYTECODE", "CC_TEST_TIMEOUT_SCALE", "EXAMPLE")
    repo("import os,json,sys,pathlib; "
         "assert not {'CC_LIVE_PORT','CC_WEB_USER','CC_WEB_PASS','NODE_PATH'} & os.environ.keys(); "
         f"pathlib.Path(sys.argv[1]).write_text(json.dumps([os.environ[k] for k in {keys+flags}]))",
         PER_FILE + '\nenv_unset = ["NODE_PATH"]\n'
         'env_set = { EXAMPLE = "value", HOME = "inherited", CC_LIVE_PORT = "inherited" }',
         workers=2)
    paths = [Path("tests/a.txt"), Path("tests/b.txt")]
    for path in paths:
        path.touch()
    folder, _ = invoke(capsys, "--profile", "check", "--scale", "2.5")
    homes = set()
    for path in paths:
        values = json.loads(path.read_text())
        assert values[len(keys):] == ["offscreen", "software", "1", "1", "2.5", "value"]
        env = dict(zip(keys, values))
        home = Path(env["HOME"])
        homes.add(home)
        assert home == Path(env.pop("HOMEDRIVE") + env.pop("HOMEPATH"))
        assert all(Path(value).resolve().is_relative_to(folder) for value in env.values())
    assert len(homes) == 2


def test_retry_only_listed_files(repo, capsys):
    repo("import sys,pathlib; p=pathlib.Path(sys.argv[1]); "
         "first=not p.read_text(); p.write_text(p.read_text()+'x'); "
         "print('# fail 1' if first else '# pass 1'); sys.exit(first)", PER_FILE)
    a, b = Path("tests/a.txt"), Path("tests/b.txt")
    a.touch()
    b.touch()
    Path("tests/flaky.toml").write_text(
        '[flaky."tests/a.txt"]\nreason = "intermittent"\nsince = 2025-01-01\n')
    _, lane = invoke(capsys, "--lane", "example", "--only", "*/a.txt", expected=3,
                     console=["tests/a.txt", "retry"])
    assert lane["selected"] == ["tests/a.txt"]
    assert lane["retried"] == ["tests/a.txt"]
    assert lane["passed"] == 1 and not lane["failed"]
    assert a.read_text() == "xx" and not b.read_text()
    a.write_text("")
    _, lane = invoke(capsys, expected=1)
    assert lane["retried"] == ["tests/a.txt"]
    assert lane["failed"] == 1
    assert lane["failures"][0]["file"] == "tests/b.txt"
    assert b.read_text() == "x"


def test_timeout_kills_descendants(repo, capsys, monkeypatch):
    grandchild = ("import os,pathlib,threading; "
                  "pathlib.Path('pid').write_text(str(os.getpid())); "
                  "os.rename('pid','ready'); threading.Event().wait()")
    repo("import subprocess,sys,os,pathlib; "
         "pathlib.Path('parent').write_text(str(os.getpid())); "
         f"subprocess.run([sys.executable,'-c',{grandchild!r}])", PER_FILE)
    Path("tests/timeout.txt").touch()
    run = gate_proc.run

    def on_ready(*args):
        result = run(*args, clock=lambda: 61 if Path("ready").exists() else 0)
        # Writing the report can hide a race between job termination and process teardown.
        for path in ("parent", "ready"):
            assert not gate_proc.alive(int(Path(path).read_text()))
        return result

    monkeypatch.setattr(gate_proc, "run", on_ready)
    _, lane = invoke(capsys, expected=1)
    assert lane["failures"][0]["reason"] == "timeout"
    assert lane["failures"][0]["file"] == "tests/timeout.txt"


@pytest.mark.skipif(os.name != "nt", reason="Windows process handles")
def test_unsignalled_process_fails_lane(repo, capsys, monkeypatch):
    repo("pass")
    wait = gate_proc.wait

    def unsignalled(handle, milliseconds):
        if not milliseconds:
            return wait(handle, 0)
        assert milliseconds == 5000
        return 258

    monkeypatch.setattr(gate_proc, "wait", unsignalled)
    invoke(capsys, expected=1, console=["PID ", "did not signal exit within 5 seconds"])


def test_memory_limit(repo, capsys):
    if os.name != "nt" and not hasattr(gate_proc.resource, "RLIMIT_AS"):
        pytest.skip("no address-space limit")
    repo("bytearray(256 << 20)", PER_FILE)
    Path("tests/large.txt").touch()
    _, lane = invoke(capsys, expected=1)
    assert lane["failures"][0]["reason"] == "memory cap"
    assert lane["failures"][0]["file"] == "tests/large.txt"


def test_budget_serializes_runs_and_reclaims_dead_owner(repo, capsys, monkeypatch):
    repo("from pathlib import Path; assert not Path('busy').exists()")
    manifest = Path("tests/lanes.toml")
    manifest.write_text(manifest.read_text().replace("worker_budget = 2", "worker_budget = 1"))
    script = f"""
import os, sys
from pathlib import Path
sys.path.insert(0, {str(Path(gate_proc.__file__).parent)!r})
import gate
run_lane = gate.run_lane
def hold(*args):
    assert run_lane(*args)['exit_code'] == 0
    Path('busy').touch()
    print('claimed', flush=True)
    input()
    Path('busy').unlink()
    os._exit(0)
gate.run_lane = hold
gate.main(['run', '--profile', 'check', '--runs', 'runs', '--slots', 'slots'])
"""
    with subprocess.Popen([sys.executable, "-c", script], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True) as first:
        assert first.stdout.readline().startswith("Running example")
        assert first.stdout.readline().strip() == "claimed"
        slots = gate_proc.slots

        def release(_):
            assert Path("busy").exists()
            first.communicate("\n")
            assert first.returncode == 0

        monkeypatch.setattr(gate_proc, "slots", lambda *args: slots(*args, sleep=release))
        invoke(capsys, "--profile", "check", "--slots", "slots")
        assert first.returncode == 0
        assert not list(Path("slots").glob("slot-*"))
        gate.prune(Path("runs"), 0, 0, now=lambda: 10**10)
        assert not list(Path("runs").iterdir())


def test_claim_takes_all_slots_or_none(tmp_path):
    def blocked(_):
        assert len(list(tmp_path.glob("slot-*"))) == 1
        raise InterruptedError

    with gate_proc.slots(tmp_path, 2, 1, "first"):
        second = gate_proc.slots(tmp_path, 2, 2, "second", sleep=blocked)
        with pytest.raises(InterruptedError), second:
            pytest.fail("second claim should have waited")
    with gate_proc.slots(tmp_path, 2, 2, "second"):
        assert len(list(tmp_path.glob("slot-*"))) == 2


def test_prune_preserves_live_recent_and_unrelated_folders(tmp_path):
    folders = []
    for i in range(5):
        folder = tmp_path / f"20250101T000000-{i:08x}"
        folder.mkdir()
        end = datetime.fromtimestamp(i * 86400, UTC)
        report = {"run_id": folder.name, "end": end.isoformat()}
        (folder / "gate.json").write_text(json.dumps(report))
        folders.append(folder)
    (folders[0] / "run.lock").write_text(str(os.getpid()))
    other = tmp_path / "unrelated"
    other.mkdir()
    gate.prune(tmp_path, 1, 2, now=lambda: 5 * 86400)
    assert set(tmp_path.iterdir()) == {other, folders[0], folders[3], folders[4]}
    gate.prune(tmp_path, 1, 0, now=lambda: 5 * 86400)
    assert set(tmp_path.iterdir()) == {other, folders[0], folders[4]}
