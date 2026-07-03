"""Suppressing an update prompt must leave the check running. Offline warnings have their own
suppression setting. All network calls are mocked.
"""

from __future__ import annotations

import pytest

from src.core import updater


def _rel(tag: str, *, prerelease: bool = False, draft: bool = False,
         html_url: str | None = None) -> dict:
    return {
        "tag_name": tag,
        "prerelease": prerelease,
        "draft": draft,
        "html_url": html_url or f"https://github.com/LxveAce/cyber-controller/releases/tag/{tag}",
    }


@pytest.mark.parametrize("installed, tags, expected", [
    ("1.0.0", [], 0),
    ("1.0.0", ["1.0.0"], 0),
    ("1.0.0", ["v1.0.0"], 0),
    ("1.0.0", ["v2.0.0"], 1),
    ("v1.0.0", ["2.0.0"], 1),
    ("1.0.0", ["2.0.0", "3.0.0"], 2),
    ("1.0.0", ["v2.0.0", "v3.0.0", "v1.0.0"], 2),
    ("1.5.0", ["1.4.0", "1.5.0", "1.6.0"], 1),
    ("2.0.0", ["1.0.0", "1.9.0"], 0),
])
def test_behind_count(installed, tags, expected):
    assert updater.behind_count(installed, tags) == expected


# State pairs the suppression flag with the release gap at dismissal.
@pytest.mark.parametrize("suppressed, at_behind, behind, expected", [
    (False, 0, 0, False),
    (True, 5, 0, False),
    (False, 0, 1, True),
    (True, 1, 1, False),
    (True, 2, 1, False),
    (True, 0, 1, True),
    (False, 3, 1, True),
    (False, 0, 2, True),
    (True, 1, 2, True),
    (True, 2, 2, True),  # A gap of two always prompts.
    (True, 5, 2, True),
    (True, 1, 3, True),
    (True, 3, 3, True),
])
def test_should_prompt(suppressed, at_behind, behind, expected):
    state = {"suppressed": suppressed, "suppressed_at_behind": at_behind}
    assert updater.should_prompt(state, behind) is expected


def test_should_prompt_narrative_1_0_to_2_0_to_3_0():
    """A second release makes the prompt eligible again after dismissal."""
    installed = "1.0.0"
    fresh = {"suppressed": False, "suppressed_at_behind": 0}

    b1 = updater.behind_count(installed, ["2.0.0"])
    assert b1 == 1
    assert updater.should_prompt(fresh, b1) is True

    dismissed = {"suppressed": True, "suppressed_at_behind": b1, "dismissed_version": "2.0.0"}

    assert updater.should_prompt(dismissed, updater.behind_count(installed, ["2.0.0"])) is False

    b2 = updater.behind_count(installed, ["2.0.0", "3.0.0"])
    assert b2 == 2
    assert updater.should_prompt(dismissed, b2) is True


@pytest.mark.parametrize("state, force, expected", [
    ({"enabled": True}, False, True),
    ({"enabled": False}, False, False),
    ({"enabled": False}, True, True),
    ({}, False, True),
    ({"enabled": True, "suppressed": True}, False, True),
])
def test_should_auto_check(state, force, expected):
    assert updater.should_auto_check(state, force=force) is expected


def _patch_releases(monkeypatch, releases):
    monkeypatch.setattr(updater, "latest_releases", lambda timeout=updater.DEFAULT_TIMEOUT: releases)


def test_check_up_to_date(monkeypatch):
    _patch_releases(monkeypatch, [_rel("1.5.0"), _rel("1.4.0")])
    result = updater.check("1.5.0")
    assert result.status == updater.UP_TO_DATE
    assert result.behind == 0
    assert result.latest_tag == "1.5.0"


def test_check_newer_single(monkeypatch):
    _patch_releases(monkeypatch, [_rel("2.0.0"), _rel("1.5.0")])
    result = updater.check("1.5.0")
    assert result.status == updater.NEWER
    assert result.behind == 1
    assert result.latest_tag == "2.0.0"
    assert result.latest_url.endswith("/tag/2.0.0")
    assert updater.apply_update_url(result).endswith("/tag/2.0.0")


def test_check_newer_multiple(monkeypatch):
    _patch_releases(monkeypatch, [_rel("v3.0.0"), _rel("v2.0.0"), _rel("v1.0.0")])
    result = updater.check("1.0.0")
    assert result.status == updater.NEWER
    assert result.behind == 2
    assert result.latest_tag == "v3.0.0"


def test_check_ignores_drafts_and_prereleases(monkeypatch):
    _patch_releases(monkeypatch, [
        _rel("3.0.0", draft=True),
        _rel("2.5.0", prerelease=True),
        _rel("2.0.0"),
        _rel("1.0.0"),
    ])
    result = updater.check("1.0.0")
    assert result.status == updater.NEWER
    assert result.behind == 1
    assert result.latest_tag == "2.0.0"


def test_check_offline_on_network_failure(monkeypatch):
    def _boom(timeout=updater.DEFAULT_TIMEOUT):
        raise updater.UpdaterOffline("no network")
    monkeypatch.setattr(updater, "latest_releases", _boom)
    result = updater.check("1.5.0")
    assert result.status == updater.OFFLINE
    assert result.behind == 0
    assert result.latest_tag == ""


def test_check_offline_on_unexpected_payload(monkeypatch):
    # A non-list response causes latest_releases to raise UpdaterOffline.
    def _bad(timeout=updater.DEFAULT_TIMEOUT):
        raise updater.UpdaterOffline("unexpected releases payload (not a list)")
    monkeypatch.setattr(updater, "latest_releases", _bad)
    assert updater.check("1.0.0").status == updater.OFFLINE


def test_check_runs_regardless_of_suppression(monkeypatch):
    """Suppression affects only the prompt."""
    _patch_releases(monkeypatch, [_rel("2.0.0"), _rel("1.0.0")])
    suppressed_state = {"suppressed": True, "suppressed_at_behind": 1, "offline_error_suppressed": True}
    result = updater.check("1.0.0", suppressed_state)
    assert result.status == updater.NEWER
    assert result.behind == 1
    assert updater.should_prompt(suppressed_state, result.behind) is False


def test_offline_suppression_separate_from_version_suppression():
    state = {"suppressed": False, "suppressed_at_behind": 0, "offline_error_suppressed": True}
    assert updater.should_prompt(state, 1) is True
    state2 = {"suppressed": True, "suppressed_at_behind": 1, "offline_error_suppressed": False}
    assert updater.should_prompt(state2, 1) is False


def test_latest_releases_wraps_errors_as_offline(monkeypatch):
    """Callers handle fetch failures as UpdaterOffline."""
    from src.core import flash_core

    def _explode(*a, **k):
        raise OSError("connection refused")
    monkeypatch.setattr(flash_core._OPENER, "open", _explode)
    with pytest.raises(updater.UpdaterOffline):
        updater.latest_releases(timeout=0.01)


def test_releases_api_targets_allowlisted_host():
    """The releases endpoint must pass flash_core's SSRF allowlist (api.github.com)."""
    from src.core import flash_core
    assert flash_core._require_allowed_url(updater.RELEASES_API) == updater.RELEASES_API
