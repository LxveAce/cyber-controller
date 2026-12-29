"""Read-only facts about the outside tool a selected firmware build needs."""
from __future__ import annotations

import os
import re
import threading
from pathlib import Path
from typing import Any, Mapping

from src.core import flash_backends, qflipper_tool, tool_process
from src.core.backends import adb_backend, rtl8720_backend
from src.core.firmware.backend import FromTool, backends


def _absolute(path: str | None) -> str:
    return str(Path(path).resolve()) if path else ""


def _version(path: str, backend: str) -> tuple[str, str]:
    record = backends().get(backend)
    if record is None or not isinstance(record.version, FromTool):
        return "unknown", "No safe version command is known for this tool."
    name = os.path.basename(path).lower()
    program = name.removesuffix(".exe")
    forms = record.version.forms.get(program)
    if not forms:
        if backend == "qflipper" and program == "qflipper":
            return "unknown", ("The selected qFlipper program is windowed; "
                               "no version check was started.")
        return "unknown", "No safe version command is known for this selected program."

    stop = threading.Event()
    timer = threading.Timer(3, stop.set)
    timer.daemon = True
    reason = "The version command did not finish successfully."

    def heard(line: str) -> None:
        nonlocal remaining
        if remaining <= 0:
            return
        end = remaining
        remaining -= len(line) + 1
        # A cut through a suffix must not turn a release candidate into a final release.
        while 0 < end < len(line) and not line[end].isspace():
            end -= 1
        lines.append(line[:end])

    timer.start()
    try:
        with tool_process.for_work(stop), tool_process.off_the_port():
            for args in forms:
                seen = tool_process.Seen()
                lines: list[str] = []
                remaining = 8192
                code = tool_process.run(
                    tool_process.Command([path, *args], tool_process.Touch.COMPUTER),
                    heard, echo="$ " + " ".join(args), name=name, silence=3, seen=seen)
                if not seen.gone:
                    return "unknown", ("The version check ended, but the program may still "
                                       "be running.")
                if code is tool_process.NOT_STARTED:
                    return "unknown", "The version check could not start the program."
                if code is tool_process.OUTPUT_HELD:
                    break
                if isinstance(code, tool_process.Cut) or stop.is_set():
                    return "unknown", ("The version check timed out; the tool and its children "
                                       "were ended.")
                if code:
                    continue
                match = re.search(record.version.pattern, "\n".join(lines))
                if match:
                    return match.group(1), ""
                reason = "The tool gave no readable version."
    finally:
        timer.cancel()
    return "unknown", reason


def _compatibility(backend: str, path: str, version: str) -> tuple[str, str]:
    if version == "unknown":
        return "unknown", "The tool's command interface was not established."
    if backend == "qflipper":
        if version == "1.3.3":
            return "compatible", "The firmware command is documented for qFlipper-cli 1.3.3."
        return "unknown", "This qFlipper-cli version's firmware command has not been checked."
    if backend == "nrf_dfu":
        if "adafruit" in os.path.basename(path).lower():
            return "compatible", "The adafruit-nrfutil dfu serial command family is supported."
        if version.split(".", 1)[0] == "6":
            return "compatible", "The legacy nrfutil 6.x dfu usb-serial family is supported."
        if version.split(".", 1)[0] == "7":
            return "incompatible", "nrfutil 7 uses a different command interface."
    return "unknown", "No version compatibility rule is established for this tool."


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
            source = ("tools/realtek"
                      if os.path.basename(os.path.dirname(found)) == "realtek" else "tools")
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
    path, selected_name = flash_backends.program_choice(backend, first)
    path = path or ""
    bad = first if first and selected_name != first else ""
    source = "profile" if path and first and selected_name == first else "PATH"
    return path, source if path else "", "", bad


