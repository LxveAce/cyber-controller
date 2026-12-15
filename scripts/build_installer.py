"""Compile a Windows installer and write a receipt for the exact executable."""
from __future__ import annotations

import argparse
import subprocess
from importlib.metadata import distribution
from pathlib import Path

if __package__:
    from .installer_receipt import APP_ID, APP_NAME, DIR_NAME, Identity, write_receipt
else:
    from installer_receipt import APP_ID, APP_NAME, DIR_NAME, Identity, write_receipt

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "installer" / "cyber-controller.iss"
RADIO_PACKAGES = {"bleak": "bleak", "winrt": "winrt-runtime", "usb": "pyusb"}
RADIO_FILES = (
    "bleak/__init__.py", "bleak/backends/winrt/scanner.py",
    "winrt/runtime/__init__.py", "winrt/_winrt.*.pyd",
    "winrt/_winrt_windows_devices_bluetooth.*.pyd",
    "winrt/_winrt_windows_devices_bluetooth_advertisement.*.pyd",
    "winrt/_winrt_windows_devices_bluetooth_genericattributeprofile.*.pyd",
    "winrt/_winrt_windows_devices_enumeration.*.pyd",
    "winrt/_winrt_windows_devices_radios.*.pyd",
    "winrt/_winrt_windows_foundation.*.pyd",
    "winrt/_winrt_windows_foundation_collections.*.pyd",
    "winrt/_winrt_windows_storage_streams.*.pyd",
    "usb/__init__.py", "usb/core.py", "usb/util.py", "usb/backend/libusb1.py",
)


def radio_options() -> list[str]:
    """Keep the optional packages outside the embedded archive and the startup USB hook."""
    options = ["--hidden-import", "ctypes.util"]
    for package, project in RADIO_PACKAGES.items():
        folder = distribution(project).locate_file(package)
        options.extend(["--exclude-module", package, "--add-data", f"{folder};{package}"])
    return options


def missing_radio_files(bundle: Path) -> list[str]:
    inner = bundle / "_internal"
    return [pattern for pattern in RADIO_FILES
            if not any(p.is_file() and p.stat().st_size for p in inner.glob(pattern))]


def check_radio_layout(bundle: Path) -> None:
    from PyInstaller.archive.readers import ArchiveReadError, pkg_archive_contents

    missing = missing_radio_files(bundle)
    if missing:
        raise ValueError("missing separate radio files: " + ", ".join(missing))
    try:
        contents = pkg_archive_contents(str(bundle / "CyberController.exe"))
    except (ArchiveReadError, OSError) as exc:
        raise ValueError("cannot read the frozen application") from exc
    for name in contents:
        if name.partition(".")[0] in RADIO_PACKAGES or name == "pyi_rth_usb":
            raise ValueError(f"cannot omit {name}: embedded in CyberController.exe")


def build(iscc: Path, identity: Identity, script: Path = SCRIPT) -> Path:
    identity.validate()
    setup = script.parent / "Output" / f"cyber-controller-v{identity.version}-windows-x64-setup.exe"
    if setup.exists() or setup.with_suffix(setup.suffix + ".receipt.json").exists():
        raise ValueError(f"remove the existing setup and receipt before building: {setup}")
    check_radio_layout(script.parent.parent / "dist" / "CyberController")
    command = [str(iscc), f"/DMyAppVersion={identity.version}",
               f"/DMyAppId={{{identity.app_id}", f"/DMyAppName={identity.app_name}",
               f"/DMyAppDirName={identity.dir_name}", str(script)]
    subprocess.run(command, check=True)
    if not setup.is_file():
        raise ValueError(f"ISCC did not produce {setup}")
    write_receipt(setup, identity)
    return setup


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iscc", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--app-id", default=APP_ID)
    parser.add_argument("--app-name", default=APP_NAME)
    parser.add_argument("--dir-name", default=DIR_NAME)
    args = parser.parse_args(argv)
    try:
        setup = build(args.iscc, Identity(args.app_id, args.app_name, args.dir_name,
                                          args.version))
    except (ValueError, subprocess.CalledProcessError) as exc:
        print(f"INSTALLER BUILD FAIL: {exc}")
        return 1
    print(f"installer built with receipt: {setup}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
