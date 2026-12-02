"""Read-only facts about the outside tool a selected firmware build needs."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

from src.core import flash_backends, qflipper_tool
from src.core.backends import adb_backend, rtl8720_backend


def _absolute(path: str | None) -> str:
    return str(Path(path).resolve()) if path else ""


def _selected(backend: str, raw: Mapping[str, Any]) -> tuple[str, str, str, str]:
    """Selected CLI path, its source, a GUI path, and a bad configured path."""
    if backend == "qflipper":
        found = qflipper_tool.find_qflipper()
        configured = os.environ.get("CC_QFLIPPER", "")
        bad = configured if configured and not os.path.isfile(configured) else ""
        gui = found.gui
        if not gui and found.cli:
            gui = qflipper_tool._first_existing(os.path.dirname(found.cli),
                                                qflipper_tool._GUI_NAMES)
        return found.cli or "", found.source, gui or "", bad
    if backend == "rtl8720":
        found = rtl8720_backend.find_ambd_tool() or ""
        configured = os.environ.get("CYBERC_AMEBAD_TOOL", "")
        bad = configured if configured and not os.path.isfile(configured) else ""
        if found and found == configured:
            source = "configured"
        elif found and os.path.dirname(found) in rtl8720_backend._realtek_tool_dirs():
            source = "tools/realtek" if os.path.basename(os.path.dirname(found)) == "realtek" else "tools"
        else:
            source = "PATH" if found else ""
        return found, source, "", bad
    if backend == "adb":
        found = adb_backend.find_adb() or ""
        configured = os.environ.get("CC_ADB", "")
        bad = configured if configured and not os.path.isfile(configured) else ""
        return found, "configured" if found and found == configured else "discovered", "", bad
    first = raw.get("nrf_dfu_tool") if backend == "nrf_dfu" else ""
    first = first if isinstance(first, str) else ""
    path = flash_backends.program(backend, first) or ""
    bad = first if first and not flash_backends.shutil.which(first) else ""
    source = "profile" if path and first and path == flash_backends.shutil.which(first) else "PATH"
    return path, source if path else "", "", bad


def for_profile(raw: Mapping[str, Any], build: str = "") -> dict[str, Any]:
    """The requirement of the backend the flash actually selects, without a process probe."""
    backend, _chip = flash_backends.backend_of(raw, build)
    if raw.get("id") == "rayhunter" and backend == "adb":
        return {"backend": backend, "requirements": [],
                "no_external_tool": "The Orbic card installs RayHunter over the network. "
                                    "Its retained legacy install uses adb."}
    if backend == "uf2":
        return {"backend": backend, "requirements": [{
            "id": "uf2_drive", "purpose": "Copy firmware to the board's UF2 bootloader drive",
            "backend": backend, "state": "needed", "path": "", "source": "",
            "version": "unknown", "compatibility": "not_applicable",
            "next_step": "Put this board in UF2 bootloader mode and select its drive."}],
            "no_external_tool": ""}
    record = flash_backends.BACKENDS.get(backend)
    if record is None or not record.tool:
        return {"backend": backend, "requirements": [],
                "no_external_tool": "No external tool is needed for this build."}
    path, source, gui, bad = _selected(backend, raw)
    state = "installed" if path else "missing"
    if backend == "qflipper" and not path and qflipper_tool.can_provision() and (
            os.environ.get("CC_QFLIPPER_AUTOFETCH", "").lower() in ("1", "true", "yes")):
        state = "configured_to_fetch"
    next_step = "Inspect this tool's version and retry inspection." if path else (
        f"Obtain {record.tool} from its project, put it on PATH, then retry inspection.")
    if bad:
        next_step = f"The configured path {bad} was not found. Correct it, then retry inspection."
    requirement = {
        "id": backend, "purpose": f"Flash this build with {record.label}", "backend": backend,
        "state": state, "path": _absolute(path), "source": source,
        "version": "unknown", "compatibility": "unknown", "next_step": next_step,
        "configured_path_missing": bad, "gui_path": _absolute(gui),
        "windows_dll_present": (os.path.isfile(os.path.join(os.path.dirname(path), "cygwin1.dll"))
                                if backend == "rtl8720" and os.name == "nt" and path else None),
    }
    return {"backend": backend, "requirements": [requirement], "no_external_tool": ""}
