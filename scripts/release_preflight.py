#!/usr/bin/env python3
"""Preflight gate for the staged (dispatch-only, draft-only) release build.

Used by `.github/workflows/build-release.yml`. Reads the FULL release list JSON on stdin (from
`gh api --paginate repos/{repo}/releases` — the by-tag endpoint returns only PUBLISHED releases,
so drafts must be found by listing) and verifies, for the given tag:

  * the tag is well-formed (`vX.Y.Z` with an optional suffix — nothing shell-hostile ever
    reaches the build steps);
  * EXACTLY ONE release exists for the tag — zero means nothing to build into, and two (GitHub
    happily keeps multiple drafts with the same pending tag) means uploads could land on the
    wrong one;
  * that release is still a DRAFT — a published release is REJECTED, so a rerun after publishing
    can never touch the shipped assets;
  * with --require-assets or --list-attached: all five platform binaries are attached, unless
    --allow-missing-installer permits just the installer to be absent after a failed check;
  * with --require-checksums: SHA256SUMS.txt is attached too (the full six-asset shape);
  * with --source-version <path to src/version.py>: the tag is "v" plus the version that file
    declares. A tag that names another version would put that name on these binaries.

--list-expected prints the five names without reading stdin. --list-attached prints the
expected binaries present on the draft only after all requested checks pass.

Exit 0 only when every requested check passes. No network access; no secrets involved.
"""
from __future__ import annotations

import argparse
import json
import re
import sys

# The tag goes into asset names and shell variables. Use \Z because $ also matches before a
# trailing newline.
TAG_RE = re.compile(r"v\d+\.\d+\.\d+([.-][A-Za-z0-9.-]+)?\Z")


def installer_name(tag: str) -> str:
    return f"cyber-controller-{tag}-windows-x64-setup.exe"


def expected_binaries(tag: str) -> list[str]:
    """The five platform binaries every release ships (the installer's `v` prefix comes from
    installer/cyber-controller.iss: OutputBaseFilename=cyber-controller-v{version}-...)."""
    return [
        f"cyber-controller-{tag}-windows-x64.exe",
        installer_name(tag),
        f"cyber-controller-{tag}-linux-x64",
        f"cyber-controller-{tag}-linux-arm64",
        f"cyber-controller-{tag}-macos-arm64",
    ]


def check(tag: str, releases_json: str, require_assets: bool = False,
          require_checksums: bool = False, out=sys.stderr, *, list_attached: bool = False,
          allow_missing_installer: bool = False) -> int:
    if not TAG_RE.fullmatch(tag):
        print(f"PREFLIGHT FAIL: tag {tag!r} is not a vX.Y.Z tag.", file=out)
        return 1
    try:
        releases = json.loads(releases_json)
    except json.JSONDecodeError as e:
        print(f"PREFLIGHT FAIL: release list is not valid JSON: {e}", file=out)
        return 1
    if not isinstance(releases, list):
        print("PREFLIGHT FAIL: release list JSON is not an array.", file=out)
        return 1
    # gh wraps each page in an array with --paginate --slurp.
    if releases and all(isinstance(page, list) for page in releases):
        releases = [r for page in releases for r in page]

    matches = [r for r in releases if isinstance(r, dict) and r.get("tag_name") == tag]
    if not matches:
        print(f"PREFLIGHT FAIL: no release exists for tag {tag} — create the DRAFT release first.",
              file=out)
        return 1
    if len(matches) > 1:
        print(f"PREFLIGHT FAIL: {len(matches)} releases carry tag {tag} — ambiguous target, "
              "uploads could land on the wrong one. Delete the extras first.", file=out)
        return 1

    rel = matches[0]
    if rel.get("draft") is not True:
        print(f"PREFLIGHT FAIL: the release for {tag} is PUBLISHED (draft={rel.get('draft')!r}). "
              "This workflow only builds into an existing DRAFT; refusing to touch published assets.",
              file=out)
        return 1

    attached = {a.get("name") for a in rel.get("assets", []) if isinstance(a, dict)}
    binaries = expected_binaries(tag) if require_assets or list_attached else []
    if binaries and allow_missing_installer and installer_name(tag) not in attached:
        binaries.remove(installer_name(tag))
    required = binaries.copy()
    if require_checksums:
        required.append("SHA256SUMS.txt")
    if required:
        missing = [n for n in required if n not in attached]
        if missing:
            print("PREFLIGHT FAIL: draft release is missing required asset(s): "
                  + ", ".join(missing), file=out)
            return 1

    if list_attached:
        print("\n".join(binaries))
    print(f"preflight OK: {tag} -> exactly one DRAFT release"
          + (f", {len(required)} required assets attached" if required else ""), file=out)
    return 0


def check_source(tag: str, version_file: str, out=sys.stderr) -> int:
    """0 when *tag* is "v" plus the ``__version__`` that *version_file* declares, else 1. The
    file is read as text: this script runs before anything is installed."""
    try:
        with open(version_file, encoding="utf-8") as source:
            found = re.search(r"""^__version__\s*=\s*["']([^"']+)["']""", source.read(), re.M)
    except OSError as error:
        print(f"PREFLIGHT FAIL: cannot read {version_file}: {error}", file=out)
        return 1
    if found is None:
        print(f"PREFLIGHT FAIL: {version_file} declares no __version__.", file=out)
        return 1
    version = found.group(1)
    if tag != "v" + version:
        print(f"PREFLIGHT FAIL: tag {tag!r} is not the version of this source. The source is "
              f"{version}, so its tag is v{version}.", file=out)
        return 1
    print(f"preflight OK: {tag} is the version of this source", file=out)
    return 0


def main(argv: list[str] | None = None, stdin_text: str | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("tag")
    p.add_argument("--require-assets", action="store_true",
                   help="also require all five platform binaries attached")
    p.add_argument("--require-checksums", action="store_true",
                   help="also require SHA256SUMS.txt attached")
    p.add_argument("--list-expected", action="store_true",
                   help="print the five expected binary names and exit (no stdin needed)")
    p.add_argument("--list-attached", action="store_true",
                   help="require assets and print only verified binary names")
    p.add_argument("--allow-missing-installer", action="store_true",
                   help="permit the installer alone to be missing from the draft")
    p.add_argument("--source-version", metavar="FILE",
                   help="also require the tag to be 'v' plus the __version__ in FILE")
    a = p.parse_args(argv)

    if a.list_expected:
        if not TAG_RE.fullmatch(a.tag):
            print(f"PREFLIGHT FAIL: tag {a.tag!r} is not a vX.Y.Z tag.", file=sys.stderr)
            return 1
        print("\n".join(expected_binaries(a.tag)))
        return 0

    if a.source_version and check_source(a.tag, a.source_version) != 0:
        return 1
    text = stdin_text if stdin_text is not None else sys.stdin.read()
    return check(a.tag, text, require_assets=a.require_assets,
                 require_checksums=a.require_checksums, list_attached=a.list_attached,
                 allow_missing_installer=a.allow_missing_installer)


if __name__ == "__main__":
    raise SystemExit(main())
