"""Compile a Windows installer and write a receipt for the exact executable."""
from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

from installer_receipt import APP_ID, APP_NAME, DIR_NAME, Identity, write_receipt

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "installer" / "cyber-controller.iss"


def build(iscc: Path, identity: Identity, script: Path = SCRIPT) -> Path:
    identity.validate()
    setup = script.parent / "Output" / f"cyber-controller-v{identity.version}-windows-x64-setup.exe"
    if setup.exists() or setup.with_suffix(setup.suffix + ".receipt.json").exists():
        raise ValueError(f"remove the existing setup and receipt before building: {setup}")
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
