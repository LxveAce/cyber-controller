"""The compiler wrapper records the identity passed to ISCC and hashes its output."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location(
    "build_installer", ROOT / "scripts" / "build_installer.py"
)
assert spec and spec.loader
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


def test_receipt_records_exact_compiler_identity_and_setup_hash(tmp_path, monkeypatch):
    script = tmp_path / "cyber-controller.iss"
    script.write_text("stand-in Inno script", encoding="utf-8")
    identity = builder.Identity("{11111111-2222-3333-4444-555555555555}",
                                "Cyber Controller Test", "CyberControllerTest", "2.1.0-beta.1")
    seen = []

    def compile_setup(command, *, check):
        seen.extend(command)
        output = tmp_path / "Output"
        output.mkdir()
        (output / "cyber-controller-v2.1.0-beta.1-windows-x64-setup.exe").write_bytes(b"setup")

    monkeypatch.setattr(builder.subprocess, "run", compile_setup)
    monkeypatch.setattr(builder, "check_radio_layout", lambda bundle: None)
    monkeypatch.setattr(builder, "tools_part", lambda bundle: "aircrack-ng 1.7")
    setup = builder.build(Path("ISCC.exe"), identity, script)

    assert "/DMyAppVersion=2.1.0-beta.1" in seen
    assert "/DMyAppId={{11111111-2222-3333-4444-555555555555}" in seen
    assert "/DMyAppName=Cyber Controller Test" in seen
    assert "/DMyAppDirName=CyberControllerTest" in seen
    assert "/DMyToolPacks=aircrack-ng 1.7" in seen and seen[-1] == str(script)
    assert builder.write_receipt.__module__ == "installer_receipt"
    from installer_receipt import read_receipt
    assert read_receipt(setup)[0] == identity


def test_stale_setup_is_refused_before_compilation(tmp_path, monkeypatch):
    script = tmp_path / "cyber-controller.iss"
    output = tmp_path / "Output"
    output.mkdir()
    (output / "cyber-controller-v2.1.0-beta.1-windows-x64-setup.exe").write_bytes(b"old")
    monkeypatch.setattr(builder.subprocess, "run", lambda *a, **k: pytest.fail("compiled"))

    with pytest.raises(ValueError, match="existing setup"):
        builder.build(Path("ISCC.exe"), builder.Identity(
            builder.APP_ID, builder.APP_NAME, builder.DIR_NAME, "2.1.0-beta.1"), script)
