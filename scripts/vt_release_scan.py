#!/usr/bin/env python3
"""Scan release binaries with VirusTotal and update the GitHub release notes.

build-release.yml runs python scripts/vt_release_scan.py <tag> <bindir> with requests
and an authenticated gh CLI (GH_TOKEN on Actions). Reruns replace the table between HTML
markers.

Read VT_API_KEY only from the environment, supplied by the Actions repository secret.
Exit nonzero if it is missing so an unscanned release cannot pass.
"""
from __future__ import annotations

import glob
import hashlib
import os
import re
import subprocess
import sys
import time

import requests

BEGIN, END = "<!-- VT:BEGIN -->", "<!-- VT:END -->"


class VTError(RuntimeError):
    """A VirusTotal request failed for real (auth / server / rate-limit) — not merely 'no data yet'.

    Raised so a broken secret or outage fails the release loudly instead of being coerced into an
    innocuous-looking 'scan pending' row.
    """


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def api(method: str, url: str, key: str, **kw):
    headers = {"x-apikey": key}
    timeout = kw.pop("timeout", 120)  # read once so retries keep the caller's timeout
    for _ in range(8):
        # After a 429 the upload stream may be at EOF.
        for spec in (kw.get("files") or {}).values():
            fh = spec[1] if isinstance(spec, (tuple, list)) else spec
            if hasattr(fh, "seek"):
                fh.seek(0)
        r = requests.request(method, url, headers=headers, timeout=timeout, **kw)
        if r.status_code == 429:
            time.sleep(35)
            continue
        return r
    # Callers would treat the last 429 response as scan data.
    raise VTError(f"{method} {url} still rate-limited (HTTP 429) after retries")


def stats_for(path: str, key: str):
    sha = sha256(path)
    r = api("GET", f"https://www.virustotal.com/api/v3/files/{sha}", key)
    if r.status_code == 200:
        return sha, r.json()["data"]["attributes"]["last_analysis_stats"]
    if r.status_code == 404:
        uu = api("GET", "https://www.virustotal.com/api/v3/files/upload_url", key).json()["data"]
        with open(path, "rb") as fh:
            aid = api("POST", uu, key, files={"file": (os.path.basename(path), fh)}, timeout=600).json()["data"]["id"]
        for _ in range(60):
            time.sleep(20)
            ra = api("GET", f"https://www.virustotal.com/api/v3/analyses/{aid}", key)
            if ra.status_code != 200:  # A failed poll gives no analysis status.
                raise VTError(f"analysis poll for {os.path.basename(path)} failed: HTTP {ra.status_code}")
            if ra.json().get("data", {}).get("attributes", {}).get("status") == "completed":
                return sha, ra.json()["data"]["attributes"]["stats"]
        # The upload succeeded, but the analysis is still pending.
        return sha, None
    raise VTError(f"VirusTotal lookup for {os.path.basename(path)} failed: HTTP {r.status_code}")


# Only these counts show that an engine evaluated the file. Zero engines cannot establish a
# clean scan.
_EVALUATED = ("malicious", "suspicious", "undetected", "harmless")


def tally(stats) -> tuple[int, int]:
    """Return (detections, engines_evaluated) for a complete scan. Incomplete or
    malformed evidence raises VTError. Zero evaluated engines must never pass as 0/0.
    """
    if stats is None:
        raise VTError("scan did not complete within the poll window (still pending) — incomplete evidence")
    if not isinstance(stats, dict) or not stats:
        raise VTError(f"malformed analysis stats: {stats!r}")
    for k in _EVALUATED:
        v = stats.get(k, 0)
        if type(v) is not int:  # Reject booleans as counts.
            raise VTError(f"malformed analysis stat {k}={v!r}")
    evaluated = sum(stats.get(k, 0) for k in _EVALUATED)
    if evaluated == 0:
        raise VTError("no engine evaluated the file (0 results) — incomplete scan evidence")
    return stats.get("malicious", 0) + stats.get("suspicious", 0), evaluated


