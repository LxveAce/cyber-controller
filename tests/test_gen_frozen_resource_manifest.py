"""The frozen resource inventory must match the pinned commit, including any optional submodule
files the build would bundle. Each test uses a local Git repository.
"""
import hashlib
import importlib.util
import json
import os
import platform
import subprocess
from pathlib import Path

import pytest

import build
from scripts import gen_frozen_resource_manifest as G


def _load(name):
    here = Path(__file__).resolve().parent
    for cand in (here.parent / "scripts" / f"{name}.py", here / f"{name}.py"):
        if cand.is_file():
            spec = importlib.util.spec_from_file_location(name, cand)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    raise FileNotFoundError(f"{name}.py not found under scripts/ or beside the test")


_ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull}

REQUIRED_RESOURCES = {
    "LICENSE": b"Licence\n",
    "CREDITS.md": b"# Credits\n",
    "DISCLAIMER.md": b"# Disclaimer\n",
    "docs/HOWTO.md": b"# how\n",
    "docs/USER_GUIDE.md": b"# User guide\n",
    "docs/WORKSPACE_GUIDE.md": b"# Workspace guide\n",
    "docs/RECON.md": b"# Recon\n",
    "src/config/os_catalog.json": b"{}\n",
    "src/config/reference_tools.json": b"{}\n",
    "src/config/oui_table.tsv.gz": b"\x1f\x8b\x00OUI\n",
    "src/config/oui_table.SOURCE.md": b"# OUI source\n",
    "src/config/ble_company_ids.tsv.gz": b"\x1f\x8b\x00BLE\n",
    "src/config/ble_company_ids.SOURCE.md": b"# Bluetooth source\n",
    "data/recon/device_catalog.json": b'{"devices": []}\n',
    "data/recon/device_catalog.schema.json": b'{"type": "object"}\n',
    "data/recon/PROVENANCE.md": b"# Catalog provenance\n",
}


SEED = {
    **REQUIRED_RESOURCES,
    "src/ui/web/templates/reform.html": b"<html>reform</html>\n",
    "src/ui/web/static/reform.js": b"console.log(1)\n",
    "src/ui/web/static/map_outline.js": b"// outline\n",
    "src/config/maps/world_110m.geojson": b'{"type":"FeatureCollection"}\n',
    "src/config/profiles/lxveos.json": b'{"name":"lxveos"}\n',
    "src/core/default_macros/cc_marauder_ap_scan.json": b"{}\n",
    "src/config/tools/aircrack.pack": b"\x00OPAQUE\x01",
    "src/ui/qtshell/theme/cyber_dark.qss": b".x{}\n",
    "src/ui/qtshell/theme/__init__.py": b"# code, not data\n",
}


def _git(root, *args, check=True):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, env=_ENV,
                          check=check)


def _seed(root, files):
    for rel, body in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(body)


def _repo(tmp_path, files=None):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _seed(repo, SEED if files is None else files)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "seed")
    commit = _git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    return repo, commit


def _run(repo, commit, tmp_path, tree=None):
    out = tmp_path / "m.json"
    argv = ["--source-root", str(repo), "--commit", commit, "--out", str(out)]
    if tree is not None:
        argv += ["--tree", tree]
    rc = G.main(argv)
    return rc, (json.loads(out.read_text()) if out.exists() else None)


