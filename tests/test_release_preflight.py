"""Use saved release lists to check that uploads can target only one existing draft. These tests
run offline without gh.
"""
from __future__ import annotations

import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location(
        "release_preflight", _ROOT / "scripts" / "release_preflight.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


PF = _load()
TAG = "v2.0.1"


def _release(tag=TAG, draft: object = True, assets=()):
    return {"tag_name": tag, "draft": draft,
            "assets": [{"name": n} for n in assets]}


def _run(releases, *args, tag=TAG):
    return PF.main([tag, *args], stdin_text=json.dumps(releases))


def test_single_draft_release_passes():
    assert _run([_release()]) == 0


def test_published_release_is_rejected():
    """A rerun after publication must leave the release untouched."""
    assert _run([_release(draft=False)]) == 1


def test_missing_release_is_rejected():
    assert _run([_release(tag="v2.0.0", draft=False)]) == 1
    assert _run([]) == 1


def test_two_drafts_same_tag_are_rejected():
    """GitHub allows several drafts with the same pending tag. An upload could reach the wrong one.
    """
    assert _run([_release(), _release()]) == 1


def test_draft_flag_must_be_literal_true():
    assert _run([_release(draft=None)]) == 1
    assert _run([_release(draft="true")]) == 1


def test_malformed_tag_is_rejected():
    assert _run([_release(tag="master")], tag="master") == 1
    assert _run([_release(tag="v2.0.1; rm -rf /")], tag="v2.0.1; rm -rf /") == 1


def test_trailing_newline_tag_is_rejected():
    """A dollar anchor alone can match before the final newline. The entire tag has to match."""
    assert _run([_release(tag="v2.0.1\n")], tag="v2.0.1\n") == 1
    assert _run([_release(tag=" v2.0.1")], tag=" v2.0.1") == 1
    assert PF.main(["--list-expected", "v2.0.1\n"]) == 1


def test_valid_tag_shapes_pass():
    assert PF.main(["--list-expected", "v2.0.1"]) == 0
    assert PF.main(["--list-expected", "v2.1.0-beta.2"]) == 0


def test_bad_json_is_rejected():
    assert PF.main([TAG], stdin_text="not json") == 1
    assert PF.main([TAG], stdin_text='{"tag_name": "v2.0.1"}') == 1  # object, not a list


def test_slurped_page_arrays_are_flattened():
    """With --paginate --slurp each page is a separate array. A published match can appear on a
    later page.
    """
    assert PF.main([TAG], stdin_text=json.dumps([[_release(tag="v2.0.0", draft=False)],
                                                 [_release()]])) == 0
    assert PF.main([TAG], stdin_text=json.dumps([[_release(tag="v2.0.0", draft=False)],
                                                 [_release(draft=False)]])) == 1


FIVE = [
    f"cyber-controller-{TAG}-windows-x64.exe",
    f"cyber-controller-{TAG}-windows-x64-setup.exe",
    f"cyber-controller-{TAG}-linux-x64",
    f"cyber-controller-{TAG}-linux-arm64",
    f"cyber-controller-{TAG}-macos-arm64",
]


def test_expected_binaries_match_workflow_names():
    assert PF.expected_binaries(TAG) == FIVE


def test_require_assets_passes_with_all_five():
    assert _run([_release(assets=FIVE)], "--require-assets") == 0


def test_require_assets_fails_on_any_missing_binary():
    for i in range(len(FIVE)):
        short = FIVE[:i] + FIVE[i + 1:]
        assert _run([_release(assets=short)], "--require-assets") == 1, f"missing {FIVE[i]} passed"


def test_require_checksums_needs_sha256sums():
    assert _run([_release(assets=FIVE)], "--require-assets", "--require-checksums") == 1
    assert _run([_release(assets=FIVE + ["SHA256SUMS.txt"])],
                "--require-assets", "--require-checksums") == 0


def test_extra_assets_do_not_break_validation():
    assert _run([_release(assets=FIVE + ["SHA256SUMS.txt", "notes.txt"])],
                "--require-assets", "--require-checksums") == 0


def test_assets_never_required_of_a_published_release():
    """A complete set of assets does not make a published release writable."""
    assert _run([_release(draft=False, assets=FIVE + ["SHA256SUMS.txt"])],
                "--require-assets", "--require-checksums") == 1


def test_list_expected_prints_five_names(capsys):
    assert PF.main(["--list-expected", TAG]) == 0
    assert capsys.readouterr().out.split() == FIVE


@pytest.mark.parametrize("installer", [True, False])
def test_optional_installer_lists_only_present_binaries_on_one_draft(capsys, installer):
    expected = FIVE if installer else [n for n in FIVE if not n.endswith("-setup.exe")]
    assets = [*expected, "notes.txt", "SHA256SUMS.txt", "other-setup.exe"]
    args = ["--list-attached", "--allow-missing-installer", "--require-checksums"]
    assert _run([[_release(assets=assets)]], *args) == 0
    assert capsys.readouterr().out.splitlines() == expected
    for required in [*expected, "SHA256SUMS.txt"]:
        if not required.endswith("-setup.exe"):
            assert _run([_release(assets=set(assets) - {required})], *args) == 1
    assert _run([_release(draft=False, assets=assets)], *args) == 1
    assert _run([_release(assets=assets)] * 2, *args) == 1
    assert capsys.readouterr().out == ""
    assert _run([_release(assets=assets)], "--list-attached") == (0 if installer else 1)


def test_list_expected_rejects_bad_tag():
    assert PF.main(["--list-expected", "junk"]) == 1


def _source(tmp_path, version):
    path = tmp_path / "version.py"
    path.write_text(f'"""The version."""\n\n__version__ = "{version}"\n', encoding="utf-8")
    return str(path)


def test_a_tag_that_is_the_source_version_passes(tmp_path):
    mod = _load()
    assert mod.check_source("v2.1.0-beta.1", _source(tmp_path, "2.1.0-beta.1")) == 0


@pytest.mark.parametrize("tag, version", [
    ("v2.0.1", "2.1.0-beta.1"), ("v2.1.0", "2.1.0-beta.1"), ("v2.1.0-beta.1", "2.1.0"),
    ("v2.1.0-beta.2", "2.1.0-beta.1"), ("2.1.0-beta.1", "2.1.0-beta.1"),
])
def test_a_tag_that_is_not_the_source_version_fails(tmp_path, tag, version):
    mod = _load()
    out = io.StringIO()
    assert mod.check_source(tag, _source(tmp_path, version), out=out) == 1
    assert tag in out.getvalue() and version in out.getvalue()


def test_a_source_with_no_version_fails(tmp_path):
    mod = _load()
    path = tmp_path / "version.py"
    path.write_text("nothing here\n", encoding="utf-8")
    assert mod.check_source("v2.1.0", str(path), out=io.StringIO()) == 1
    assert mod.check_source("v2.1.0", str(tmp_path / "absent.py"), out=io.StringIO()) == 1


def test_the_command_line_checks_the_source_before_it_reads_the_releases(tmp_path, monkeypatch):
    mod = _load()
    monkeypatch.setattr(sys, "stdin", io.StringIO("this is not read"))
    code = mod.main(["v2.0.1", "--source-version", _source(tmp_path, "2.1.0-beta.1")])
    assert code == 1


def test_the_real_source_and_its_own_tag_agree():
    mod = _load()
    from src.version import release_tag
    root = Path(__file__).resolve().parent.parent
    assert mod.check_source(release_tag(), str(root / "src" / "version.py")) == 0

