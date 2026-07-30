"""Derive OperationDetail help, modes and command text from the connected firmware's CommandInfo
without Qt or device access. Use safety.classify for the help label so it agrees with
enforcement. The guarded send (``safety.classify`` + ``tx_hard_block`` two-factor arm +
confirm) stays exactly where it is in ``operate_tab._send``.
"""
from __future__ import annotations

from typing import Any

from src.core import safety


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


def op_modes(ci: Any) -> list[str]:
    """Offer Run for commands without arguments and Manual for operator input. Do not invent
    presets the firmware catalog lacks.
    """
    return ["Manual"] if (getattr(ci, "args", "") or "").strip() else ["Run"]


def op_command(ci: Any, arg: str = "") -> str:
    """Resolve the command string to send: the bare verb, or ``"verb <arg>"`` when an arg is given.

    This is the one place the ``operate_tab`` QInputDialog string-building lives, so the widget can
    stop hand-splicing verbs. If the operator's *arg* already begins with the verb (they retyped it,
    as the old dialog seeded), it is used verbatim — the verb is never doubled.
    """
    name = (getattr(ci, "name", "") or "").strip()
    arg = (arg or "").strip()
    if not arg:
        return name
    if arg == name or arg.startswith(name + " "):
        return arg
    return f"{name} {arg}"
