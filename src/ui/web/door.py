"""Access declarations checked before the web app starts serving."""

import inspect
from dataclasses import dataclass
from pathlib import Path

from flask import Flask


class Undeclared(RuntimeError):
    """Registration does not say who may call a handler."""


class SetupOver(RuntimeError):
    def __init__(self, name):
        super().__init__(f"Cannot register {name}. Setup ends with create_app in src/ui/web/app.py.")


@dataclass(frozen=True)
class SignedIn:
    """A session of the current generation."""


@dataclass(frozen=True)
class Public:
    why: str

    def __post_init__(self):
        if not self.why.strip():
            raise Undeclared("Say why anyone may call this route.")


@dataclass(frozen=True)
class Ends:
    what: str

    def __post_init__(self):
        if not self.what.strip():
            raise Undeclared("Say what this event ends.")


@dataclass(frozen=True)
class Handshake:
    """Connect judges its own credentials."""


@dataclass(frozen=True)
class Farewell:
    """Disconnect releases resources even during shutdown."""


def describe(function):
    original = inspect.unwrap(function)
    code = getattr(original, "__code__", None)
    if code is None:
        return type(original).__qualname__
    path = Path(code.co_filename)
    if "src" in path.parts:
        path = Path(*path.parts[path.parts.index("src"):])
    return f"{original.__qualname__} ({path.as_posix()}:{code.co_firstlineno})"


class WebApp(Flask):
    def end_setup(self, sockets):
        sockets.end_setup()