def test_valid_commit_bound_manifest(tmp_path):
    repo, commit = _repo(tmp_path)
    tree = _git(repo, "rev-parse", f"{commit}^{{tree}}").stdout.decode().strip()
    rc, man = _run(repo, commit, tmp_path, tree=tree)
    assert rc == 0, man
    assert man["source_identity"] == {"commit": commit, "tree": tree, "verified": True,
                                      "verified_against": "git"}
    by = {r["path"]: r for r in man["resources"]}
    assert "src/ui/web/static/map_outline.js" in by
    assert "src/ui/qtshell/theme/cyber_dark.qss" in by
    assert "src/ui/qtshell/theme/__init__.py" not in by   # code, not an --add-data data member
    assert by["src/config/tools/aircrack.pack"]["opaque"] is True
    for rel, payload in REQUIRED_RESOURCES.items():
        assert by[rel] == {
            "path": rel, "sha256": hashlib.sha256(payload).hexdigest(), "size": len(payload),
            "required": True, "opaque": False, "conditional": False,
        }
    assert man["conditional_deadmans_switch"]["status"] == "not-materialized"
    assert man["untracked_extras"] == []


@pytest.mark.parametrize("system,target", [
    ("Linux", "linux"), ("Windows", "windows"), ("Darwin", "macos"),
])
def test_archive_requires_only_the_native_tool_pairs(tmp_path, monkeypatch, system, target):
    from PyInstaller.archive.writers import CArchiveWriter

    checker = _load("verify_frozen_app_resources")
    files = {**SEED, "src/config/maps/shared.manifest.json": b"{}"}
    native = set()
    for name, os_name in (("alpha", "windows"), ("beta", "linux"), ("gamma", "macos")):
        metadata = f"src/config/tools/{name}.manifest.json"
        payload = f"src/config/tools/{name}.pack"
        files[metadata] = json.dumps({"name": name, "platform": os_name}).encode()
        files[payload] = b"fixture"
        if os_name == target:
            native.update((metadata, payload))
    repo, commit = _repo(tmp_path, files)
    monkeypatch.setattr(platform, "system", lambda: system)
    rc, manifest = _run(repo, commit, tmp_path)
    assert rc == 0
    bundled = build._tool_pack_files(repo / G.TOOL_DIR, system)
    required = {r["path"] for r in manifest["resources"]
                if r["required"] and r["path"].startswith(G.TOOL_DIR + "/")}
    assert {p.relative_to(repo).as_posix() for p in bundled} == required == native
    expected = {p for p in files if not p.startswith("src/config/tools/")} | native
    omissions = [None, *sorted(native), "src/config/maps/shared.manifest.json", "LICENSE"]
    for i, missing in enumerate(omissions):
        archive = tmp_path / f"bundle-{i}.pkg"
        entries = [(p, str(repo / p), False, "x") for p in sorted(expected) if p != missing]
        CArchiveWriter(str(archive), entries, "libpython3.12.so.1.0")
        result = checker.verify(archive, checker._load_manifest(tmp_path / "m.json"))
        assert result["errors"] == ([f"missing required resource: {missing}"] if missing else [])
    assert manifest["target_platform"] == target


def test_both_inventories_follow_the_shared_pack_choice(tmp_path, monkeypatch):
    files = dict(REQUIRED_RESOURCES)
    for name in ("first", "second"):
        files[f"{G.TOOL_DIR}/{name}.manifest.json"] = json.dumps(
            {"name": name, "platform": "linux"}).encode()
        files[f"{G.TOOL_DIR}/{name}.pack"] = b"fixture"
    repo, commit = _repo(tmp_path, files)
    monkeypatch.setattr(platform, "system", lambda: "Linux")

    def choose(manifest, target):
        assert target == "linux"
        return "second.pack" if manifest["name"] == "first" else None

    monkeypatch.setattr(G, "native_pack", choose)
    bundled = build._tool_pack_files(repo / G.TOOL_DIR, "Linux")
    inventory = G.build(repo, commit, None)
    required = {Path(r["path"]).name for r in inventory["resources"]
                if r["required"] and r["path"].startswith(G.TOOL_DIR + "/")}
    assert [p.name for p in bundled] == ["first.manifest.json", "second.pack"]
    assert required == {"first.manifest.json", "second.pack"}


