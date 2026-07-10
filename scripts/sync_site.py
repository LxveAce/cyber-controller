#!/usr/bin/env python3
"""Sync marked values in static pages with site-data.json at commit time.

Replace only the text between matching comments such as <!--ssot:cc_version--> and
<!--/ssot:cc_version-->. The markers survive minification and repeated runs in HTML, JS
and Markdown. Static output avoids a client fetch that could delay first paint or
violate CSP. A dotted key such as latest_release.tag must resolve to a scalar. Missing
keys and collections raise SsotError.

Run python scripts/sync_site.py with a file or directory to update it in place. Use
--ext .html,.md to restrict a directory scan or --ssot to choose another data file. In
CI, --check exits 1 for stale values without writing. Automatic updates across
repositories require a separately authorized write token.
"""
from __future__ import annotations

import json
import os
import re
import sys

# The backreference leaves mismatched ssot markers untouched. DOTALL allows multiline regions.
_MARKER = re.compile(r"<!--ssot:([\w.]+)-->(.*?)<!--/ssot:\1-->", re.DOTALL)

_DEFAULT_EXTS = (".html", ".htm", ".md", ".js", ".css", ".txt", ".xml", ".json", ".svg")


class SsotError(Exception):
    """A token references a missing key, or a key that isn't a scalar — fail loud, never guess."""


def resolve_key(data: dict, dotted: str):
    """Return the value at a dotted path. Missing segments raise SsotError. format_value
    checks for a scalar at render time.
    """
    cur = data
    for seg in dotted.split("."):
        if not isinstance(cur, dict) or seg not in cur:
            raise SsotError(f"SSOT key not found: {dotted!r} (failed at segment {seg!r})")
        cur = cur[seg]
    return cur


def format_value(dotted: str, value) -> str:
    """Render scalars inline, with lowercase JSON booleans. Lists and dicts raise SsotError."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (str, int, float)):
        return str(value)
    raise SsotError(
        f"SSOT key {dotted!r} is a {type(value).__name__}, not a scalar — a token must map to a "
        "single value (use a leaf key like 'latest_release.tag', not a list/object)."
    )


def rewrite_text(text: str, data: dict) -> "tuple[str, list[dict]]":
    """Return (new_text, changes) without I/O. Record key, old and new only for changed
    tokens. Unknown keys and non-scalar values raise SsotError.
    """
    changes: list[dict] = []

    def _sub(m: "re.Match[str]") -> str:
        key, old_inner = m.group(1), m.group(2)
        new_inner = format_value(key, resolve_key(data, key))
        if new_inner != old_inner:
            changes.append({"key": key, "old": old_inner, "new": new_inner})
        return f"<!--ssot:{key}-->{new_inner}<!--/ssot:{key}-->"

    return _MARKER.sub(_sub, text), changes


def check_text(text: str, data: dict) -> "list[dict]":
    """Return the stale tokens in *text* (``{key, current, expected}``) without modifying it. Empty
    list == in sync. Same resolution/scalar rules as :func:`rewrite_text`."""
    stale: list[dict] = []
    for m in _MARKER.finditer(text):
        key, cur = m.group(1), m.group(2)
        expected = format_value(key, resolve_key(data, key))
        if cur != expected:
            stale.append({"key": key, "current": cur, "expected": expected})
    return stale


def iter_targets(path: str, exts: "tuple[str, ...]") -> "list[str]":
    """A file → [that file]; a directory → files under it with a matching extension (sorted)."""
    if os.path.isfile(path):
        return [path]
    if os.path.isdir(path):
        out: list[str] = []
        for root, _dirs, files in os.walk(path):
            if ".git" in root.split(os.sep):
                continue
            for f in files:
                if os.path.splitext(f)[1].lower() in exts:
                    out.append(os.path.join(root, f))
        return sorted(out)
    raise SsotError(f"path not found: {path!r}")


def _load_ssot(ssot_path: str) -> dict:
    if not os.path.isfile(ssot_path):
        raise SsotError(f"SSOT file not found: {ssot_path!r} (generate it with gen_site_data.py)")
    with open(ssot_path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _arg_value(argv: "list[str]", flag: str, default: str) -> str:
    if flag in argv and argv.index(flag) + 1 < len(argv):
        return argv[argv.index(flag) + 1]
    return default


def main(argv: "list[str]") -> int:
    positional = [a for a in argv if not a.startswith("--")]
    # drop flag-values (the token after --ssot/--ext) from the positional list
    for flag in ("--ssot", "--ext"):
        if flag in argv:
            val = _arg_value(argv, flag, "")
            if val in positional:
                positional.remove(val)
    if not positional:
        print("usage: sync_site.py PATH [--check] [--ssot site-data.json] [--ext .html,.md]",
              file=sys.stderr)
        return 2

    target = positional[0]
    check = "--check" in argv
    ssot_path = _arg_value(argv, "--ssot", os.path.join(os.getcwd(), "site-data.json"))
    exts = tuple(e if e.startswith(".") else "." + e
                 for e in _arg_value(argv, "--ext", ",".join(_DEFAULT_EXTS)).split(","))

    try:
        data = _load_ssot(ssot_path)
        files = iter_targets(target, exts)
    except SsotError as exc:
        print(f"[sync_site] {exc}", file=sys.stderr)
        return 2

    total_changed = 0
    total_stale = 0
    for fp in files:
        with open(fp, "r", encoding="utf-8") as fh:
            text = fh.read()
        if not _MARKER.search(text):
            continue
        try:
            if check:
                stale = check_text(text, data)
                for s in stale:
                    print(f"DRIFT {fp}: {s['key']} is {s['current']!r}, "
                          f"SSOT says {s['expected']!r}", file=sys.stderr)
                total_stale += len(stale)
            else:
                new_text, changes = rewrite_text(text, data)
                if changes:
                    with open(fp, "w", encoding="utf-8", newline="") as fh:
                        fh.write(new_text)
                    for c in changes:
                        print(f"synced {fp}: {c['key']} {c['old']!r} -> {c['new']!r}")
                    total_changed += len(changes)
        except SsotError as exc:
            print(f"[sync_site] {fp}: {exc}", file=sys.stderr)
            return 2

    if check:
        if total_stale:
            print(f"[sync_site] DRIFT: {total_stale} stale token(s). Run sync_site.py to fix.",
                  file=sys.stderr)
            return 1
        print("OK: all managed tokens match the SSOT.")
        return 0
    print(f"[sync_site] synced {total_changed} token(s) across {len(files)} file(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