def build_rows(files, get_stats, sleep=None):
    """Return (rows, failed, flagged) for scans from get_stats, which tests can supply.
    Any request failure, pending result, empty or malformed evidence or lack of
    evaluated engines fails the release. Flag every file with detections for manual
    review before publishing, even for expected PyInstaller heuristics.
    """
    if sleep is None:  # Tests replace time.sleep.
        sleep = time.sleep
    rows: list[str] = []
    failed = False
    flagged: list[str] = []
    if not files:
        return rows, True, flagged
    for f in files:
        name = os.path.basename(f)
        try:
            sha, stats = get_stats(f)
            det, evaluated = tally(stats)
        except VTError as e:
            # Incomplete results and failed requests both fail the release check.
            failed = True
            link = f"https://www.virustotal.com/gui/file/{sha256(f)}"
            rows.append(f"| `{name}` | **scan FAILED** | [report]({link}) |")
            print(f"{name}: SCAN FAILED — {e}", file=sys.stderr, flush=True)
            sleep(16)
            continue
        link = f"https://www.virustotal.com/gui/file/{sha}"
        rows.append(f"| `{name}` | {det}/{evaluated} | [report]({link}) |")
        if det > 0:
            flagged.append(name)
        print(f"{name}: {stats}", flush=True)
        sleep(16)
    return rows, failed, flagged


def assert_still_draft(tag: str) -> None:
    """Check draft status just before editing notes. A release can go public during the
    long scan. The check narrows that window but isn't atomic.
    """
    out = subprocess.run(
        ["gh", "release", "view", tag, "--json", "isDraft", "--jq", ".isDraft"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    if out != "true":
        raise VTError(f"release {tag} is no longer a draft (isDraft={out!r}) — refusing to edit its notes.")


def main() -> int:
    key = os.environ.get("VT_API_KEY")
    if not key:
        print("VT_API_KEY not set — VirusTotal scan cannot run; failing.", file=sys.stderr)
        return 1
    if len(sys.argv) != 3:
        print("usage: vt_release_scan.py <tag> <bindir>", file=sys.stderr)
        return 2
    tag, bindir = sys.argv[1], sys.argv[2]

    files = sorted(
        f for f in glob.glob(os.path.join(bindir, "cyber-controller-*"))
        if not f.endswith(".sha256") and not f.endswith(".txt")
    )
    if not files:
        print(f"no binaries found in {bindir} to scan — failing the release step.", file=sys.stderr)
        return 1

    rows, failed, flagged = build_rows(files, lambda f: stats_for(f, key))

    note = ("Every binary is scanned before release; the full reports are linked below. "
            "Detections on unsigned PyInstaller executables are common but are NOT assumed benign — "
            "review each flagged report before publishing.")
    if flagged:
        note += ("\n\n> **Review required:** detections reported for "
                 + ", ".join(f"`{n}`" for n in flagged) + ".")
    section = (
        f"{BEGIN}\n## VirusTotal\n{note}\n\n"
        "| File | Detections | Report |\n|---|---|---|\n" + "\n".join(rows) + f"\n{END}"
    )

    # The release may have gone public during the scan.
    assert_still_draft(tag)
    body = subprocess.run(
        ["gh", "release", "view", tag, "--json", "body", "--jq", ".body"],
        capture_output=True, text=True, check=True,
    ).stdout
    body = re.sub(re.escape(BEGIN) + r".*?" + re.escape(END), "", body, flags=re.S).rstrip()
    new_body = f"{body}\n\n{section}\n"
    with open("_vt_body.md", "w", encoding="utf-8") as fh:
        fh.write(new_body)
    subprocess.run(["gh", "release", "edit", tag, "--notes-file", "_vt_body.md"], check=True)
    print(f"VirusTotal section updated on release {tag}.")
    if failed:
        print("One or more binaries lacked complete scan evidence — failing the release step.",
              file=sys.stderr)
        return 1
    if flagged:
        print("Detections reported (" + ", ".join(flagged) + ") — review before publishing.",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
