"""scripts/check_built_resources.py: it reads the resources the source asks for, passes a build
that holds them all, and fails a build with one missing."""
from __future__ import annotations

import importlib.util
import json
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location(
        "check_built_resources", ROOT / "scripts" / "check_built_resources.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


checker = _load()

SOURCE = '''
from src.core.resources import resource_path
from src.core import resources

_PARTS = ("src", "config", "catalog.json")
TABLE = resource_path("src", "config", "table.tsv")
PAGES = resources.resource_path("src", "web", "pages")


def catalog():
    return resource_path(*_PARTS)


def switch():
    return resource_path("deadmans-switch")


def icon(name):
    return resource_path("art", "icons", f"{name}.svg")


def packs():
    return resource_path("src", "config", "tools")
'''


@pytest.fixture
def tree(tmp_path):
    """A small source tree and a built folder that holds everything it asks for."""
    source, built = tmp_path / "repo", tmp_path / "dist" / "App"
    files = {
        "src/reader.py": SOURCE,
        "src/config/table.tsv": "a\tb\n",
        "src/config/catalog.json": "{}",
        "src/web/pages/index.html": "<p>one</p>",
        "src/web/pages/sub/deep.html": "<p>two</p>",
        "src/web/pages/__pycache__/x.pyc": "skipped",
        "art/icons/one.svg": "<svg/>",
        "art/icons/two.svg": "<svg></svg>",
        "src/config/tools/a-win.manifest.json": json.dumps({"name": "a-win",
                                                            "platform": "windows"}),
        "src/config/tools/a-win.pack": "windows programs",
        "src/config/tools/b-linux.manifest.json": json.dumps({"name": "b-linux",
                                                              "platform": "linux"}),
        "src/config/tools/b-linux.pack": "linux programs",
        "deadmans-switch/host/provision.py": "print(1)\n",
        "deadmans-switch/firmware/partitions/four.csv": "x\n",
        "deadmans-switch/firmware/bootgate/Gate.cpp": "not shipped",
    }
    for name, text in files.items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    inner = built / "_internal"
    for name in files:
        if (name.startswith("src/reader") or "__pycache__" in name or "bootgate" in name
                or "b-linux" in name):
            continue
        target = inner / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, target)
    return source, built


@pytest.fixture(autouse=True)
def built_for_windows(monkeypatch):
    monkeypatch.setattr(checker, "THIS_SYSTEM", "windows")


def test_the_calls_are_read_out_of_the_source(tree):
    source, _built = tree

    asked, unreadable = checker.wanted(source)

    assert unreadable == []
    assert sorted(asked) == [("art", "icons"), ("deadmans-switch",),
                             ("src", "config", "catalog.json"), ("src", "config", "table.tsv"),
                             ("src", "config", "tools"), ("src", "web", "pages")]
    assert asked[("art", "icons")] == ["src/reader.py:19"]
    assert asked[("src", "config", "catalog.json")] == ["src/reader.py:11"]


def test_a_build_with_everything_passes(tree):
    report = checker.check(*tree)

    assert report["ok"] is True and report["missing"] == [] and report["different"] == []
    assert report["resources"] == 6 and report["files_checked"] == 10, report
    assert report["bundle_root"].endswith("_internal")


@pytest.mark.parametrize("gone", [
    "src/config/table.tsv", "src/config/catalog.json", "src/web/pages/sub/deep.html",
    "deadmans-switch/host/provision.py", "deadmans-switch/firmware/partitions/four.csv",
    "art/icons/two.svg", "src/config/tools/a-win.pack", "src/config/tools/a-win.manifest.json"])
def test_a_build_with_one_file_missing_fails_and_names_it(tree, gone, capsys):
    source, built = tree
    (built / "_internal" / gone).unlink()

    code = checker.main(["--source", str(source), "--bundle", str(built)])

    assert code == 1
    said = capsys.readouterr().out
    assert f"RESOURCE CHECK FAIL: {gone} is not in the build" in said and "src/reader.py:" in said


