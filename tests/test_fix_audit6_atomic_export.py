from __future__ import annotations

import json
import os


def test_export_captures_json_is_atomic_and_valid(tmp_path):
    from src.core import capture_export

    class _Cap:
        def to_dict(self):
            return {"ssid": "Net", "bssid": "aa:bb:cc:dd:ee:ff"}

    dest = tmp_path / "caps.json"
    dest.write_text("NOT JSON", encoding="utf-8")
    n = capture_export.export_captures_json([_Cap()], str(dest))
    assert n == 1
    parsed = json.loads(dest.read_text(encoding="utf-8"))
    assert parsed == [{"ssid": "Net", "bssid": "aa:bb:cc:dd:ee:ff"}]
    assert [p for p in os.listdir(tmp_path) if p.startswith(".cc-export-")] == []