@pytest.mark.parametrize("name", [None, "", "a/b", "a\\b", 1])
def test_native_name_must_be_a_basename(tmp_path, monkeypatch, name, capsys):
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    path = "src/config/tools/sample.manifest.json"
    data = json.dumps({"name": name, "platform": "linux"}).encode()
    repo, commit = _repo(tmp_path, {**REQUIRED_RESOURCES, path: data})
    assert _run(repo, commit, tmp_path) == (2, None)
    assert "invalid tool name" in capsys.readouterr().err


@pytest.mark.parametrize("platform_name", [None, "unknown"])
def test_unknown_tool_platform_cannot_exempt_a_manifest(tmp_path, platform_name):
    path = "src/config/tools/sample.manifest.json"
    data = json.dumps({"name": "sample", "platform": platform_name}).encode()
    repo, commit = _repo(tmp_path, {**SEED, path: data, "src/config/tools/sample.pack": b"test"})
    assert _run(repo, commit, tmp_path) == (2, None)


def test_native_manifest_needs_a_committed_payload(tmp_path, monkeypatch):
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    path = "src/config/tools/sample.manifest.json"
    data = b'{"name": "sample", "platform": "linux"}'
    repo, commit = _repo(tmp_path, {**SEED, path: data})
    assert build._tool_pack_files(repo / G.TOOL_DIR, "Linux") == [repo / path]
    assert _run(repo, commit, tmp_path) == (2, None)


def test_foreign_manifest_is_still_bound_to_the_commit(tmp_path, monkeypatch):
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    path = "src/config/tools/sample.manifest.json"
    data = b'{"name": "sample", "platform": "windows"}'
    repo, commit = _repo(tmp_path, {**SEED, path: data, "src/config/tools/sample.pack": b"test"})
    (repo / path).write_bytes(data + b" ")
    assert _run(repo, commit, tmp_path) == (2, None)


def test_deleted_declared_resource_fails(tmp_path):
    repo, commit = _repo(tmp_path)
    (repo / "src/ui/web/static/map_outline.js").unlink()
    rc, _ = _run(repo, commit, tmp_path)
    assert rc == 2


def test_modified_declared_resource_fails(tmp_path):
    repo, commit = _repo(tmp_path)
    (repo / "docs/HOWTO.md").write_bytes(b"# how CHANGED\n")
    rc, _ = _run(repo, commit, tmp_path)
    assert rc == 2


def test_unrelated_tree_rejected(tmp_path):
    repo, commit = _repo(tmp_path)
    rc, _ = _run(repo, commit, tmp_path, tree="0" * 40)
    assert rc == 2


def test_mutable_or_short_commit_rejected(tmp_path):
    repo, commit = _repo(tmp_path)
    for ref in ("HEAD", "master", commit[:12]):
        out = tmp_path / f"m_{ref[:6]}.json"
        rc = G.main(["--source-root", str(repo), "--commit", ref, "--out", str(out)])
        assert rc == 2, ref
        assert not out.exists()


def test_untracked_extra_under_declared_dir_fails(tmp_path):
    repo, commit = _repo(tmp_path)
    (repo / "src/ui/web/static/sneaky.js").write_bytes(b"// not committed\n")
    rc, _ = _run(repo, commit, tmp_path)
    assert rc == 2


def test_untracked_theme_qss_is_extra(tmp_path):
    # Theme files come from DECLARED_GLOBS, so checking whole directories alone would miss extras.
    repo, commit = _repo(tmp_path)
    (repo / "src/ui/qtshell/theme/extra_theme.qss").write_bytes(b".y{}\n")
    rc, _ = _run(repo, commit, tmp_path)
    assert rc == 2


