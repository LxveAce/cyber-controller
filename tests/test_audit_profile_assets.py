"""Offline unit tests for scripts/audit_profile_assets.py — no network, no heavy CC imports.

The live resolvers are faked via sys.modules so we test the audit's VERDICT LOGIC in isolation:
the mapping from a resolver result to OK / SOURCE-ONLY / BROKEN / ERROR / OS-IMAGE / LOCAL, and
especially the guard that a rate-limit HTTPError becomes ERROR (retry), never a false SOURCE-ONLY.
"""
from __future__ import annotations

import importlib.util
import sys
import types
import urllib.error
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "audit_profile_assets.py"
_spec = importlib.util.spec_from_file_location("audit_profile_assets", _SCRIPT)
audit_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(audit_mod)


def _fake_flash_core(monkeypatch, *, github=None, pinned=None):
    """Inject a fake core.flash_core so check_reachability's lazy import picks it up."""
    fake = types.SimpleNamespace()
    fake._resolve_github = github or (lambda cfg: ("v1", [{"name": "a.bin", "url": "u"}]))
    fake._resolve_pinned = pinned or (lambda cfg: ("pinned", [{"name": "a.bin", "url": "u"}]))
    monkeypatch.setitem(sys.modules, "src.core.flash_core", fake)


def test_classify_is_offline_and_flags_esptool():
    row = audit_mod.classify({"id": "x", "name": "X", "backend": "esptool",
                              "resolver": "github_release"})
    assert row["esptool"] is True
    assert row["method"].startswith("esptool")
    alt = audit_mod.classify({"id": "f", "name": "F", "backend": "qflipper",
                              "resolver": "github_release"})
    assert alt["esptool"] is False
    assert "qFlipper" in alt["method"]  # non-esptool labeled with its real method


def test_github_with_assets_is_ok(monkeypatch):
    _fake_flash_core(monkeypatch, github=lambda cfg: ("v3.7", [{"name": "fw.bin", "url": "u"}]))
    verdict, _ = audit_mod.check_reachability({"resolver": "github_release"})
    assert verdict == "OK"


def test_github_source_only_is_flagged(monkeypatch):
    # HaleHound class: resolver returns ("source-only", []) when upstream has no matching asset.
    _fake_flash_core(monkeypatch, github=lambda cfg: ("source-only", []))
    verdict, note = audit_mod.check_reachability({"resolver": "github_release"})
    assert verdict == "SOURCE-ONLY"
    assert "dead Flash button" in note


def test_github_empty_assets_is_flagged(monkeypatch):
    _fake_flash_core(monkeypatch, github=lambda cfg: ("v9", []))
    verdict, _ = audit_mod.check_reachability({"resolver": "github_release"})
    assert verdict == "SOURCE-ONLY"


def test_rate_limit_is_error_not_source_only(monkeypatch):
    # The critical guard: a 403 rate-limit must NOT masquerade as a real SOURCE-ONLY finding.
    def boom(cfg):
        raise urllib.error.HTTPError("url", 403, "rate limited", {}, None)
    _fake_flash_core(monkeypatch, github=boom)
    verdict, note = audit_mod.check_reachability({"resolver": "github_release"})
    assert verdict == "ERROR"
    assert "403" in note


def test_pinned_ok_when_head_200(monkeypatch):
    _fake_flash_core(monkeypatch, pinned=lambda cfg: ("t", [{"name": "a.bin", "url": "u"}]))
    monkeypatch.setattr(audit_mod, "_head", lambda url, timeout=15.0: 200)
    verdict, _ = audit_mod.check_reachability({"resolver": "pinned_release"})
    assert verdict == "OK"


def test_pinned_broken_when_head_404(monkeypatch):
    _fake_flash_core(monkeypatch, pinned=lambda cfg: ("t", [{"name": "a.bin", "url": "u"}]))
    monkeypatch.setattr(audit_mod, "_head", lambda url, timeout=15.0: 404)
    verdict, note = audit_mod.check_reachability({"resolver": "pinned_release"})
    assert verdict == "BROKEN"
    assert "404" in note


@pytest.mark.parametrize("resolver,expected", [(None, "OS-IMAGE"), ("local", "LOCAL")])
def test_non_network_resolvers(resolver, expected):
    verdict, _ = audit_mod.check_reachability({"resolver": resolver})
    assert verdict == expected


def test_all_real_profiles_classify_offline():
    # Every shipped profile must classify without error (offline path, no network).
    rows = audit_mod.audit(only=None, offline=True)
    assert len(rows) >= 40
    assert all(r["verdict"] == "SKIPPED" for r in rows)


# --------------------------------------------------------------------------- schema mismatch
# A profile that can find no file of its release is told by the app's own check
# (profile_loader.why_no_file), before any resolver is asked.

WHICH_FILE = "The app cannot tell which file of the release to download for this firmware."


def _no_resolver(monkeypatch):
    def asked(cfg):
        pytest.fail("the release was asked for")

    _fake_flash_core(monkeypatch, github=asked, pinned=asked)


@pytest.mark.parametrize("params, key", [
    ({"api_url": "u/releases/latest", "assets": [{}]}, "resolver_params.assets"),
    ({"api_url": "u/releases/latest", "asset_match": "sniffle_<chip>.hex"},
     "resolver_params.asset_match"),
    ({"api_url": "https://x/repos/y/releases"}, "resolver_params.api_url"),
    ({"api_url": "u/releases/latest", "chip_map": {"cc2652p1": "sniffle_cc2652p1.hex"}},
     "resolver_params.chip_map"),
], ids=["a list of assets", "words for asset_match", "the list of releases",
        "a table for chip_map"])
def test_a_profile_that_can_find_no_file_is_a_schema_mismatch_without_network(
        monkeypatch, params, key):
    _no_resolver(monkeypatch)

    verdict = audit_mod.check_reachability({"resolver": "github_release",
                                            "resolver_params": params})

    assert verdict == ("SCHEMA-MISMATCH", f"{key}: {WHICH_FILE}")


def test_a_well_formed_release_of_github_is_asked_for(monkeypatch):
    _fake_flash_core(monkeypatch, github=lambda cfg: ("v3.7", [{"name": "fw.bin", "url": "u"}]))
    ok = {"resolver": "github_release",
          "resolver_params": {"api_url": "u/releases/latest",
                              "asset_match": {"include_suffixes": [".bin"]}}}

    assert audit_mod.check_reachability(ok) == ("OK", "1 asset(s) @ tag v3.7")
    assert not hasattr(audit_mod, "schema_mismatch")


def test_over_the_shipped_profiles_the_mismatches_are_those_the_app_finds_no_file_for(
        monkeypatch):
    from src.core import profile_loader

    _fake_flash_core(monkeypatch)
    profiles = [p for p in audit_mod.load_profiles() if p.get("resolver") == "github_release"]

    mismatched = {p["id"] for p in profiles
                  if audit_mod.check_reachability(p)[0] == "SCHEMA-MISMATCH"}

    assert mismatched == {p["id"] for p in profiles if profile_loader.why_no_file(p)}
    assert mismatched == {"sniffle", "whad_butterfly", "zstack_coordinator"}