def for_profile(raw: Mapping[str, Any], build: str = "",
                *, check_versions: bool = False) -> dict[str, Any]:
    """The requirement of the backend the flash selects. Probe only when explicitly asked."""
    backend, _chip = flash_backends.backend_of(raw, build)
    if raw.get("id") == "rayhunter" and backend == "adb":
        return {"backend": backend, "requirements": [],
                "no_external_tool": "The Orbic card installs RayHunter over the network "
                                    "and needs no adb. Its retained legacy install uses adb."}
    if backend == "uf2":
        return {"backend": backend, "requirements": [{
            "id": "uf2_drive", "purpose": "Copy firmware to the board's UF2 bootloader drive",
            "backend": backend, "state": "needed", "path": "", "source": "",
            "version": "unknown", "compatibility": "not_applicable",
            "next_step": "Put this board in UF2 bootloader mode and select its drive."}],
            "no_external_tool": ""}
    record = flash_backends.BACKENDS.get(backend)
    if record is None:
        return {"backend": backend, "requirements": [], "no_external_tool": "",
                "unknown_tool": "The app does not know this backend's external tool."}
    if not record.tool:
        return {"backend": backend, "requirements": [],
                "no_external_tool": "No external tool is needed for this build."}
    path, source, gui, bad = _selected(backend, raw)
    state = "installed" if path else "missing"
    windows_dll_present = (os.path.isfile(os.path.join(os.path.dirname(path), "cygwin1.dll"))
                           if backend == "rtl8720" and os.name == "nt" and path else None)
    if windows_dll_present is False:
        state = "incomplete"
    if backend == "qflipper" and not path and qflipper_tool.can_provision() and (
            os.environ.get("CC_QFLIPPER_AUTOFETCH", "").lower() in ("1", "true", "yes")):
        state = "configured_to_fetch"
    next_step = "Inspect this tool's version and retry inspection." if path else (
        f"Obtain {record.tool} from its project, put it on PATH, then retry inspection.")
    if backend == "qflipper" and state == "configured_to_fetch":
        next_step = ("The Windows auto-fetch setting is configured for a future flash. "
                     "qFlipper-cli is not installed yet; retry inspection after that fetch.")
    elif backend == "qflipper" and not path:
        next_step = ("Install qFlipper-cli for this system from the Flipper project, "
                     "put it on PATH or set CC_QFLIPPER, then retry inspection.")
        if gui:
            next_step = ("The qFlipper GUI is here but cannot run the headless firmware command. "
                         + next_step)
    elif backend == "rtl8720" and windows_dll_present is False:
        next_step = ("Put cygwin1.dll beside the Realtek ImageTool. Set CYBERC_AMEBAD_TOOL "
                     "to its path or place both files in tools/realtek/, then retry inspection.")
    elif backend == "rtl8720" and not path:
        next_step = ("Obtain the Realtek AmebaD ImageTool from its project. Put it with "
                     "cygwin1.dll in tools/realtek/ or set CYBERC_AMEBAD_TOOL to its full "
                     "path, then retry inspection.")
    elif backend == "nrf_dfu" and not path:
        next_step = ("Obtain adafruit-nrfutil or legacy nrfutil 6.x from its project, put it "
                     "on PATH or name it with nrf_dfu_tool, then retry inspection.")
    if bad:
        next_step = f"The configured path {bad} was not found. Correct it, then retry inspection."
    version, version_reason = (
        _version(path, backend) if check_versions and path else
        ("unknown", "Run a version check to inspect this program." if path else
         "The program was not found."))
    compatibility, compatibility_reason = _compatibility(backend, path, version)
    if compatibility == "incompatible":
        next_step = "Install adafruit-nrfutil or legacy nrfutil 6.x, then retry inspection."
    requirement = {
        "id": backend, "purpose": f"Flash this build with {record.label}", "backend": backend,
        "state": state, "path": _absolute(path), "source": source,
        "version": version, "version_reason": version_reason,
        "compatibility": compatibility, "compatibility_reason": compatibility_reason,
        "next_step": next_step,
        "configured_path_missing": bad, "gui_path": _absolute(gui),
        "windows_dll_present": windows_dll_present,
    }
    return {"backend": backend, "requirements": [requirement], "no_external_tool": ""}


def legacy_rayhunter() -> dict[str, Any]:
    """The retained adb installer, separate from the active Orbic card."""
    return for_profile({"id": "rayhunter_legacy", "backend": "adb"})


def for_recon(engines: Mapping[str, Any]) -> dict[str, Any]:
    """Use ReconService.engines' selected Nmap path and observed version as its facts."""
    nmap = engines["nmap"]
    found = nmap["available"]
    return {
        "nmap": {"id": "nmap", "state": "installed" if found else "missing",
                 "path": nmap["path"], "version": nmap["version"] or "unknown",
                 "compatibility": "unknown",
                 "next_step": ("Use this Nmap to scan." if found else
                               "Install Nmap from its project or set its local path in Recon, "
                               "then retry inspection.")},
        "builtin": {"id": "builtin", "state": "built_in",
                    "no_external_tool": "The built-in Recon scanner needs no external tool."},
    }