def test_git_error_is_finite_diagnostic(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    out = tmp_path / "m.json"
    rc = G.main(["--source-root", str(plain), "--commit", "a" * 40, "--out", str(out)])
    assert rc == 2


def _repo_with_dms(tmp_path):
    sub = tmp_path / "dms"
    sub.mkdir()
    _git(sub, "init", "-q")
    _seed(sub, {"host/provision.py": b"# host\n", "firmware/partitions/guardian.csv": b"a,b\n"})
    _git(sub, "add", "-A")
    _git(sub, "commit", "-q", "-m", "dms")
    repo, _ = _repo(tmp_path)
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", str(sub), "deadmans-switch")
    _git(repo, "commit", "-q", "-m", "add dms")
    commit = _git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    return repo, commit


def test_conditional_dms_rows_land_in_resources(tmp_path):
    # Each bundled submodule file needs its own required entry tied to the pin.
    repo, commit = _repo_with_dms(tmp_path)
    rc, man = _run(repo, commit, tmp_path)
    assert rc == 0, man
    assert man["conditional_deadmans_switch"]["status"] == "collected"
    assert man["conditional_deadmans_switch"]["file_count"] == 2
    by = {r["path"]: r for r in man["resources"]}
    for rel in ("deadmans-switch/host/provision.py",
                "deadmans-switch/firmware/partitions/guardian.csv"):
        assert rel in by and by[rel]["conditional"] is True and by[rel]["required"] is True


def test_modified_dms_file_fails(tmp_path):
    # A DMS working file that does not match the pinned blob must fail (HEAD match is not enough).
    repo, commit = _repo_with_dms(tmp_path)
    (repo / "deadmans-switch/host/provision.py").write_bytes(b"# host TAMPERED\n")
    rc, _ = _run(repo, commit, tmp_path)
    assert rc == 2


def test_checker_consumes_the_conditional_rows(tmp_path):
    from PyInstaller.archive.writers import CArchiveWriter
    V = _load("verify_frozen_app_resources")
    repo, commit = _repo_with_dms(tmp_path)
    rc, man = _run(repo, commit, tmp_path)
    assert rc == 0

    def _archive(rows, drop=()):
        entries = []
        for i, r in enumerate(rows):
            if r["path"] in drop:
                continue
            src = tmp_path / f"a_{i}.bin"
            src.write_bytes((repo / r["path"]).read_bytes())
            entries.append((r["path"], str(src), False, "x"))
        arc = tmp_path / "app.pkg"
        CArchiveWriter(str(arc), entries, "libpython3.12.so.1.0")
        return arc

    mpath = tmp_path / "man.json"
    mpath.write_text(json.dumps(man), encoding="utf-8")
    out = tmp_path / "rep.json"
    ok = _archive(man["resources"])
    assert V.main(["--archive", str(ok), "--manifest", str(mpath), "--out", str(out)]) == 0
    bad = _archive(man["resources"], drop=("deadmans-switch/host/provision.py",))
    r2 = tmp_path / "r2.json"
    rc2 = V.main(["--archive", str(bad), "--manifest", str(mpath), "--out", str(r2)])
    assert rc2 == 1
    rep = json.loads(r2.read_text())
    assert any("deadmans-switch/host/provision.py" in e for e in rep["errors"])


def test_materialized_conditional_extra_is_rejected(tmp_path):
    repo, commit = _repo_with_dms(tmp_path)
    (repo / "deadmans-switch/host/extra-note.txt").write_bytes(b"ordinary note, not pinned\n")
    rc, _ = _run(repo, commit, tmp_path)
    assert rc == 2


def test_materialized_conditional_clean_has_no_extras(tmp_path):
    repo, commit = _repo_with_dms(tmp_path)
    rc, man = _run(repo, commit, tmp_path)
    assert rc == 0, man
    assert man["untracked_extras"] == []
    assert man["conditional_deadmans_switch"]["status"] == "collected"


def test_conditional_extra_csv_under_partitions_is_rejected(tmp_path):
    repo, commit = _repo_with_dms(tmp_path)
    (repo / "deadmans-switch/firmware/partitions/rogue.csv").write_bytes(b"x,y\n1,2\n")
    rc, _ = _run(repo, commit, tmp_path)
    assert rc == 2


def test_present_but_unresolvable_conditional_files_are_extras(tmp_path):
    # Without the checkout's Git metadata, none of the remaining files can be verified against the
    # pin.
    import shutil
    repo, commit = _repo_with_dms(tmp_path)
    dotgit = repo / "deadmans-switch" / ".git"
    shutil.rmtree(dotgit) if dotgit.is_dir() else dotgit.unlink()
    rc, _ = _run(repo, commit, tmp_path)
    assert rc == 2


def test_absent_optional_checkout_stays_not_materialized(tmp_path):
    import shutil
    repo, commit = _repo_with_dms(tmp_path)
    shutil.rmtree(repo / "deadmans-switch")
    rc, man = _run(repo, commit, tmp_path)
    assert rc == 0, man
    assert man["conditional_deadmans_switch"]["status"] == "not-materialized"
    assert man["untracked_extras"] == []
    assert not any(r.get("conditional") for r in man["resources"])


def test_no_gitlink_present_conditional_data_is_rejected(tmp_path):
    # build.py bundles files from these directories whenever they exist, even without a gitlink.
    # Those files still need a provenance check.
    files = dict(SEED)
    files["deadmans-switch/host/note.txt"] = b"ordinary note, no submodule\n"
    files["deadmans-switch/firmware/partitions/table.csv"] = b"a,b\n1,2\n"
    repo, commit = _repo(tmp_path, files)
    rc, _ = _run(repo, commit, tmp_path)
    assert rc == 2


def test_no_gitlink_absent_conditional_data_is_clean(tmp_path):
    repo, commit = _repo(tmp_path)
    rc, man = _run(repo, commit, tmp_path)
    assert rc == 0, man
    assert man["conditional_deadmans_switch"]["status"] == "not-materialized"
    assert man["untracked_extras"] == []
    assert not any(r.get("conditional") for r in man["resources"])


def _binding_failure(capsys):
    diagnostic = json.loads(capsys.readouterr().err)
    assert diagnostic["error"] == "source-binding failure"
    return json.loads(diagnostic["detail"])


@pytest.mark.parametrize("resource", tuple(REQUIRED_RESOURCES))
def test_required_resource_must_be_committed(tmp_path, capsys, resource):
    files = {rel: payload for rel, payload in SEED.items() if rel != resource}
    repo, commit = _repo(tmp_path, files)
    rc, manifest = _run(repo, commit, tmp_path)
    assert rc == 2
    assert manifest is None
    assert _binding_failure(capsys) == {"missing_required_resources_in_commit": [resource]}


@pytest.mark.parametrize("resource", tuple(REQUIRED_RESOURCES))
def test_untracked_required_resource_cannot_satisfy_commit_inventory(tmp_path, capsys, resource):
    files = {rel: payload for rel, payload in SEED.items() if rel != resource}
    repo, commit = _repo(tmp_path, files)
    _seed(repo, {resource: REQUIRED_RESOURCES[resource]})
    rc, manifest = _run(repo, commit, tmp_path)
    assert rc == 2
    assert manifest is None
    assert _binding_failure(capsys) == {"missing_required_resources_in_commit": [resource]}


@pytest.mark.parametrize("resource", tuple(REQUIRED_RESOURCES))
@pytest.mark.parametrize("mutation", ["missing", "modified"])
def test_committed_required_resource_must_match_bytes(tmp_path, capsys, resource, mutation):
    repo, commit = _repo(tmp_path)
    path = repo / resource
    if mutation == "missing":
        path.unlink()
    else:
        path.write_bytes(REQUIRED_RESOURCES[resource] + b"changed after commit\n")
    rc, manifest = _run(repo, commit, tmp_path)
    assert rc == 2
    assert manifest is None
    assert _binding_failure(capsys) == {
        "missing": [resource] if mutation == "missing" else [],
        "modified": [resource] if mutation == "modified" else [],
    }


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
