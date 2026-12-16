"""Aggregate privacy labels for offline authentication record inventories."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass


_CATEGORIES = ("eapol", "pmkid", "sae", "wps", "unknown")
_OUTCOMES = ("withheld", "redacted", "unknown")
_LABEL_FIELDS = frozenset({"category", "redaction"})


@dataclass(frozen=True)
class AuthPrivacySummary:
    records: int
    categories: dict[str, int]
    redaction_outcomes: dict[str, int]
    omitted_fields: int

    @property
    def status(self) -> str:
        return "unknown" if self.categories["unknown"] or self.redaction_outcomes["unknown"] else "summarized"

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "records": self.records,
            "categories": dict(self.categories),
            "redaction_outcomes": dict(self.redaction_outcomes),
            "omitted_fields": self.omitted_fields,
        }


def summarize_auth_records(records: Iterable[dict[str, object]]) -> AuthPrivacySummary:
    """Count recognized labels; discard every other field without reading its value."""
    categories = dict.fromkeys(_CATEGORIES, 0)
    outcomes = dict.fromkeys(_OUTCOMES, 0)
    total = omitted = 0
    for record in records:
        if type(record) is not dict:
            raise ValueError("Authentication records must be dictionaries.")
        category = record.get("category")
        outcome = record.get("redaction")
        categories[category if type(category) is str and category in categories else "unknown"] += 1
        outcomes[outcome if type(outcome) is str and outcome in outcomes else "unknown"] += 1
        omitted += sum(field not in _LABEL_FIELDS for field in record)
        total += 1
    return AuthPrivacySummary(total, categories, outcomes, omitted)
