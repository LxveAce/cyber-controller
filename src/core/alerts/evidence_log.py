"""Local alert evidence and redacted interchange."""

import json
import shutil
from pathlib import Path

from src.core.field.alert import Alert
from src.core.field.files import append_private_lines


class EvidenceLog:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.errors = 0
        self.dropped = 0

    def append(self, alert: Alert) -> bool:
        try:
            directory = self.path.parent
            probe = directory
            while not probe.exists():
                probe = probe.parent
            if shutil.disk_usage(probe).free < 32 * 1024 * 1024:
                self.dropped += 1
                return False
            line = json.dumps(alert.to_json(), ensure_ascii=True, allow_nan=False, separators=(",", ":"))
            append_private_lines(self.path, [line])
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
        if len(line) > 65536:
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
