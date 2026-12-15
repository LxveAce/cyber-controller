"""Alert category vocabulary and maker hints."""

import json
from functools import lru_cache

from src.core.resources import resource_path


@lru_cache(maxsize=1)
def _catalog() -> dict:
    path = resource_path("src", "config", "alerts", "categories.json")
    with open(path, encoding="utf-8") as stream:
        return json.load(stream)


def load_categories() -> list[dict]:
    return [row.copy() for row in _catalog()["categories"]]


def maker_hint(address: str) -> tuple[str, str, str] | None:
    from src.core.oui import lookup_vendor, normalize_oui

    prefix = normalize_oui(address)
    if prefix is None:
        return None
    vendor = lookup_vendor(address)
    for row in _catalog()["maker_families"]:
        if row["contains"] in vendor.lower():
            return row["category"], row["confidence"], f"{vendor[:31]} OUI; product and activity unverified"
    if prefix in _catalog()["research_prefixes"]:
        return "flock", "low", "Research OUI; shared radio vendor possible"
    return None
