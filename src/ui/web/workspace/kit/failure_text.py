"""Where a failure happened, written as text fixed before any run, for the workspace's logs."""

from __future__ import annotations

import builtins
import sys
import traceback

_BUILT_IN = frozenset(item for item in vars(builtins).values()
                      if isinstance(item, type) and issubclass(item, BaseException))
# Where an exception's cause failed, kept as text in place of the cause itself.
_CARRIED = "_workspace_failure_where"


class _Where(str):
    """Text only `carrying` makes. A plain string under the same attribute name could have
    been filled from data by any exception, so `where` takes this exact type and no other."""
    __slots__ = ()


def where(error):
    """Where *error* and each exception it came from were raised, in text fixed before any run.

    A class is written as its nearest built-in ancestor, and a frame as the name its module was
    imported under and the line. No message, file path, function name or class of the app's own
    is written: each of those can be made at run time from what a board or the air supplied."""
    def frame_line(frame, line):
        name = frame.f_globals.get("__name__")
        module = sys.modules.get(name) if isinstance(name, str) else None
        spec = getattr(module, "__spec__", None)
        known = (spec is not None and spec.name == name and vars(module) is frame.f_globals
                 and all(part.isidentifier() for part in name.split(".")))
        return f"  {name}:{line}\n" if known else "  other code\n"

    parts = []
    while error is not None and len(parts) < 8:
        kind = next(item for item in type(error).__mro__ if item in _BUILT_IN)
        frames = "".join(frame_line(*item) for item in traceback.walk_tb(error.__traceback__))
        parts.append(f"{kind.__name__}\n{frames}")
        carried = getattr(error, _CARRIED, None)
        if type(carried) is _Where:
            parts.append(carried)
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return "raised while handling\n".join(parts) + ("more omitted\n" if error is not None else "")


def carrying(error, cause):
    """*error*, holding as text where *cause* failed, so it can be raised `from None` and a
    traceback printer never shows the cause's message. `from None` only hides the cause from
    the printer: `__context__` still holds it, so code that walks it must not write messages."""
    setattr(error, _CARRIED, _Where(where(cause)))
    return error
