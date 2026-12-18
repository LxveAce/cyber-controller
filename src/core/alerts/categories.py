"""Alert category vocabulary and maker hints."""

import json
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

from src.core.oui import NoRegistration, Registration, lookup_registration
from src.core.resources import resource_path


@dataclass(frozen=True)
class MakerEvidence:
    outcome: Literal["matched", "ambiguous", "unknown"]
    reason: str
    registration: Registration | None = None
    category: str = ""
    confidence: str = "none"


@lru_cache(maxsize=1)
def _catalog() -> dict:
    path = resource_path("src", "config", "alerts", "categories.json")
    with open(path, encoding="utf-8") as stream:
        catalog = json.load(stream)
    # The client watch list uses substrings. Alerts require the entire registered name.
    families = {}
    shared = {name.casefold() for name in catalog["shared_makers"]}
    for row in catalog["maker_families"]:
        for registrant in row["registrants"]:
            name = registrant.casefold()
            if name in families and families[name]["category"] != row["category"]:
                shared.add(name)
            families[name] = row
    return {"categories": catalog["categories"], "families": families, "shared": shared}


def load_categories() -> list[dict]:
    return [row.copy() for row in _catalog()["categories"]]


def maker_evidence(address: str | None) -> MakerEvidence:
    """Explain what a public address contributes independently of names and payloads."""
    entry = lookup_registration(address)
    if isinstance(entry, NoRegistration):
        return MakerEvidence("unknown", entry.reason)

    block = f"{entry.prefix}/{len(entry.prefix) * 4}"
    source = f"{entry.source} {block} lists {entry.organization[:48].rstrip('.')}."
    catalog = _catalog()
    name = entry.organization.casefold()
    if name in catalog["shared"]:
        reason = f"{source} Shared across product families. Device unverified."
        return MakerEvidence("ambiguous", reason, entry)
    row = catalog["families"].get(name)
    if row is None:
        return MakerEvidence("unknown", f"{source} No family rule covers this name.", entry)
    reason = f"{source} Device and activity unverified."
    return MakerEvidence("matched", reason, entry, row["category"], row["confidence"])


def maker_hint(address: str | None) -> tuple[str, str, str] | None:
    evidence = maker_evidence(address)
    if evidence.outcome != "matched":
        return None
    return evidence.category, evidence.confidence, evidence.reason
