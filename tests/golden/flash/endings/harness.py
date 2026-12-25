from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from src.core import tool_process

ENDS = ("not started", "stopped before the start", "another board", "silent", "cancelled",
        "timed out", "output held", "raises")


@dataclass(frozen=True)
class Run:
    lines: tuple[str, ...]
    end: int | str
    gone: bool = True
    leaves: int | None = None


class FakeRunner:
    def __init__(self, *runs: Run, cancel: Callable[[], object] = lambda: None) -> None:
        self._runs = iter(runs)
        self._cancel = cancel
        self._same = True
        self.started: list[list[str]] = []
        self.limits: list[float | None] = []

    def same_board(self) -> bool:
        return self._same

    def __call__(self, command, on_line, *, echo, name, silence, env=None, whole=None) -> int:
        self.limits.append(whole)
        tool_process._refuse_a_stale_mark(command)
        run = next(self._runs)
        names = tool_process._as_names(command)

        def say(line):
            kind = type(line)
            for path, short in names:
                line = line.replace(path, short)
            on_line(kind(line))

        if run.end == "another board":
            self._same = False
        if run.end == "stopped before the start":
            self._cancel()
        if tool_process.stop_asked() or run.end == "stopped before the start":
            return tool_process.not_started_cancelled(say, name)
        tool_process.check_port()
        say(tool_process.CommandEcho(echo))
        tool_process.check_port()
        if tool_process.stop_asked():
            return tool_process.not_started_cancelled(say, name)
        if mark := tool_process._mark_of(command):
            mark._spend()
        if run.end == "not started":
            say(tool_process.RunnerNotice("[error] Program not found"))
            return tool_process.NOT_STARTED

        self.started.append(list(command))
        if run.leaves is not None:
            Path(command[-1]).write_bytes(bytes(run.leaves))
        for line in run.lines:
            say(line)
        if run.end == "raises":
            raise RuntimeError("Runner failure")
        if run.end == "silent":
            return tool_process.ended_silent(say, name, silence, gone=run.gone)
        if run.end == "timed out":
            if whole is None:
                pytest.fail("A timed out run needs a whole-run limit")
            return tool_process.ended_timed_out(say, name, whole, gone=run.gone)
        if run.end == "cancelled":
            self._cancel()
            return tool_process.ended_cancelled(say, name, gone=run.gone)
        if run.end == "output held":
            note = "" if run.gone else " " + tool_process._not_seen_gone()
            say(tool_process.RunnerNotice(
                f"{tool_process.ENDED_MARK}{name} finished, but something it started kept its "
                f"output open, so the app ended it.{note}"))
            return tool_process.OUTPUT_HELD
        if not isinstance(run.end, int):
            pytest.fail(f"Unexpected ending {run.end!r}")
        if not run.gone:
            say(tool_process.RunnerNotice(f"[note] {tool_process._not_seen_gone()}"))
        return run.end


@dataclass(frozen=True)
class Ended:
    gave: dict
    last_said: tuple[int, str] | None


@dataclass(frozen=True)
class Case:
    run: Run | None
    drive: Callable[[pytest.MonkeyPatch, Path], Ended]
