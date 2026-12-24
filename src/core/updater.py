"""Check GitHub for newer published releases and return a browser link without downloading or
applying an update. The headless check uses flash_core's opener to restrict requests and
redirects to trusted GitHub hosts. Network and parse failures become UpdaterOffline.

Accept short release forms and compare full versions including prerelease stage and serial.
Prompt decisions need no network or Qt.
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from src.core import flash_core
from src.version import parse_recorded_version, parse_version

log = logging.getLogger(__name__)

# The dialog counts all newer releases. The latest endpoint returns only one.
RELEASES_API = "https://api.github.com/repos/LxveAce/cyber-controller/releases"
# Fallback deep-link when a specific release carries no html_url.
RELEASES_PAGE = "https://github.com/LxveAce/cyber-controller/releases"
# The releases endpoint returns 30 rows unless asked for another page size.
RELEASES_PAGE_SIZE = 30
MAX_RELEASE_ITEMS = 300
# The only release links the desktop update dialog and its browser handoff are ever handed:
# the repository releases page itself, or one of its tag pages. Anything else in the metadata
# falls back to RELEASES_PAGE. The character policy is checked on the ORIGINAL string before
# any parsing, because urlsplit silently strips ASCII controls and some whitespace, which
# would let a link carrying them pass the parsed checks and be returned raw.
_RELEASES_HOST = "github.com"
_RELEASES_PATH = "/LxveAce/cyber-controller/releases"
_RELEASE_TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_HISTORICAL_VERSION = re.compile(
    r"(\d+\.\d+(?:\.\d+)?)(?:-(alpha|beta|rc)(?:\.?([0-9]+))?)?(?:\+[A-Za-z0-9.-]+)?\Z")
_LINK_CHARS = re.compile(r"[A-Za-z0-9:/._-]+\Z")     # every canonical release link, nothing else

DEFAULT_TIMEOUT = 6.0

# The releases-list document is read under a fixed byte bound. One page of the live endpoint is
# a few hundred kilobytes; a document beyond this limit is refused as an offline result rather
# than buffered and parsed.
MAX_RELEASES_BYTES = 8 * 1024 * 1024

UP_TO_DATE = "UP_TO_DATE"
NEWER = "NEWER"
OFFLINE = "OFFLINE"


class UpdaterOffline(Exception):
    """Raised by :func:`latest_releases` on ANY network/parse failure (treated as 'offline')."""


@dataclass
class CheckResult:
    """Outcome of a version check. ``latest_tag``/``latest_url`` are '' when unknown/offline."""

    status: str                    # UP_TO_DATE | NEWER | OFFLINE
    latest_tag: str = ""
    latest_url: str = ""
    behind: int = 0
    tags: list[str] = field(default_factory=list)


def now_iso() -> str:
    """UTC ISO-8601 timestamp (seconds precision) for last_check_iso bookkeeping."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class ReleaseLimitExceeded(ValueError):
    """The release list cannot be checked within the transfer limits."""


def release_pages(url: str, fetch: Callable[[str, int], tuple[bytes, str]],
                  budget: int, max_items: int) -> list[dict]:
    releases = []
    for page in range(1, 1 + (max_items + RELEASES_PAGE_SIZE - 1) // RELEASES_PAGE_SIZE):
        query = urllib.parse.urlencode({"per_page": RELEASES_PAGE_SIZE, "page": page})
        raw, links = fetch(f"{url}?{query}", budget)
        budget -= len(raw)
        if budget < 0:
            raise ReleaseLimitExceeded("releases payload exceeds byte limit")
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, list):
            raise ValueError("unexpected releases payload (not a list)")
        releases.extend(data)
        if len(releases) > max_items:
            raise ReleaseLimitExceeded("release count limit exceeded")
        # Use the relation only. Build every request from the same trusted endpoint.
        if not re.search(r';\s*rel="next"', links):
            return releases
    raise ReleaseLimitExceeded("release page limit exceeded")


def latest_releases(timeout: float = DEFAULT_TIMEOUT) -> list[dict]:
    """GET the GitHub releases list for the repo. Raise :class:`UpdaterOffline` on any failure.

    Reuses flash_core's SSRF guard + redirect-allowlisted opener so the fetch (and any redirect)
    can only ever reach the trusted GitHub host set. At most :data:`MAX_RELEASES_BYTES` plus one
    byte are ever read; a longer document is refused as offline, never parsed.
    """
    deadline = time.monotonic() + timeout

    def fetch(url, budget):
        flash_core._require_allowed_url(url)
        req = urllib.request.Request(url, headers=flash_core._UA)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise UpdaterOffline("release check timed out")
        with flash_core._OPENER.open(req, timeout=remaining) as resp:
            return resp.read(budget + 1), getattr(resp, "headers", {}).get("Link", "")

    try:
        return release_pages(RELEASES_API, fetch, MAX_RELEASES_BYTES, MAX_RELEASE_ITEMS)
    except UpdaterOffline:
        raise
    except Exception as exc:
        raise UpdaterOffline(str(exc)) from exc


