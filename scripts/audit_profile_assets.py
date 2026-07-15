#!/usr/bin/env python3
"""Check whether each firmware profile offers a usable download or needs install
guidance.

Use flash_core._resolve_github and _resolve_pinned so the audit sees the same assets as
the frozen app. GitHub release requests are anonymous. Each profile must support its
listed boards or name the actual install method. A different backend alone doesn't
indicate a broken download.

OK means a matching release asset or a pinned set whose first URL answered HEAD with
200. SOURCE-ONLY means the release has no matching asset. Mirror a build or relabel the
profile to avoid a dead Flash button. BROKEN covers absent pinned assets and failed
pinned URL checks. OS-IMAGE profiles have no resolver and need SD or OS install
guidance. LOCAL assets need no network. Retry ERROR results, including rate limits. They
say nothing about asset availability.

Run py scripts/audit_profile_assets.py for a live audit within the rate budget. Use
--offline for static classification, --only for a comma-separated profile list and
--json for machine-readable output.
"""
from __future__ import annotations

import argparse
import importlib
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

PROFILES_DIR = _ROOT / "src" / "config" / "profiles"

# Some backends flash without esptool.
FLASH_METHOD = {
    "esptool": "esptool (ESP serial)",
    "qflipper": "qFlipper / USB-DFU (Flipper Zero)",
    "sd": "SD-card image (copy, not serial-flash)",
    "nrf_dfu": "nrfutil / DFU (nRF dongle)",
    "rtl8720": "rtl8720 uploader (BW16)",
    "hackrf_spiflash": "HackRF SPI-flash (PortaPack Mayhem)",
    "cc2538_bsl": "cc2538-bsl (TI CC2538 / Sniffle)",
    "adb": "adb sideload (Android)",
}

ACTIONABLE = {"SOURCE-ONLY", "BROKEN", "SCHEMA-MISMATCH"}


