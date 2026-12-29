from pathlib import Path

import pytest
import yaml

from tests.hosted_shard import hosted_files, main, shard

ROOT = Path(__file__).resolve().parents[1]


def test_exclusion_only_applies_to_top_level_test_prefix(tmp_path):
    tests = tmp_path / "tests"
    nested = tests / "nested"
    nested.mkdir(parents=True)
    marker = "qa" + "pp"
    for path in (tests / "test_gui.py", nested / "test_gui.py", tests / "thing_test.py"):
        path.write_text(marker, encoding="utf-8")
    for name in ("conftest.py", "hosted_shard.py", "test_logic.py", "test_both_test.py"):
        (tests / name).touch()

    assert hosted_files(tmp_path) == [
        "tests/nested/test_gui.py",
        "tests/test_both_test.py",
        "tests/test_logic.py",
        "tests/thing_test.py",
    ]


@pytest.mark.parametrize("count", [1, 4, 7])
def test_shards_cover_each_hosted_file_once(count):
    files = hosted_files(ROOT)
    assert "tests/test_hosted_shard.py" in files
    shards = [shard(files, index, count) for index in range(1, count + 1)]
    seen = set()
    for paths in shards:
        assert paths
        assert seen.isdisjoint(paths)
        seen.update(paths)
    assert seen == set(files)
    sizes = [len(paths) for paths in shards]
    assert max(sizes) - min(sizes) <= 1


def test_shard_takes_every_nth_name_in_sorted_order():
    assert shard(["d", "b", "e", "a", "c"], 2, 3) == ["b", "e"]


def test_main_keeps_the_summary_out_of_the_file_list(capsys):
    files = hosted_files(ROOT)
    expected = shard(files, 2, 4)
    assert main(["2", "4"]) == 0
    output = capsys.readouterr()
    assert output.out.splitlines() == expected
    assert output.err == f"shard 2 of 4: {len(expected)} of {len(files)} test files\n"


@pytest.mark.parametrize("args", [["0", "4"], ["5", "4"], ["1", "0"]])
def test_invalid_shard(args, capsys):
    assert main(args) == 2
    assert not capsys.readouterr().out


def test_empty_shard_fails(capsys):
    count = len(hosted_files(ROOT)) + 1
    assert main([str(count), str(count)]) == 1
    assert not capsys.readouterr().out


def test_workflow_runs_and_reports_every_shard():
    workflow = ROOT / ".github" / "workflows" / "tests.yml"
    job = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]["pytest"]
    matrix = job["strategy"]["matrix"]["shard"]
    assert matrix == [1, 2, 3, 4]
    assert job["strategy"]["fail-fast"] is False
    assert "continue-on-error" not in job
    assert all("continue-on-error" not in step for step in job["steps"])
    assert 0 < job["timeout-minutes"] <= 120

    (run,) = (step for step in job["steps"] if "hosted_shard.py" in step.get("run", ""))
    assert job["name"] == "pytest (${{ matrix.shard }} of 4)"
    assert run["shell"] == "bash"
    selector, pytest_command = run["run"].strip().splitlines()
    index = "${{ matrix.shard }}"
    assert selector == f"python tests/hosted_shard.py {index} {len(matrix)} > shard-files.txt"
    assert pytest_command == "python -m pytest -rf --tb=short --junit-xml=pytest-report.xml @shard-files.txt"
    (report,) = (step for step in job["steps"] if step.get("uses", "").startswith("actions/upload-artifact@"))
    assert report["with"]["name"] == f"pytest-report-{index}"
