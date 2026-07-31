"""Pass a shared object between views without Qt or side effects. A FlowIntent
holds nav_model keys (surface_key and sub_view) and a reference to the target,
capture or port. Never copy the object or pass widgets. The action names the
destination method that main_window.dispatch_intent calls with object_ref.

* ``auto`` defaults False = navigate + deliver only. A True intent MAY additionally trigger the
  action, but any device send still routes through the EXISTING guarded path — a FlowIntent never
  introduces a new send path and never auto-arms.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional


@dataclass(frozen=True)
class FlowIntent:
    """Immutable request to another view."""

    surface_key: str
    action: str = ""
    object_ref: object = None
    sub_view: Optional[str] = None
    auto: bool = False


def is_routable(intent: "FlowIntent", visible_keys: Iterable[str]) -> bool:
    """Require a nonempty destination in *visible_keys*. Use the rail's
    ``nav_model.visible_nav(caps)`` keys plus settings so the dispatcher ignores
    destinations without a provider.
    """
    return bool(intent.surface_key) and intent.surface_key in set(visible_keys)
