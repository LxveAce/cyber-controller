from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .scope import Scope

if TYPE_CHECKING:
    from .ports import Options

_PROFILES = {
    "polite": (8, 8.0, 1.5, 1),
    "normal": (32, 40.0, 1.0, 1),
    "fast": (128, 150.0, 0.5, 0),
}


@dataclass(frozen=True)
class Progress:
    kind: str
    address: str = ""
    port: int | None = None
    completed: int = 0
    total: int = 0
    detail: str = ""


class Control:
    def __init__(self) -> None:
        self._resume = asyncio.Event()
        self._resume.set()
        self._cancel = asyncio.Event()
        self._cancelled = False

    def pause(self) -> None:
        self._resume.clear()

    def resume(self) -> None:
        self._resume.set()

    def cancel(self) -> None:
        self._cancelled = True
        self._cancel.set()
        self._resume.set()

    async def wait_cancelled(self) -> None:
        await self._cancel.wait()

    async def checkpoint(self) -> None:
        await self._resume.wait()
        if self._cancelled:
            raise asyncio.CancelledError


def preview(scope: Scope, options: Options, started_by: str) -> str:
    parallel, rate, timeout, retries = _PROFILES[options.profile]
    return (
        f"Active inventory scan by {started_by}: {len(scope.addresses)} address(es) "
        f"[{', '.join(sorted(set(scope.classes.values())))}]; "
        f"TCP {','.join(map(str, options.ports)) or 'none'}; "
        f"UDP {','.join(map(str, options.udp_ports)) or 'none'}; "
        f"discovery={options.discover}, ICMP={options.icmp}, services={options.services}; "
        f"resolve_all={options.resolve_all}; "
        f"profile={options.profile} ({parallel} connections, {rate:g}/s, "
        f"{timeout:g}s timeout, {retries} retry); "
        f"top ports are an estimated order from registered service names; "
        f"excluded={','.join(scope.exclusions) or 'none'}; "
        f"authorization confirmation={'required' if scope.needs_consent else 'not required'}"
    )


class _Rate:
    def __init__(self, per_second: float) -> None:
        self._spacing = 1 / per_second
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def wait(self, control: Control) -> None:
        async with self._lock:
            await control.checkpoint()
            loop = asyncio.get_running_loop()
            delay = max(0.0, self._next - loop.time())
            if delay:
                await asyncio.sleep(delay)
            self._next = loop.time() + self._spacing
            await control.checkpoint()


class AdaptiveTimeout:
    def __init__(self, base: float) -> None:
        self.base = base
        self._rtt: float | None = None

    @property
    def current(self) -> float:
        if self._rtt is None:
            return self.base
        return min(self.base * 2, max(self.base / 2, self._rtt * 4))

    def observe(self, rtt: float) -> None:
        self._rtt = rtt if self._rtt is None else self._rtt * 0.75 + rtt * 0.25