def load_profiles(only: set[str] | None = None) -> list[dict]:
    out = []
    for path in sorted(PROFILES_DIR.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if only is None or data.get("id") in only:
            out.append(data)
    return out


def classify(profile: dict) -> dict:
    """Return the report fields without contacting the network."""
    backend = profile.get("backend", "?")
    resolver = profile.get("resolver")
    return {
        "id": profile.get("id", "?"),
        "name": profile.get("name", "?"),
        "backend": backend,
        "resolver": resolver,
        "method": FLASH_METHOD.get(backend, backend),
        "esptool": backend == "esptool",
    }


def schema_mismatch(profile: dict) -> str | None:
    """Static: does a github_release profile use resolver_params the github_release resolver can't
    handle? Such a profile resolves to zero assets (or crashes) NOT because the upstream is
    source-only, but because its schema was authored for a different resolver. Telling this apart
    from a genuinely assetless upstream is the lesson sniffle/zstack/whad_butterfly taught."""
    if profile.get("resolver") != "github_release":
        return None
    p = profile.get("resolver_params", {})
    if isinstance(p.get("assets"), list):
        return "resolver_params has a per-board 'assets' array the github_release resolver ignores"
    am = p.get("asset_match")
    if am is not None and not isinstance(am, dict):
        return f"asset_match is a {type(am).__name__}, not an object"
    api = str(p.get("api_url", "")).rstrip("/")
    if api.endswith("/releases"):
        return "api_url points at /releases (a list) not /releases/latest or /releases/tags/<tag>"
    return None


def _head(url: str, timeout: float = 15.0) -> int:
    """HEAD a download URL (follows redirects to the CDN). Returns the HTTP status, 0 on error."""
    if not url:
        return 0
    req = urllib.request.Request(url, method="HEAD")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except Exception:
        return 0


def check_reachability(profile: dict) -> tuple[str, str]:
    """Return (verdict, note) from the app's live resolvers."""
    # Defer imports for offline runs. import_module also respects the test double in
    # sys.modules.
    fc = importlib.import_module("src.core.flash_core")

    resolver = profile.get("resolver")
    if resolver is None:
        return ("OS-IMAGE", "no resolver -> SD/OS image; install-guidance, not an ESP flash")
    if resolver == "local":
        return ("LOCAL", "bundled/local asset")
    if resolver == "github_release":
        mismatch = schema_mismatch(profile)
        if mismatch:
            return ("SCHEMA-MISMATCH", mismatch)
        try:
            tag, assets = fc._resolve_github(profile)
        except urllib.error.HTTPError as exc:
            return ("ERROR", f"HTTP {exc.code} (retry; not a source-only verdict)")
        except Exception as exc:  # noqa: BLE001 - audit must never crash on one bad profile
            return ("ERROR", f"{type(exc).__name__}: {exc}")
        if tag == "source-only" or not assets:
            return ("SOURCE-ONLY", "release serves no matching flashable asset (dead Flash button)")
        return ("OK", f"{len(assets)} asset(s) @ tag {tag}")
    if resolver == "pinned_release":
        try:
            tag, assets = fc._resolve_pinned(profile)
        except Exception as exc:  # noqa: BLE001
            return ("ERROR", f"{type(exc).__name__}: {exc}")
        if not assets:
            return ("BROKEN", "pinned release declares no assets")
        code = _head(assets[0].get("url", ""))
        if code == 200:
            return ("OK", f"{len(assets)} pinned asset(s); first HEAD 200 @ {tag}")
        return ("BROKEN", f"pinned asset HEAD {code} @ {tag}")
    return ("ERROR", f"unknown resolver {resolver!r}")


def _rate_budget() -> int:
    """Anonymous GitHub core rate remaining (the /rate_limit endpoint itself is not counted)."""
    try:
        with urllib.request.urlopen("https://api.github.com/rate_limit", timeout=10) as resp:
            return int(json.load(resp)["resources"]["core"]["remaining"])
    except Exception:
        return -1


def audit(only: set[str] | None, offline: bool) -> list[dict]:
    profiles = load_profiles(only)
    rows = [classify(p) for p in profiles]
    if offline:
        for row in rows:
            row["verdict"], row["note"] = "SKIPPED", "offline (static classification only)"
        return rows

    gh_needed = sum(1 for p in profiles if p.get("resolver") == "github_release")
    budget = _rate_budget()
    if 0 <= budget < gh_needed:
        print(
            f"# WARNING: anon GitHub budget {budget} < {gh_needed} github_release profiles — "
            f"the remainder will report ERROR (rate-limit); re-run next hour to finish.",
            file=sys.stderr,
        )
    for row, profile in zip(rows, profiles):
        row["verdict"], row["note"] = check_reachability(profile)
    return rows


def print_report(rows: list[dict]) -> None:
    by_verdict: dict[str, list[dict]] = {}
    for row in rows:
        by_verdict.setdefault(row["verdict"], []).append(row)
    print(f"# Profile flash-asset audit - {len(rows)} profiles\n")
    for row in rows:
        flag = "  <-- ACTIONABLE" if row["verdict"] in ACTIONABLE else ""
        print(f"{row['verdict']:<12} {row['id']:<22} {row['backend']:<14} {row['note']}{flag}")
    print("\n# Summary")
    for verdict in sorted(by_verdict):
        print(f"  {verdict:<12} {len(by_verdict[verdict])}")
    actionable = [r for r in rows if r["verdict"] in ACTIONABLE]
    if actionable:
        print(f"\n# ACTIONABLE ({len(actionable)}) — dead/broken Flash buttons to fix-or-relabel:")
        for row in actionable:
            print(f"  - {row['id']} ({row['backend']}): {row['note']}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Audit firmware-profile flash-asset reachability.")
    ap.add_argument("--offline", action="store_true", help="static classification only, no network")
    ap.add_argument("--only", default="", help="comma-separated profile ids to check")
    ap.add_argument("--json", action="store_true", help="emit JSON instead of the text report")
    args = ap.parse_args(argv)
    only = {s.strip() for s in args.only.split(",") if s.strip()} or None
    rows = audit(only, args.offline)
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        print_report(rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
