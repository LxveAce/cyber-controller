"""Run a receiver program with text output or a separate binary stream."""

import os
import time
from dataclasses import dataclass

from src.core import flash_core, tool_process
from src.core.field.files import LineBuffer


@dataclass(frozen=True)
class EndInfo:
    code: int
    seen_gone: bool
    ok: bool
    words: str
    dropped: int


def run_program(argv, *, on_line, on_bytes=None, should_cancel,
                start_tree=tool_process.OwnedTree) -> EndInfo:
    """Send lines without terminators. With on_bytes, only stderr supplies lines."""
    lines = LineBuffer(65536)

    def ending(code, seen_gone):
        end = flash_core.tool_ended(code, os.path.basename(argv[0]), seen_gone=seen_gone,
                                   on_port=False, writes_board=False)
        return EndInfo(code, seen_gone, end.ok, end.message, lines.dropped)

    def cancelled():
        return tool_process.stop_asked() or should_cancel()

    if cancelled():
        return ending(tool_process.CANCELLED, True)
    try:
        tree = start_tree(tool_process.Command(argv, tool_process.Touch.COMPUTER), None,
                          split=on_bytes is not None)
    except OSError:
        return ending(tool_process.NOT_STARTED, True)

    try:
        streams = [(tree.output, on_bytes)]
        if on_bytes is not None:
            streams.append((tree.error, None))
        deadline = None
        while True:
            if cancelled() and not tree.gone():
                code = tool_process.CANCELLED
                break
            code = tree.process.poll()
            if code is not None:
                if not streams:
                    break
                if deadline is None:
                    deadline = time.monotonic() + tool_process.LEFT_OPEN
                elif time.monotonic() >= deadline:
                    code = tool_process.OUTPUT_HELD
                    break

            active = []
            received = False
            for fd, binary in streams:
                chunk = tool_process.bytes_from(fd)
                if chunk is None:
                    active.append((fd, binary))
                    continue
                if chunk:
                    received = True
                    active.append((fd, binary))
                    if binary is not None:
                        binary(chunk)
                    else:
                        for line in lines.feed(chunk):
                            on_line(line)
                elif binary is None:
                    for line in lines.feed(b"\n"):
                        if line:
                            on_line(line)
            if not received and (active or code is None):
                time.sleep(0.02)
            streams = active
    finally:
        try:
            seen_gone = tree.gone() or tree.end()
        finally:
            tree.close()
    return ending(code, seen_gone)
