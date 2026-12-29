import os
from pathlib import Path

import pytest
import yaml

from tests.hosted_shard import hosted_files, main, shard

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("count", [1, 4, 7])
def test_shards_follow_host_names_and_top_level_prefix_exclusion(tmp_path, count):
    tests = tmp_path / "tests"
    nested = tests / "nested"
    nested.mkdir(parents=True)
    marker = "qa" + "pp"
    for path in (tests / "test_gui.py", tests / "TeSt_skip.py",
                 nested / "test_gui.py", tests / "thing_test.py"):
        path.write_text(marker, encoding="utf-8")
    for name in ("conftest.py", "hosted_shard.py", "test_logic.py", "test_both_test.py",
                 "test_other.py", "test_more.py", "last_test.py", "Test_Mixed.py",
                 "mixed_TeSt.py", "test_extension.PY", "test_text.txt"):
        (tests / name).touch()
    (tests / "test_directory.py").mkdir()

    expected = [
        "tests/last_test.py",
        "tests/nested/test_gui.py",
        "tests/test_both_test.py",
        "tests/test_logic.py",
        "tests/test_more.py",
        "tests/test_other.py",
        "tests/thing_test.py",
    ]
    if os.name == "nt":
        expected.extend(["tests/Test_Mixed.py", "tests/mixed_TeSt.py"])
    _check_shards(tmp_path, sorted(expected), count)


@pytest.fixture(scope="module")
def expected_files():
    tests = ROOT / "tests"
    candidates = set(tests.rglob("test_*.py")) | set(tests.rglob("*_test.py"))
    files = {p for p in candidates if p.name.endswith(".py") and p.is_file()}
    excluded = {
        path for path in tests.glob("test_*.py")
        if path in files and "qa" + "pp" in path.read_text(encoding="utf-8", errors="ignore")
    }
    return sorted(p.relative_to(ROOT).as_posix() for p in files - excluded)


@pytest.mark.parametrize("count", [1, 4, 7])
def test_shards_cover_each_hosted_file_once(count, expected_files):
    assert "tests/test_hosted_shard.py" in expected_files
    _check_shards(ROOT, expected_files, count)


def _check_shards(root, expected, count):
    files = hosted_files(root)
    assert files == expected
    shards = [shard(files, index, count) for index in range(1, count + 1)]
    seen = set()
    for offset, paths in enumerate(shards):
        assert paths
        assert paths == expected[offset::count]
        assert seen.isdisjoint(paths)
        seen.update(paths)
    assert seen == set(expected)
    sizes = [len(paths) for paths in shards]
    assert max(sizes) - min(sizes) <= 1


def test_shard_takes_every_nth_name_in_sorted_order():
    assert shard(["d", "b", "e", "a", "c"], 2, 3) == ["b", "e"]


def test_main_keeps_the_summary_out_of_the_file_list(capsys, expected_files):
    expected = expected_files[1::4]
    assert main(["2", "4"]) == 0
    output = capsys.readouterr()
    assert output.out.splitlines() == expected
    assert output.err == f"shard 2 of 4: {len(expected)} of {len(expected_files)} test files\n"


@pytest.mark.parametrize("args", [["0", "4"], ["5", "4"], ["1", "0"]])
def test_invalid_shard(args, capsys):
    assert main(args) == 2
    assert not capsys.readouterr().out


def test_empty_shard_fails(capsys, expected_files):
    count = len(expected_files) + 1
    assert main([str(count), str(count)]) == 1
    assert not capsys.readouterr().out


@pytest.fixture
def job():
    workflow = ROOT / ".github" / "workflows" / "tests.yml"
    return yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]["pytest"]


@pytest.mark.parametrize("change", ["exclude", "skip job", "skip step", "skip report"])
def test_workflow_rejects_missing_runs_and_reports(job, change):
    if change == "exclude":
        job["strategy"]["matrix"]["exclude"] = [{"shard": 2}]
    elif change == "skip job":
        job["if"] = False
    elif change == "skip step":
        step = next(s for s in job["steps"] if "python -m pytest" in s.get("run", ""))
        step["if"] = "matrix.shard != 2"
    else:
        step = next(s for s in job["steps"] if "upload-artifact" in s.get("uses", ""))
        step["if"] = "success()"
    with pytest.raises(AssertionError):
        _check_workflow(job)


def test_workflow_runs_and_reports_every_shard(job):
    _check_workflow(job)


def _check_workflow(job):
    assert "if" not in job
    assert "exclude" not in job["strategy"]["matrix"]
    matrix = job["strategy"]["matrix"]["shard"]
    assert matrix == [1, 2, 3, 4]
    assert job["strategy"]["fail-fast"] is False
    assert "continue-on-error" not in job
    assert all("continue-on-error" not in step for step in job["steps"])
    assert 0 < job["timeout-minutes"] <= 120

    (run,) = (step for step in job["steps"] if "hosted_shard.py" in step.get("run", ""))
    assert "if" not in run
    assert job["name"] == "pytest (${{ matrix.shard }} of 4)"
    assert run["shell"] == "bash"
    selector, pytest_command = run["run"].strip().splitlines()
    index = "${{ matrix.shard }}"
    assert selector == f"python tests/hosted_shard.py {index} {len(matrix)} > shard-files.txt"
    assert pytest_command == "python -m pytest -rf --tb=short --junit-xml=pytest-report.xml @shard-files.txt"
    (report,) = (step for step in job["steps"] if step.get("uses", "").startswith("actions/upload-artifact@"))
    assert report.get("if") == "always()"
    assert report["with"]["name"] == f"pytest-report-{index}"