@pytest.mark.parametrize("text, size", [('{"cut": true}', 13), ("[]", 2)])
def test_a_file_with_other_bytes_fails_even_at_the_same_size(tree, text, size, capsys):
    source, built = tree
    (built / "_internal" / "src/config/catalog.json").write_text(text, encoding="utf-8")

    assert checker.main(["--source", str(source), "--bundle", str(built)]) == 1
    assert checker.check(source, built)["different"] == [
        {"file": "src/config/catalog.json", "source": 2, "built": size}]
    assert "src/config/catalog.json is not the source's file" in capsys.readouterr().out


@pytest.mark.parametrize("call", [
    "resource_path(name)", "resource_path('src', name, 'x.json')", "resource_path(*parts)",
    "resource_path('src', *parts)", "resource_path('src', 'config', name=name)", "resource_path()"])
def test_a_call_that_cannot_be_read_fails(tree, call):
    source, built = tree
    (source / "src" / "dynamic.py").write_text(
        "from src.core.resources import resource_path\n\n\ndef find(name, parts):\n"
        f"    return {call}\n", encoding="utf-8")

    report = checker.check(source, built)

    assert report["ok"] is False and report["unreadable_calls"] == ["src/dynamic.py:5"]


def test_a_resource_the_source_does_not_have_is_noted_and_does_not_fail(tree, capsys):
    source, built = tree
    shutil.rmtree(source / "deadmans-switch")

    assert checker.main(["--source", str(source), "--bundle", str(built)]) == 0
    assert "note: deadmans-switch/host is not in this source tree" in capsys.readouterr().out


def test_a_folder_the_source_has_only_empty_counts_as_absent(tree):
    source, built = tree
    shutil.rmtree(source / "deadmans-switch")
    (source / "deadmans-switch").mkdir()

    report = checker.check(source, built)

    assert report["ok"] is True
    assert [item["resource"] for item in report["absent_in_source"]] == [
        "deadmans-switch/host", "deadmans-switch/firmware/partitions"]


def test_strict_fails_a_resource_the_source_does_not_have(tree, capsys):
    source, built = tree
    assert checker.main(["--source", str(source), "--bundle", str(built), "--strict"]) == 0
    shutil.rmtree(source / "deadmans-switch")

    assert checker.main(["--source", str(source), "--bundle", str(built), "--strict"]) == 1
    said = capsys.readouterr().out
    assert "RESOURCE CHECK FAIL: deadmans-switch/host is not in this source tree" in said
    assert "NOT all present" in said


def test_a_tool_pack_belongs_only_in_a_build_for_its_own_system(tree, capsys):
    source, built = tree

    report = checker.check(source, built, system="linux")

    assert report["ok"] is False
    assert sorted(item["file"] for item in report["missing"]) == [
        "src/config/tools/b-linux.manifest.json", "src/config/tools/b-linux.pack"]
    assert report["unwanted"] == [
        {"file": "src/config/tools/a-win.manifest.json", "made_for": "windows"},
        {"file": "src/config/tools/a-win.pack", "made_for": "windows"}]
    assert checker.check(source, built, system="macos")["missing"] == []

    assert checker.main(["--source", str(source), "--bundle", str(built), "--system", "macos"]) == 1
    assert ("src/config/tools/a-win.pack is in the build and is for windows, not macos"
            in capsys.readouterr().out)


def test_a_folder_built_without_an_inner_folder_is_checked_at_its_top(tree):
    source, built = tree
    flat = built.parent / "Flat"
    shutil.copytree(built / "_internal", flat)

    assert checker.check(source, flat)["ok"] is True


def test_a_bundle_that_is_not_a_folder_fails(tree, capsys):
    source, built = tree
    assert checker.main(["--source", str(source), "--bundle", str(built / "absent")]) == 1
    assert "is not a folder" in capsys.readouterr().out


def test_every_call_in_the_real_source_can_be_read():
    asked, unreadable = checker.wanted(ROOT)

    assert unreadable == [], "write the call with string arguments, or list it in PARTIAL"
    for known in [("src", "config", "profiles"), ("src", "ui", "web", "templates"),
                  ("src", "ui", "web", "static"), ("src", "core", "default_macros"),
                  ("src", "config", "os_catalog.json"), ("src", "config", "oui_table.tsv.gz"),
                  ("assets", "icons")]:
        assert known in asked, known
    absent = [parts for parts in asked if not ROOT.joinpath(*parts).exists()]
    assert absent in ([], [("deadmans-switch",)]), \
        "a resource_path call names something the source tree does not have"
