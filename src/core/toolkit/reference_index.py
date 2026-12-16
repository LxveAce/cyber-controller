"""Search local references. Support and verification are supplied claims only.

HTTPS citations are display text. The index never resolves or opens them.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Literal, get_args
from urllib.parse import urlsplit


Kind = Literal["board", "accessory", "tool"]
Support = Literal["native", "library", "external", "device", "unknown"]

_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_CITATION = re.compile(
    rf"https://(?:{_LABEL}\.)+[a-z]{{2,63}}(?:/[a-z0-9._~+/-]*)?(?:#[a-z0-9._~-]+)?",
    re.ASCII | re.IGNORECASE,
)
_EXECUTABLE = re.compile(r"\.(?:exe|cmd|bat|ps1|sh|msi|com|vbs)\b", re.IGNORECASE)
_ACTIVE_TEXT = re.compile(
    r"[<>`$|;\\]|&&|//|\b[a-z][a-z0-9+.-]*:\S|\b(?:javascript|data|vbscript|file)\s*:"
    r"|(?:^|\s)(?:\.{0,2}/\S|--?[a-z])"
    r"|\b(?:cmd|pwsh|bash|sh|curl|wget|sudo)\s+|\bpowershell\s+(?!\d)"
    r"|\b(?:python[\d.]*|node|ruby|perl)\s+\S+\.(?:py|js|rb|pl)\b"
    r"|\b(?:pip3?|npm|apt|brew)\s+(?:install|run)\b|\bgit\s+clone\b",
    re.IGNORECASE,
)


def _check_text(value: str) -> None:
    if (
        type(value) is not str
        or not value
        or value != value.strip()
        or not value.isprintable()
        or _EXECUTABLE.search(value)
        or _ACTIVE_TEXT.search(value)
    ):
        raise ValueError("Use plain reference text without links or commands")


def _check_citation(url: str) -> None:
    if (
        type(url) is not str
        or not _CITATION.fullmatch(url)
        or _EXECUTABLE.search(urlsplit(url).path)
    ):
        raise ValueError("Expected an HTTPS document citation")


@dataclass(frozen=True, slots=True, kw_only=True)
class ReferenceEntry:
    kind: Kind
    name: str
    description: str
    source_url: str
    support: Support = "unknown"
    prerequisites: tuple[str, ...] = ()
    revision: str | None = None
    revision_verified: bool = False
    evidence_date: date | None = None
    licence_url: str | None = None
    licence_verified: bool = False

    def __post_init__(self) -> None:
        if type(self.kind) is not str or self.kind not in get_args(Kind):
            raise ValueError("Unknown reference kind")
        if type(self.support) is not str or self.support not in get_args(Support):
            raise ValueError("Unknown support category")
        if type(self.prerequisites) is not tuple:
            raise ValueError("Prerequisites must be a tuple of labels")
        for value in (self.name, self.description, *self.prerequisites):
            _check_text(value)
        if self.revision is not None:
            _check_text(self.revision)
        if self.evidence_date is not None and type(self.evidence_date) is not date:
            raise ValueError("Evidence needs a calendar date")
        if type(self.revision_verified) is not bool or type(self.licence_verified) is not bool:
            raise ValueError("Verification flags must be boolean")
        if self.revision_verified and self.revision is None:
            raise ValueError("A verified revision needs a revision label")
        if self.licence_verified and self.licence_url is None:
            raise ValueError("A verified licence needs a citation")
        _check_citation(self.source_url)
        if self.licence_url is not None:
            _check_citation(self.licence_url)

    def _search_text(self) -> str:
        return " ".join((
            self.kind, self.name, self.description, self.support, *self.prerequisites,
            self.revision or "", self.source_url, self.licence_url or "",
            self.evidence_date.isoformat() if self.evidence_date else "",
        )).casefold()


@dataclass(frozen=True, slots=True)
class ReferenceMatch:
    entry: ReferenceEntry
    issues: tuple[str, ...]


class ReferenceIndex:
    """Keep every supplied record in order, including names shared by revisions."""

    def __init__(self, entries: Iterable[ReferenceEntry]) -> None:
        rows = []
        for entry in entries:
            if type(entry) is not ReferenceEntry:
                raise ValueError("Expected a reference entry")
            rows.append((entry, entry._search_text()))
        self._rows = tuple(rows)

    def search(
        self,
        query: str,
        *,
        as_of: date,
        max_age_days: int,
        revision: str | None = None,
    ) -> tuple[ReferenceMatch, ...]:
        """Match all words. A requested revision annotates results without hiding them."""
        if type(as_of) is not date or type(max_age_days) is not int or max_age_days < 0:
            raise ValueError("Provide a date and a nonnegative evidence lifetime in days")
        if revision is not None:
            _check_text(revision)
        terms = query.casefold().split()
        matches = []
        for entry, text in self._rows:
            if not all(term in text for term in terms):
                continue
            issues = []
            if entry.kind == "board" or entry.revision is not None:
                if not entry.revision_verified:
                    issues.append("unverified_revision")
                if revision and entry.revision and revision.casefold() != entry.revision.casefold():
                    issues.append("wrong_revision")
            if entry.evidence_date is None:
                issues.append("undated_evidence")
            else:
                age = (as_of - entry.evidence_date).days
                if age < 0:
                    issues.append("future_evidence")
                elif age > max_age_days:
                    issues.append("stale_evidence")
            if not entry.licence_verified:
                issues.append("unverified_licence")
            matches.append(ReferenceMatch(entry, tuple(issues)))
        return tuple(matches)