def _published_releases(releases: list[dict], installed: str = "0.0.0") -> list[dict]:
    """Keep releases on the channel this build can be offered."""
    current = _version_key(installed)
    out: list[dict] = []
    for rel in releases:
        if not isinstance(rel, dict):
            raise ValueError("release row is not an object")
        if rel.get("draft"):
            continue
        tag = rel.get("tag_name")
        if not isinstance(tag, str) or not tag:
            raise ValueError("release row has no version tag")
        key = _version_key(tag)
        prerelease = bool(rel.get("prerelease")) or key[3] < 3
        if prerelease and (current[3] == 3 or key[:3] != current[:3] or key[3] == 3):
            continue
        out.append(rel)
    return out


def release_tags(releases: list[dict], installed: str = "0.0.0") -> list[str]:
    """Tags of published releases eligible for the running build."""
    return [str(r["tag_name"]) for r in _published_releases(releases, installed)]


def _version_key(version: str) -> tuple[int, int, int, int, int]:
    """Parse a release input, including the short forms kept for older callers."""
    bare = version.removeprefix("v")
    try:
        return parse_recorded_version(bare)
    except ValueError:
        match = _HISTORICAL_VERSION.fullmatch(bare)
        if match is None:
            raise
        number, stage, serial = match.groups()
        if number.count(".") == 1:
            number += ".0"
        canonical = number if stage is None else f"{number}-{stage}.{serial or '0'}"
        return parse_version(canonical)


def behind_count(installed: str, tags: list[str]) -> int:
    """Number of tags strictly newer than *installed* (see :func:`_version_key`)."""
    current = _version_key(installed)
    return sum(1 for tag in tags if (key := _version_key(tag)) > current
               and (key[3] == 3 or (current[3] < 3 and key[:3] == current[:3])))


def release_page_url(html_url: object) -> str:
    """Return the unchanged HTTPS releases page for this repository or its /tag/<tag> link.
    Otherwise return RELEASES_PAGE. Before parsing require a string with only letters, digits
    and ``:/._-`` so controls, DEL and whitespace cannot disappear during parsing. Require
    github.com exactly, a plain tag if present and no userinfo, port, query or fragment.
    """
    if not isinstance(html_url, str) or not html_url:
        return RELEASES_PAGE
    if not _LINK_CHARS.match(html_url):
        return RELEASES_PAGE
    try:
        parts = urllib.parse.urlsplit(html_url)
    except ValueError:
        return RELEASES_PAGE
    if parts.scheme != "https" or parts.netloc != _RELEASES_HOST:
        return RELEASES_PAGE
    if parts.query or parts.fragment or "\\" in html_url:
        return RELEASES_PAGE
    if parts.path == _RELEASES_PATH:
        return html_url
    prefix = _RELEASES_PATH + "/tag/"
    if parts.path.startswith(prefix) and _RELEASE_TAG.match(parts.path[len(prefix):]):
        return html_url
    return RELEASES_PAGE


def _newest_release(releases: list[dict], installed: str = "0.0.0") -> dict | None:
    """The newest published release this build can be offered, or None."""
    best_rel: dict | None = None
    best_ver: tuple[int, ...] | None = None
    for rel in _published_releases(releases, installed):
        ver = _version_key(str(rel.get("tag_name")))
        if best_ver is None or ver > best_ver:
            best_ver, best_rel = ver, rel
    return best_rel


def _newest(releases: list[dict], installed: str = "0.0.0") -> tuple[str, str]:
    """Return (tag, html_url) of the newest published release, or ('', '') if none."""
    best_rel = _newest_release(releases, installed)
    if best_rel is None:
        return "", ""
    return str(best_rel.get("tag_name") or ""), release_page_url(best_rel.get("html_url"))


def check(installed: str, settings_updates: Mapping[str, Any] | None = None,
          timeout: float = DEFAULT_TIMEOUT) -> CheckResult:
    """Return CheckResult with OFFLINE for network failure, NEWER for any newer published
    release or UP_TO_DATE otherwise. Keep settings_updates for compatibility. Only
    should_prompt considers suppression.
    """
    try:
        releases = latest_releases(timeout)
    except UpdaterOffline as exc:
        log.debug("update check offline: %s", exc)
        return CheckResult(status=OFFLINE)
    try:
        tags = release_tags(releases, installed)
        behind = behind_count(installed, tags)
        latest_tag, latest_url = _newest(releases, installed)
    except ValueError:
        return CheckResult(status=OFFLINE)
    status = NEWER if behind >= 1 else UP_TO_DATE
    return CheckResult(status=status, latest_tag=latest_tag, latest_url=latest_url,
                       behind=behind, tags=tags)


def should_prompt(state: Mapping[str, Any], behind: int) -> bool:
    """Never prompt when up to date. Always prompt at least two releases behind. One release
    behind, honor suppression only if the user dismissed at least that gap.
    """
    if behind < 1:
        return False
    suppressed_at = int(state.get("suppressed_at_behind", 0) or 0)
    if behind >= 2 and behind > suppressed_at:
        return True
    suppressed = bool(state.get("suppressed", False))
    if suppressed and behind < 2 and behind <= suppressed_at:
        return False
    return True


def should_auto_check(state: Mapping[str, Any], force: bool = False) -> bool:
    """Forced checks always run. Automatic checks require updates.enabled. Suppression affects
    only the prompt.
    """
    if force:
        return True
    return bool(state.get("enabled", True))


def apply_update_url(result: CheckResult) -> str:
    """Return the release page for the caller to open."""
    return result.latest_url or RELEASES_PAGE
