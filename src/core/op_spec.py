"""Derive OperationDetail help, modes and command text from the connected firmware's CommandInfo
without Qt or device access. Use safety.classify for the help label so it agrees with
enforcement. The guarded send (``safety.classify`` + ``tx_hard_block`` two-factor arm +
confirm) stays exactly where it is in ``operate_tab._send``.
"""
from __future__ import annotations

import re
from typing import Any

from src.core import safety
from src.core.placeholders import placeholder_tokens, sanitize_arg, substitute_tokens


def op_help_spec(ci: Any) -> dict:
    """The HelpSheet spec for a command: what it does, the args it takes, and its danger label.

    Danger is the authoritative :func:`safety.classify` verdict (not the raw catalog field), so the
    help sheet reads the same class the send path enforces (``""`` / ``lab-only`` / ``illegal-tx``).
    """
    name = (getattr(ci, "name", "") or "").strip()
    return {
        "title": name,
        "description": (getattr(ci, "description", "") or "").strip(),
        "args": (getattr(ci, "args", "") or "").strip(),
        "danger": safety.classify(name, ci),
    }


def pretty_label(ci: Any) -> str:
    """Display fallback for commands without a description. Remove ``<...>`` and ``[...]``
    tokens and flag arguments before title-casing. Only the raw name reaches op_command and
    the send path.
    """
    name = (getattr(ci, "name", "") or "").strip()
    if not name:
        return "?"
    cleaned = re.sub(r"[<\[][^>\]]*[>\]]", " ", name)      # <mac>, [idx] -> gone
    cleaned = re.sub(r"(?:^|\s)-\S+", " ", cleaned)         # -t, -b flags -> gone
    words = [w for w in re.split(r"[\s_-]+", cleaned) if w]
    if not words:
        return name
    text = " ".join(words)
    return text[:1].upper() + text[1:]


def op_modes(ci: Any) -> list[str]:
    """Offer Run for commands without arguments and Manual for operator input. Do not invent
    presets the firmware catalog lacks.
    """
    return ["Manual"] if (getattr(ci, "args", "") or "").strip() else ["Run"]


def op_command(ci: Any, arg: str = "") -> str:
    """Build the same line as the Devices terminal. Replace ``<...>`` tokens in occurrence order
    with substitute_tokens. A single token takes the whole argument. With several tokens the
    last takes the remainder, preserving spaces. Return an empty string for incomplete input
    so the guarded send skips partial commands and literal placeholders.

    For plain commands return the verb alone or with its argument. If the argument already
    starts with the verb, use it verbatim to avoid duplication.

    Pure string-building only. The guarded send (``safety.classify`` + ``tx_hard_block``
    two-factor arm + confirm) still authorizes the write in ``operate_tab._send``; this only
    shapes the string.
    """
    name = (getattr(ci, "name", "") or "").strip()
    arg = (arg or "").strip()
    tokens = placeholder_tokens(name)
    if tokens:
        n = len(tokens)
        # One arg field -> one value per placeholder occurrence (the last absorbs any remainder).
        parts = arg.split(None, n - 1) if arg else []
        values = [sanitize_arg(v) for v in parts]
        if len(values) < n or any(v == "" for v in values):
            # Not every placeholder is filled -> "" so the guarded send no-ops, mirroring the
            # Devices terminal's blank-field cancel. Never emit a literal "<path>" or a dangling
            # half-command, and never StopIteration in substitute_tokens (values are complete here).
            return ""
        return substitute_tokens(name, values)
    if not arg:
        return name
    if arg == name or arg.startswith(name + " "):
        return arg
    return f"{name} {arg}"
