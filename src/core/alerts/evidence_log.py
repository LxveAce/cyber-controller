"""Local alert evidence and redacted interchange."""

import json
import shutil
import stat
from collections.abc import Iterator
from pathlib import Path

from src.core.field.alert import Alert
from src.core.field.files import LineBuffer, append_private_lines


_MAX_LINE = 65536


class EvidenceLog:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.errors = 0
        self.dropped = 0
        self.saved = 0

    def _size(self) -> int:
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return 0
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("expected a private evidence file")
        return info.st_size

    def entries(self) -> Iterator[Alert]:
        """Read complete records in append order, including after an interrupted write."""
        size = self._size()
        lines = LineBuffer(_MAX_LINE)
        for offset in range(0, size, _MAX_LINE):
            # The Windows writer needs exclusive access while a reader pauses between rows.
            with self.path.open("rb") as stream:
                stream.seek(offset)
                chunk = stream.read(min(_MAX_LINE, size - offset))
            for line in lines.feed(chunk):
                try:
                    yield Alert.from_json(json.loads(line))
                except (ValueError, RecursionError):
                    continue

    def append(self, alert: Alert) -> bool:
        try:
            directory = self.path.parent
            probe = directory
            while probe != probe.parent and not probe.exists():
                probe = probe.parent
            if shutil.disk_usage(probe).free < 32 * 1024 * 1024:
                self.dropped += 1
                return False
            line = json.dumps(alert.to_json(), ensure_ascii=True, allow_nan=False, separators=(",", ":"))
            if len(line) > _MAX_LINE:
                raise ValueError("evidence line too large")
            if self._size():
                with self.path.open("rb") as stream:
                    stream.seek(-1, 2)
                    if stream.read(1) != b"\n":
                        line = "\n" + line
            append_private_lines(self.path, [line])
            self.saved += 1
            return True
        except (OSError, TypeError, ValueError):
            self.errors += 1
            return False


def read_jsonl(text: str) -> list[Alert]:
    if len(text) > 32 * 1024 * 1024:
        raise ValueError("evidence file too large")
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        if len(line) > _MAX_LINE:
            raise ValueError("evidence line too large")
        rows.append(Alert.from_json(json.loads(line)))
    return rows


def export_redacted(rows: list[Alert], keep_addresses: bool = False) -> str:
    lines = []
    for alert in rows:
        row = alert.to_json()
        if not keep_addresses:
            row["key"] = "redacted"
            row["name"] = ""
            row["receiver"] = None
            row["sources"] = []
            row["evidence"] = ["redacted"]
        lines.append(json.dumps(row, ensure_ascii=True, allow_nan=False, separators=(",", ":")))
    return "\n".join(lines) + ("\n" if lines else "")
