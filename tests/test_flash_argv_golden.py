"""Compare per-chip command arguments and offsets, including the ESP32-C5 bootloader at
0x2000. Some profiles inherit flash_assets even though they normally use another backend.
Normalize paths for portability. Downloads and esptool are stubbed and no hardware is
used. Update only after a reviewed change.

    UPDATE_FLASH_GOLDEN=1 py -m pytest tests/test_flash_argv_golden.py -q
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

flash_core = pytest.importorskip("src.core.flash_core")
tool_process = pytest.importorskip("src.core.tool_process")

GOLDEN = Path(__file__).parent / "golden" / "flash_argv_golden.json"
CHIPS = ["esp32", "esp32s2", "esp32s3", "esp32c3", "esp32c6", "esp32c5", "esp8266"]
_PORT = "PORTX"
_APP = "APP.bin"
_BAUD = 921600


def _noop(*_a, **_k) -> None:
    return None


def _normalize(argv: list[str]) -> list[str]:
    out = []
    for tok in argv:
        if tok == sys.executable:
            out.append("<py>")
        else:
            out.append(tok)
    return out


def _capture_argv(prof, chip: str, mode: str, support) -> dict:
    captured: dict = {}
    real = flash_core._run_stream

    def _fake(argv, on_line):  # noqa: ANN001
        captured["argv"] = list(argv)
        return 0

    flash_core._run_stream = _fake  # type: ignore[assignment]
    try:
        prof.flash_assets(_PORT, chip, _APP, _noop, mode=mode, baud=_BAUD, support=support,
                          mark=tool_process._write_mark("a write of the test", lambda: True))
    except Exception as exc:  # record, never crash the snapshot
        return {"error": f"{type(exc).__name__}: {exc}"}
    finally:
        flash_core._run_stream = real  # type: ignore[assignment]
    return {"argv": _normalize(captured.get("argv", []))}


def _build_snapshot() -> dict:
    snap: dict = {}
    # Offsets are computed locally. Only the paths require a download.
    saved = {n: getattr(flash_core, n) for n in ("download_to", "download_and_extract", "_github_latest")}
    flash_core.download_to = lambda url, cache_dir, name, on_line: "<file>"  # type: ignore[assignment]
    flash_core.download_and_extract = lambda url, cache_dir, asset_name, member, on_line: "<file>"  # type: ignore[assignment]
    flash_core._github_latest = lambda api_url: ("v0.0.0", [])  # type: ignore[assignment]
    try:
        for pid in sorted(flash_core.PROFILES):
            prof = flash_core.PROFILES[pid]
            entry = {
                "image_model": prof.image_model,
                "supports_suicide": bool(prof.supports_suicide),
                "chips": {},
            }
            for chip in CHIPS:
                try:
                    app_off = prof.app_offset(chip)
                except Exception as exc:  # noqa: BLE001
                    app_off = f"ERR:{type(exc).__name__}"
                cell = {"app_offset": app_off, "app": _capture_argv(prof, chip, "app", None)}

                try:
                    support = prof.support_files(chip, "CACHE", _noop)
                except Exception as exc:  # noqa: BLE001
                    cell["full"] = {"support_error": f"{type(exc).__name__}: {exc}"}
                else:
                    if support:
                        cell["support_offsets"] = sorted(support.keys())
                        cell["full"] = _capture_argv(prof, chip, "full", support)
                    else:
                        cell["full"] = {"support": None}  # Merged images need no support files.
                entry["chips"][chip] = cell
            snap[pid] = entry
    finally:
        for name, val in saved.items():
            setattr(flash_core, name, val)
    return snap


def test_flash_argv_golden() -> None:
    current = _build_snapshot()

    if os.environ.get("UPDATE_FLASH_GOLDEN"):
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        pytest.skip(f"golden regenerated at {GOLDEN}")

    assert GOLDEN.exists(), (
        f"golden missing; regenerate with UPDATE_FLASH_GOLDEN=1 ({GOLDEN})"
    )
    expected = json.loads(GOLDEN.read_text(encoding="utf-8"))

    assert set(current) == set(expected), (
        f"profile set changed: added={sorted(set(current) - set(expected))} "
        f"removed={sorted(set(expected) - set(current))}"
    )
    for pid in sorted(expected):
        assert current[pid] == expected[pid], (
            f"flash surface changed for profile '{pid}':\n"
            f"  expected={json.dumps(expected[pid], sort_keys=True)}\n"
            f"  current ={json.dumps(current[pid], sort_keys=True)}"
        )


#: What esptool 5 calls the words of the golden file that it renamed (``esptool/cli_util.py`` of
#: 5.3.0). The golden file has them the way the app writes them, which esptool 4 is handed.
RENAMED_IN_5 = {"write_flash": "write-flash", "--flash_size": "--flash-size",
                "--flash_freq": "--flash-freq", "--flash_mode": "--flash-mode",
                "default_reset": "default-reset", "hard_reset": "hard-reset"}


def _as_esptool_5_names_it(node):
    if isinstance(node, dict):
        return {key: _as_esptool_5_names_it(value) for key, value in node.items()}
    if isinstance(node, list):
        return [RENAMED_IN_5.get(item, item) if isinstance(item, str)
                else _as_esptool_5_names_it(item) for item in node]
    return node


def test_esptool_5_is_handed_the_same_commands_in_its_own_names(monkeypatch) -> None:
    """Read the same fixture with esptool 5 spellings."""
    expected = json.loads(GOLDEN.read_text(encoding="utf-8"))
    monkeypatch.setattr(flash_core, "esptool_major", lambda: 5)

    current = _build_snapshot()

    assert current == _as_esptool_5_names_it(expected)
    handed = {word for profile in current.values() for cell in profile["chips"].values()
              for mode in ("app", "full") for word in cell[mode].get("argv", [])}
    assert not handed & set(RENAMED_IN_5), "an old name went to esptool 5"
    assert {"write-flash", "--flash-size", "default-reset", "hard-reset"} <= handed
    assert current != expected, "and esptool 4 is handed something else"
