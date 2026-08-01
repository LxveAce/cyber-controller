"""Resolve ``<...>`` placeholders in firmware CommandInfo templates without Qt. The Devices
terminal and Operate console must produce byte-identical lines for the same input. Both use
the same token pattern, sanitizer and substitution in occurrence order.
"""
from __future__ import annotations

import re

PLACEHOLDER_RE = re.compile(r"<([^>]+)>")


def placeholder_tokens(cmd: str) -> "list[str]":
    """The ``<...>`` placeholder names in *cmd*, in order, duplicates kept (e.g. ``['v', 'v']``)."""
    return PLACEHOLDER_RE.findall(cmd)


def sanitize_arg(value: str) -> str:
    """Clean a user-entered argument: strip, drop control chars + DEL, strip angle brackets (so a
    value can't smuggle a new ``<token>``), cap at 64 chars (mirrors ``action_resolver``)."""
    value = value.strip()
    value = "".join(ch for ch in value if ch >= " " and ch != "\x7f")
    return value.replace("<", "").replace(">", "")[:64]


def substitute_tokens(cmd: str, values: "list[str]") -> str:
    """Occurrence-ordered substitution: replace each ``<...>`` with the next value (handles a
    repeated token like ``<v> <v>``). The caller supplies at least one value per token."""
    it = iter(values)
    return PLACEHOLDER_RE.sub(lambda _: next(it), cmd)
