"""The app's log files. None is deleted by the app.

The log is written to one file. When that file is full it is set aside under its name with a
number after it, one more than the highest there, and a new file is begun. No other file is
renamed and none is removed.
"""
from __future__ import annotations

import logging
import os
import re
from typing import Optional


def _number(name: str, base: str) -> Optional[int]:
    """The number of the file *name* when it is a full file set aside from *base*, else None."""
    stem, ending = os.path.splitext(base)
    found = re.fullmatch(re.escape(stem) + "-([0-9]+)" + re.escape(ending), name)
    return int(found.group(1)) if found else None


class KeptLogHandler(logging.FileHandler):
    """Write the log to *filename*. A file that would pass *file_bytes* with the next line is
    set aside, and a new one is begun. A file that holds nothing yet takes any line."""

    def __init__(self, filename: str, file_bytes: int, encoding: Optional[str] = None):
        super().__init__(filename, mode="a", encoding=encoding)
        self.file_bytes = file_bytes

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = self.format(record) + self.terminator
            if self.stream is None:
                self.stream = self._open()
            size = self.stream.tell()
            if size and size + len(text) > self.file_bytes:
                self._set_aside()
            self.stream.write(text)
            self.flush()
        except Exception:
            self.handleError(record)

    def _set_aside(self) -> None:
        folder, base = os.path.split(self.baseFilename)
        stem, ending = os.path.splitext(base)
        highest = max((n for n in (_number(name, base) for name in os.listdir(folder))
                       if n is not None), default=0)
        self.stream.close()
        self.stream = None
        try:
            os.rename(self.baseFilename, os.path.join(folder, f"{stem}-{highest + 1}{ending}"))
        except OSError:
            pass  # another program holds the file: the lines go on in it, and the next tries again
        self.stream = self._open()
