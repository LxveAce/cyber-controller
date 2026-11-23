"""A clock for a test of a limit held in time: it stays where it is until the test moves it."""
from __future__ import annotations


class HeldClock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now
