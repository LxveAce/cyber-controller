#!/usr/bin/env python3
"""Write the frozen resource manifest for the exact checkout CI built.

Pass --source-root, --commit and --out. The full 40-hex commit must resolve to itself.
If supplied, --tree must match its tree. Select tracked paths from git ls-tree using
build.py's --add-data directories, globs and files. Require every explicitly declared
file in the commit. Hash commit bytes and compare each working file with git
show <commit>:<path>. Missing, changed and extra files fail. Inventory and hash .pack
files without decrypting them. Only tool manifests for the build host and their named
payloads are required in the archive. The Qt theme modules are code collected by
--collect-submodules.

For deadmans-switch/host and firmware/partitions, check every file against the pinned
submodule blob. HEAD alone cannot verify working bytes. Include these rows in resources
so the archive checker covers them. Reject extras even without a gitlink or a resolvable
checkout. build.py includes present directories based on is_dir() alone. An empty or
absent optional checkout needs no files. Report an absent checkout as not materialized.

Exit 0 after writing, or 2 for bad refs, resource mismatches or Git errors. Report Git
stderr and let process-control exceptions propagate.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import subprocess
import sys
from pathlib import Path

TOOL_DIR = "src/config/tools"
TOOL_PLATFORMS = {"Windows": "windows", "Linux": "linux", "Darwin": "macos"}
DECLARED_DIRS = [
    "src/ui/web/templates", "src/ui/web/static", "src/config/maps", "src/config/profiles",
    "src/config/probes", "src/config/dms_partitions", "src/config/wordlists", TOOL_DIR,
    "src/core/default_macros", "assets",
]
DECLARED_GLOBS = [("src/ui/qtshell/theme", r"\.qss$")]
DECLARED_FILES = [
    "LICENSE", "CREDITS.md", "DISCLAIMER.md",
    "docs/HOWTO.md", "docs/USER_GUIDE.md", "docs/WORKSPACE_GUIDE.md", "docs/RECON.md",
    "src/config/os_catalog.json", "src/config/oui_table.tsv.gz", "src/config/oui_table.SOURCE.md",
    "src/config/ble_company_ids.tsv.gz", "src/config/ble_company_ids.SOURCE.md",
    "src/config/reference_tools.json",
    "data/recon/device_catalog.json", "data/recon/device_catalog.schema.json",
    "data/recon/PROVENANCE.md",
]
CONDITIONAL_DIRS = ["deadmans-switch/host", "deadmans-switch/firmware/partitions"]
OPAQUE_SUFFIXES = (".pack",)
_HEX40 = re.compile(r"^[0-9a-f]{40}$")


def native_pack(manifest: dict, target: str) -> str | None:
    if manifest.get("platform") != target:
        return None
    name = manifest.get("name")
    if not isinstance(name, str) or not name or "/" in name or "\\" in name:
        raise ValueError("invalid tool name")
    return f"{name}.pack"


class GitError(Exception):
    """A git command failed; carries the captured stderr for a finite diagnostic."""


def _git(root: Path, *args: str) -> bytes:
    proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True)
    if proc.returncode != 0:
        detail = proc.stderr.decode('utf-8', 'replace').strip()
        raise GitError(f"git {' '.join(args[:2])}: {detail}")
    return proc.stdout


def _is_declared(path: str) -> bool:
    if path in DECLARED_FILES:
        return True
    if any(path.startswith(d + "/") for d in DECLARED_DIRS):
        return True
    return any(path.startswith(d + "/") and re.search(pat, path) for d, pat in DECLARED_GLOBS)


def build(source_root: Path, commit: str, tree: str | None) -> dict:
    """Build the manifest bound to the immutable commit, or raise GitError/ValueError."""
    if not _HEX40.match(commit):
        raise ValueError(f"commit must be a full 40-hex SHA (no ref/branch/HEAD/short): {commit!r}")
    resolved = _git(source_root, "rev-parse", "--verify", f"{commit}^{{commit}}").decode().strip()
    if resolved != commit:  # A ref named like a SHA can resolve elsewhere.
        raise ValueError(f"commit is a mutable ref, resolves elsewhere: {commit} -> {resolved}")
    resolved_tree = _git(source_root, "rev-parse", "--verify",
                         f"{commit}^{{tree}}").decode().strip()
    if tree is not None and tree != resolved_tree:
        raise ValueError(f"--tree {tree} != commit tree {resolved_tree}")

    tracked = _git(source_root, "ls-tree", "-r", "--name-only", commit).decode().splitlines()
    expected = sorted(p for p in tracked if _is_declared(p))
    missing_required = sorted(set(DECLARED_FILES) - set(expected))
    if missing_required:
        raise ValueError(json.dumps({"missing_required_resources_in_commit": missing_required}))

    system = platform.system()
    target = TOOL_PLATFORMS.get(system)
    if target is None:
        raise ValueError(f"unsupported build platform: {system}")
    native_packs = set()
    rows, missing, modified = [], [], []
    for rel in expected:  # Only the commit defines the inventory.
        git_bytes = _git(source_root, "show", f"{commit}:{rel}")
        work = source_root / rel
        if not work.is_file():
            missing.append(rel)
            continue
        if work.read_bytes() != git_bytes:
            modified.append(rel)
            continue
        path = Path(rel)
        opaque = path.suffix in OPAQUE_SUFFIXES
        required = not opaque
        if path.parent.as_posix() == TOOL_DIR and rel.endswith(".manifest.json"):
            tool = json.loads(git_bytes)
            if not isinstance(tool, dict) or tool.get("platform") not in TOOL_PLATFORMS.values():
                raise ValueError(f"missing or unknown tool platform: {rel}")
            try:
                payload = native_pack(tool, target)
            except ValueError as error:
                raise ValueError(f"{error}: {rel}") from error
            required = payload is not None
            if required:
                native_packs.add(f"{TOOL_DIR}/{payload}")
        rows.append({"path": rel, "sha256": hashlib.sha256(git_bytes).hexdigest(),
                     "size": len(git_bytes), "required": required, "opaque": opaque,
                     "conditional": False})

    expected_set = set(expected)
    missing_packs = native_packs - expected_set
    if missing_packs:
        raise ValueError(json.dumps({"missing_native_packs": sorted(missing_packs)}))
    for row in rows:
        if row["path"] in native_packs:
            row["required"] = True

    # Match both directories and globs so untracked files such as theme/*.qss count as extras.
    extras = []
    for d in DECLARED_DIRS:
        base = source_root / d
        if base.is_dir():
            for p in base.rglob("*"):
                if p.is_file():
                    rel = p.relative_to(source_root).as_posix()
                    if rel not in expected_set:
                        extras.append(rel)
    for d, pat in DECLARED_GLOBS:
        base = source_root / d
        if base.is_dir():
            for p in base.rglob("*"):
                if p.is_file():
                    rel = p.relative_to(source_root).as_posix()
                    if re.search(pat, rel) and rel not in expected_set:
                        extras.append(rel)

    # A matching submodule HEAD can hide local edits. Compare each file with its pinned blob and
    # put it in resources so the archive check covers everything build.py bundles.
    conditional = {"status": "not-materialized", "pinned_submodule": None, "file_count": 0}
    expected_dms_full = set()
    gitlink = None
    for line in _git(source_root, "ls-tree", commit, "deadmans-switch").decode().splitlines():
        if line.split("\t", 1)[-1] == "deadmans-switch" and " commit " in line:
            gitlink = line.split()[2]
    if gitlink:
        conditional["pinned_submodule"] = gitlink
        sub = source_root / "deadmans-switch"
        if sub.is_dir() and (sub / ".git").exists():
            sub_tracked = _git(sub, "ls-tree", "-r", "--name-only", gitlink).decode().splitlines()
            expected_dms = sorted(p for p in sub_tracked
                                  if p.startswith("host/") or p.startswith("firmware/partitions/"))
            for subrel in expected_dms:
                pinned = _git(sub, "show", f"{gitlink}:{subrel}")
                rel = "deadmans-switch/" + subrel
                expected_dms_full.add(rel)
                work = source_root / rel
                if not work.is_file():
                    missing.append(rel)
                    continue
                if work.read_bytes() != pinned:
                    modified.append(rel)
                    continue
                rows.append({"path": rel, "sha256": hashlib.sha256(pinned).hexdigest(),
                             "size": len(pinned), "required": True, "opaque": False,
                             "conditional": True})
                conditional["file_count"] += 1
            conditional["status"] = "collected"
    # build.py includes the host and partition directories whenever they exist, even without a
    # gitlink. Check for extras outside the gitlink branch. If the pin is missing or unreadable,
    # every file there is unverified. An absent checkout is fine.
    for d in CONDITIONAL_DIRS:
        base = source_root / d
        if base.is_dir():
            for p in base.rglob("*"):
                if p.is_file():
                    rel = p.relative_to(source_root).as_posix()
                    if rel not in expected_dms_full:
                        extras.append(rel)

    if missing or modified:
        raise ValueError(json.dumps({"missing": missing, "modified": modified}))

    return {
        "target_platform": target,
        "source_identity": {"commit": commit, "tree": resolved_tree, "verified": True,
                            "verified_against": "git"},
        "coverage": ("expected set = pinned commit inventory (git ls-tree) filtered to build.py "
                     "--add-data resources; each verified present + byte-identical to git show "
                     "<commit>:<path>; every explicitly declared file is required in the commit"),
        "exclusions": [
            "other platforms' tool manifests and payloads remain inventoried but are not required",
            "encrypted tool .pack payloads are opaque (inventoried/hashed, not decrypted)",
            "generated runtime dependencies and platform inputs are out of scope",
            "src/ui/qtshell/theme non-.qss files are --collect-submodules CODE, not --add-data data",
        ],
        "resources": rows,
        "conditional_deadmans_switch": conditional,
        "untracked_extras": sorted(extras),
    }


def _fail(payload: dict) -> int:
    print(json.dumps(payload), file=sys.stderr)
    return 2


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Emit a commit-bound frozen-app-resource manifest.")
    ap.add_argument("--source-root", type=Path, required=True, help="a git checkout of the source")
    ap.add_argument("--commit", required=True, help="full 40-hex commit SHA (no ref)")
    ap.add_argument("--tree")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    try:
        manifest = build(args.source_root, args.commit, args.tree)
    except GitError as exc:
        return _fail({"error": "git failure", "detail": str(exc)})
    except ValueError as exc:
        return _fail({"error": "source-binding failure", "detail": str(exc)})
    if manifest["untracked_extras"]:
        return _fail({"error": "untracked extra files under declared or conditional resource dirs",
                      "extras": manifest["untracked_extras"]})
    args.out.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"out": str(args.out), "resources": len(manifest["resources"]),
                      "conditional": manifest["conditional_deadmans_switch"]["status"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
