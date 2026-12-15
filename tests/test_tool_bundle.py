"""Read the shipped manifests but extract only harmless dummy files. Windows Defender can
quarantine real binaries during a test.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
from email.parser import Parser
from pathlib import Path

import pytest

from src.core import defender, self_update
from src.core import tool_bundle as tb

pyzipper = pytest.importorskip("pyzipper")


def _is_lean_sdist():
    root = Path(__file__).resolve().parent.parent
    # Git source takes precedence over leftover build metadata. A plain source archive has no
    # PKG-INFO either; missing packs in either source layout must remain a failure.
    if (root / ".git").exists():
        return False
    try:
        metadata = Parser().parsestr((root / "PKG-INFO").read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return False
    return metadata.get_all("Name", []) == ["cyber-controller"]


def test_shipped_aircrack_pack_is_listed_with_manifest():
    if _is_lean_sdist():
        archives = [p for p in Path(tb.packs_dir()).rglob("*") if p.suffix.lower() == ".pack"]
        assert not archives, "lean Python distributions must not contain executable tool packs"
        assert not tb.list_packs(), "lean Python distributions must not advertise bundled packs"
        return
    packs = {p.tool: p for p in tb.list_packs()}
    ac = packs.get("aircrack-ng")
    assert ac is not None, "the bundled aircrack-ng pack should be listed"
    assert ac.platform == "windows"
    assert ac.primary_exe == "aircrack-ng.exe"
    assert ac.manifest.get("archive_sha1") == "872ef4f731080626d7cee893ef42c8f630ce90cd"
    assert ac.manifest.get("file_count", 0) >= 30
    assert all(len(f.get("sha256", "")) == 64 for f in ac.manifest["files"])


def test_the_tools_setup_is_said_to_add_are_the_packs_made_for_windows():
    if _is_lean_sdist():
        return
    assert {p.tool for p in tb.list_packs() if p.platform == "windows"} == set(tb.SETUP_TOOLS)


@pytest.mark.parametrize("platform, kind, said", [
    ("win32", "onedir",
     "The bundled aircrack-ng is not installed here. Run Setup again and tick Wi-Fi audit tools."),
    ("win32", "onefile", "This copy has no bundled aircrack-ng."),
    ("win32", "source", "This copy has no bundled aircrack-ng."),
    ("linux", "onedir", ""),
    ("darwin", "source", ""),
])
def test_a_shipped_tool_without_its_pack_says_so_and_how_to_add_it(tmp_path, monkeypatch,
                                                                   platform, kind, said):
    monkeypatch.setattr(tb, "packs_dir", lambda: str(tmp_path / "absent"))
    monkeypatch.setattr(self_update, "installed_kind", lambda: kind)
    with monkeypatch.context() as system:
        system.setattr(sys, "platform", platform)
        assert tb.left_out("aircrack-ng") == said
        assert tb.left_out("hashcat") == "", "no pack of it is made, so none was left out"


def test_a_tool_whose_pack_is_here_has_nothing_to_say(tmp_path, monkeypatch):
    directory, _ = _make_synthetic_pack(tmp_path)
    monkeypatch.setattr(tb, "packs_dir", lambda: str(directory))
    monkeypatch.setattr(tb, "SETUP_TOOLS", ("dummy", "other"))
    monkeypatch.setattr(self_update, "installed_kind", lambda: "onedir")
    with monkeypatch.context() as system:
        system.setattr(sys, "platform", "win32")
        assert tb.left_out("dummy") == ""
        assert tb.left_out("other").endswith("Run Setup again and tick Wi-Fi audit tools.")


def test_pack_for_tool_matches_platform(tmp_path, monkeypatch):
    directory, _ = _make_synthetic_pack(tmp_path)
    monkeypatch.setattr(tb, "packs_dir", lambda: str(directory))
    assert tb.pack_for_tool("dummy", "windows") is not None
    assert tb.pack_for_tool("dummy", "linux") is None
    assert tb.pack_for_tool("nonexistent-tool", "windows") is None


def _make_synthetic_pack(tmp_path):
    payload = b"#!/bin/sh\necho harmless-stub\n"
    directory = tmp_path / "packs"
    directory.mkdir()
    pack_path = directory / "dummy-tool.pack"
    with pyzipper.AESZipFile(str(pack_path), "w", compression=pyzipper.ZIP_DEFLATED,
                             encryption=pyzipper.WZ_AES) as z:
        z.setpassword(tb.PACK_PASSWORD)
        z.writestr("dummy.bin", payload)
    manifest = {
        "name": "dummy-tool", "tool": "dummy", "version": "1.0", "platform": "windows",
        "primary_exe": "dummy.bin", "archive_sha1": "0" * 40,
        "files": [{"name": "dummy.bin", "size": len(payload),
                   "sha256": hashlib.sha256(payload).hexdigest()}],
        "file_count": 1,
    }
    (directory / "dummy-tool.manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return directory, payload


def test_extract_pack_roundtrips_and_verifies(tmp_path, monkeypatch):
    directory, payload = _make_synthetic_pack(tmp_path)
    monkeypatch.setattr(tb, "packs_dir", lambda: str(directory))
    pack = tb.pack_for_tool("dummy", "windows")
    assert pack is not None
    dest = tmp_path / "out"
    exe = tb.extract_pack(pack, str(dest))
    assert exe.endswith("dummy.bin")
    assert (dest / "dummy.bin").read_bytes() == payload


def test_extract_pack_rejects_unlisted_member(tmp_path, monkeypatch):
    # The pack password is public. Only the manifest hashes establish integrity, so reject
    # unlisted files before they reach the tools directory.
    payload = b"#!/bin/sh\necho harmless-stub\n"
    directory = tmp_path / "packs"
    directory.mkdir()
    with pyzipper.AESZipFile(str(directory / "dummy-tool.pack"), "w",
                             compression=pyzipper.ZIP_DEFLATED, encryption=pyzipper.WZ_AES) as z:
        z.setpassword(tb.PACK_PASSWORD)
        z.writestr("dummy.bin", payload)
        z.writestr("evil.dll", b"MZ planted-payload")
    manifest = {
        "name": "dummy-tool", "tool": "dummy", "version": "1.0", "platform": "windows",
        "primary_exe": "dummy.bin", "archive_sha1": "0" * 40,
        "files": [{"name": "dummy.bin", "size": len(payload),
                   "sha256": hashlib.sha256(payload).hexdigest()}],
        "file_count": 1,
    }
    (directory / "dummy-tool.manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(tb, "packs_dir", lambda: str(directory))
    pack = tb.pack_for_tool("dummy", "windows")
    with pytest.raises(RuntimeError):
        tb.extract_pack(pack, str(tmp_path / "out3"))


def test_extract_pack_rejects_tampered_manifest(tmp_path, monkeypatch):
    directory, _ = _make_synthetic_pack(tmp_path)
    mpath = directory / "dummy-tool.manifest.json"
    m = json.loads(mpath.read_text())
    m["files"][0]["sha256"] = "f" * 64
    mpath.write_text(json.dumps(m), encoding="utf-8")
    monkeypatch.setattr(tb, "packs_dir", lambda: str(directory))
    pack = tb.pack_for_tool("dummy", "windows")
    with pytest.raises(RuntimeError):
        tb.extract_pack(pack, str(tmp_path / "out2"))


def _write_ac_pack(directory, good, *, planted=False):
    """Put the valid executable first to exercise failure after a successful write."""
    directory.mkdir(parents=True, exist_ok=True)
    with pyzipper.AESZipFile(str(directory / "ac.pack"), "w",
                             compression=pyzipper.ZIP_DEFLATED, encryption=pyzipper.WZ_AES) as z:
        z.setpassword(tb.PACK_PASSWORD)
        z.writestr("aircrack-ng.exe", good)
        if planted:
            z.writestr("evil.dll", b"MZ planted")
    manifest = {"name": "ac", "tool": "aircrack-ng", "version": "1.7", "platform": "windows",
                "primary_exe": "aircrack-ng.exe", "archive_sha1": "0" * 40,
                "files": [{"name": "aircrack-ng.exe", "sha256": hashlib.sha256(good).hexdigest()}],
                "file_count": 1}
    (directory / "ac.manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def test_extract_pack_leaves_no_partial_tree_on_failure(tmp_path, monkeypatch):
    # A partial install can fool discovery if it already contains the executable.
    good = b"MZ aircrack stub"
    packs = tmp_path / "packs"
    _write_ac_pack(packs, good, planted=True)
    monkeypatch.setattr(tb, "packs_dir", lambda: str(packs))
    pack = tb.pack_for_tool("aircrack-ng", "windows")
    dest = tmp_path / "tools" / "aircrack-ng"
    with pytest.raises(RuntimeError):
        tb.extract_pack(pack, str(dest))
    assert not (dest / "aircrack-ng.exe").exists()
    assert list(dest.glob("*")) == []
    from src.core import tool_installer
    assert "aircrack-ng" not in tool_installer.installed_tools(str(tmp_path / "tools"))


def test_extract_pack_then_installed_tools_finds_it(tmp_path, monkeypatch):
    good = b"MZ aircrack stub"
    packs = tmp_path / "packs"
    _write_ac_pack(packs, good, planted=False)
    monkeypatch.setattr(tb, "packs_dir", lambda: str(packs))
    pack = tb.pack_for_tool("aircrack-ng", "windows")
    tools_dir = tmp_path / "tools"
    tb.extract_pack(pack, str(tools_dir / "aircrack-ng"))
    from src.core import tool_installer
    found = tool_installer.installed_tools(str(tools_dir))
    assert found.get("aircrack-ng", "").endswith("aircrack-ng.exe")


def _seed_prior_install(tools_dir, body=b"OLD-GOOD-INSTALL"):
    dest = tools_dir / "aircrack-ng"
    dest.mkdir(parents=True)
    (dest / "aircrack-ng.exe").write_bytes(body)
    return dest


def test_extract_pack_preserves_prior_install_on_rejected_pack(tmp_path, monkeypatch):
    packs = tmp_path / "packs"
    _write_ac_pack(packs, b"MZ NEW aircrack", planted=True)
    monkeypatch.setattr(tb, "packs_dir", lambda: str(packs))
    pack = tb.pack_for_tool("aircrack-ng", "windows")
    tools_dir = tmp_path / "tools"
    dest = _seed_prior_install(tools_dir)
    with pytest.raises(RuntimeError):
        tb.extract_pack(pack, str(dest))
    assert (dest / "aircrack-ng.exe").read_bytes() == b"OLD-GOOD-INSTALL"
    from src.core import tool_installer
    assert tool_installer.installed_tools(str(tools_dir)).get("aircrack-ng", "").endswith("aircrack-ng.exe")


def test_extract_pack_torn_write_preserves_prior_and_hides_partial(tmp_path, monkeypatch):
    packs = tmp_path / "packs"
    _write_ac_pack(packs, b"MZ NEW aircrack", planted=False)
    monkeypatch.setattr(tb, "packs_dir", lambda: str(packs))
    pack = tb.pack_for_tool("aircrack-ng", "windows")
    tools_dir = tmp_path / "tools"
    dest = _seed_prior_install(tools_dir)

    real_replace, tripped = os.replace, {"done": False}

    def flaky_replace(a, b):
        if str(a).endswith(".part") and not tripped["done"]:
            tripped["done"] = True
            raise OSError("injected torn write on member commit")
        return real_replace(a, b)

    monkeypatch.setattr(tb.os, "replace", flaky_replace)
    with pytest.raises(OSError):
        tb.extract_pack(pack, str(dest))
    monkeypatch.setattr(tb.os, "replace", real_replace)
    assert (dest / "aircrack-ng.exe").read_bytes() == b"OLD-GOOD-INSTALL"
    assert not any(p.name.startswith(".cc-stage-") for p in tools_dir.iterdir())
    assert list((tools_dir / "aircrack-ng").glob("*")) == [tools_dir / "aircrack-ng" / "aircrack-ng.exe"]


def test_extract_pack_rejects_incomplete_archive(tmp_path, monkeypatch):
    good = b"MZ aircrack"
    directory = tmp_path / "packs"
    directory.mkdir()
    with pyzipper.AESZipFile(str(directory / "ac.pack"), "w",
                             compression=pyzipper.ZIP_DEFLATED, encryption=pyzipper.WZ_AES) as z:
        z.setpassword(tb.PACK_PASSWORD)
        z.writestr("aircrack-ng.exe", good)
    manifest = {"name": "ac", "tool": "aircrack-ng", "version": "1.7", "platform": "windows",
                "primary_exe": "aircrack-ng.exe", "archive_sha1": "0" * 40,
                "files": [{"name": "aircrack-ng.exe", "sha256": hashlib.sha256(good).hexdigest()},
                          {"name": "airmon-ng.exe", "sha256": hashlib.sha256(b"missing").hexdigest()}],
                "file_count": 2}
    (directory / "ac.manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(tb, "packs_dir", lambda: str(directory))
    pack = tb.pack_for_tool("aircrack-ng", "windows")
    tools_dir = tmp_path / "tools"
    with pytest.raises(RuntimeError, match="incomplete"):
        tb.extract_pack(pack, str(tools_dir / "aircrack-ng"))
    from src.core import tool_installer
    assert "aircrack-ng" not in tool_installer.installed_tools(str(tools_dir))


def test_extract_pack_concurrent_same_dest_admits_one(tmp_path, monkeypatch):
    # Overlapping writers must never interleave files. Only a busy reservation can explain a
    # rejected writer.
    good = b"MZ aircrack"
    packs = tmp_path / "packs"
    _write_ac_pack(packs, good, planted=False)
    monkeypatch.setattr(tb, "packs_dir", lambda: str(packs))
    pack = tb.pack_for_tool("aircrack-ng", "windows")
    tools_dir = tmp_path / "tools"
    dest = str(tools_dir / "aircrack-ng")
    errors: list[Exception] = []

    def worker():
        try:
            tb.extract_pack(pack, dest)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    ts = [threading.Thread(target=worker) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert all(isinstance(e, tb.DestinationBusy) for e in errors)
    assert len(errors) <= 1
    assert (tools_dir / "aircrack-ng" / "aircrack-ng.exe").read_bytes() == good
    assert not any(p.name.startswith((".cc-stage-", ".cc-backup-")) for p in tools_dir.iterdir())


def test_extract_pack_cancellation_before_publish_leaves_prior(tmp_path, monkeypatch):
    packs = tmp_path / "packs"
    _write_ac_pack(packs, b"MZ NEW aircrack", planted=False)
    monkeypatch.setattr(tb, "packs_dir", lambda: str(packs))
    pack = tb.pack_for_tool("aircrack-ng", "windows")
    tools_dir = tmp_path / "tools"
    dest = _seed_prior_install(tools_dir)
    with pytest.raises(tb.ToolCancelled):
        tb.extract_pack(pack, str(dest), should_cancel=lambda: True)
    assert (dest / "aircrack-ng.exe").read_bytes() == b"OLD-GOOD-INSTALL"
    assert not any(p.name.startswith(".cc-stage-") for p in tools_dir.iterdir())


def test_promotion_and_restore_failure_preserves_prior_install(tmp_path, monkeypatch):
    # If both publication and rollback fail, keep the prior install recoverable and report both
    # errors.
    packs = tmp_path / "packs"
    _write_ac_pack(packs, b"MZ NEW aircrack", planted=False)
    monkeypatch.setattr(tb, "packs_dir", lambda: str(packs))
    pack = tb.pack_for_tool("aircrack-ng", "windows")
    tools = tmp_path / "tools"
    dest = tools / "aircrack-ng"
    dest.mkdir(parents=True)
    (dest / "aircrack-ng.exe").write_bytes(b"OLD-PRIMARY")
    (dest / "dep").mkdir()
    (dest / "dep" / "lib.dll").write_bytes(b"OLD-DEP")   # a nested dependency of the prior install

    real_replace = os.replace

    def fail_move_into_dest(a, b):
        # Allow the initial backup but fail both moves into the live directory.
        if os.path.realpath(b) == os.path.realpath(str(dest)):
            raise PermissionError(13, "Access is denied")
        return real_replace(a, b)

    monkeypatch.setattr(tb.os, "replace", fail_move_into_dest)
    with pytest.raises(RuntimeError, match="could not be restored") as ei:
        tb.extract_pack(pack, str(dest))
    monkeypatch.setattr(tb.os, "replace", real_replace)
    msg = str(ei.value)
    assert "promote:" in msg and "restore:" in msg

    preserved = list(tools.glob(".cc-backup-*/old"))
    assert preserved, "the prior install must be preserved in a recovery location"
    old = preserved[0]
    assert (old / "aircrack-ng.exe").read_bytes() == b"OLD-PRIMARY"
    assert (old / "dep" / "lib.dll").read_bytes() == b"OLD-DEP"
    assert not any(p.name.startswith(".cc-stage-") for p in tools.iterdir())


@pytest.mark.skipif(sys.platform != "win32", reason="destination case-folding is Windows-only")
def test_windows_case_alias_shares_one_destination_lock(tmp_path):
    # Windows aliases the two spellings even before the directory exists. They must share one
    # lock.
    a = str(tmp_path / "tools" / "aircrack-ng")
    b = str(tmp_path / "tools" / "AIRCRACK-NG")
    assert tb.canonical_dest(a) == tb.canonical_dest(b)
    assert tb._lock_for_dest(a) is tb._lock_for_dest(b)


def test_posix_case_distinct_destinations_stay_distinct(tmp_path):
    # Case-sensitive filesystems distinguish these paths.
    if sys.platform == "win32":
        import pytest as _p
        _p.skip("POSIX case-sensitivity check")
    a = str(tmp_path / "tools" / "aircrack-ng")
    b = str(tmp_path / "tools" / "AIRCRACK-NG")
    assert tb.canonical_dest(a) != tb.canonical_dest(b)


def _seed_prior_with_dep(tools):
    dest = tools / "aircrack-ng"
    dest.mkdir(parents=True)
    (dest / "aircrack-ng.exe").write_bytes(b"OLD-PRIMARY")
    (dest / "dep").mkdir()
    (dest / "dep" / "lib.dll").write_bytes(b"OLD-DEP")
    return dest


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt, SystemExit])
def test_interruption_at_publish_preserves_prior_install(tmp_path, monkeypatch, interrupt):
    # Interrupts bypass the OSError recovery path. Cleanup must preserve the only backup.
    packs = tmp_path / "packs"
    _write_ac_pack(packs, b"MZ NEW aircrack", planted=False)
    monkeypatch.setattr(tb, "packs_dir", lambda: str(packs))
    pack = tb.pack_for_tool("aircrack-ng", "windows")
    tools = tmp_path / "tools"
    dest = _seed_prior_with_dep(tools)

    real_replace = os.replace

    def interrupt_on_publish(a, b):
        if os.path.realpath(b) == os.path.realpath(str(dest)) and ".cc-stage-" in str(a):
            raise interrupt()
        return real_replace(a, b)

    monkeypatch.setattr(tb.os, "replace", interrupt_on_publish)
    with pytest.raises(interrupt):
        tb.extract_pack(pack, str(dest))
    monkeypatch.setattr(tb.os, "replace", real_replace)
    preserved = list(tools.glob(".cc-backup-*/old"))
    assert preserved, "the prior install must survive an interruption at the publish boundary"
    old = preserved[0]
    assert (old / "aircrack-ng.exe").read_bytes() == b"OLD-PRIMARY"
    assert (old / "dep" / "lib.dll").read_bytes() == b"OLD-DEP"
    assert not any(p.name.startswith(".cc-stage-") for p in tools.iterdir())


def test_successful_replacement_cleans_the_backup(tmp_path, monkeypatch):
    packs = tmp_path / "packs"
    _write_ac_pack(packs, b"NEW-PRIMARY", planted=False)
    monkeypatch.setattr(tb, "packs_dir", lambda: str(packs))
    pack = tb.pack_for_tool("aircrack-ng", "windows")
    tools = tmp_path / "tools"
    dest = _seed_prior_with_dep(tools)
    tb.extract_pack(pack, str(dest))
    assert (dest / "aircrack-ng.exe").read_bytes() == b"NEW-PRIMARY"
    assert not any(p.name.startswith((".cc-backup-", ".cc-stage-")) for p in tools.iterdir())


def test_promote_fail_then_restore_recovers_and_cleans_backup(tmp_path, monkeypatch):
    packs = tmp_path / "packs"
    _write_ac_pack(packs, b"NEW-PRIMARY", planted=False)
    monkeypatch.setattr(tb, "packs_dir", lambda: str(packs))
    pack = tb.pack_for_tool("aircrack-ng", "windows")
    tools = tmp_path / "tools"
    dest = _seed_prior_with_dep(tools)

    real_replace = os.replace

    def fail_publish_only(a, b):
        # Fail publication but allow rollback.
        if os.path.realpath(b) == os.path.realpath(str(dest)) and ".cc-stage-" in str(a):
            raise PermissionError(13, "Access is denied")
        return real_replace(a, b)

    monkeypatch.setattr(tb.os, "replace", fail_publish_only)
    with pytest.raises(PermissionError):
        tb.extract_pack(pack, str(dest))
    monkeypatch.setattr(tb.os, "replace", real_replace)
    assert (dest / "aircrack-ng.exe").read_bytes() == b"OLD-PRIMARY"
    assert not any(p.name.startswith((".cc-backup-", ".cc-stage-")) for p in tools.iterdir())


def test_begin_commit_fires_once_at_the_publish_boundary(tmp_path, monkeypatch):
    packs = tmp_path / "packs"
    _write_ac_pack(packs, b"MZ NEW aircrack", planted=False)
    monkeypatch.setattr(tb, "packs_dir", lambda: str(packs))
    pack = tb.pack_for_tool("aircrack-ng", "windows")
    tools_dir = tmp_path / "tools"
    dest = _seed_prior_install(tools_dir)
    calls = []

    def bc():
        calls.append(1)
        # At this boundary staging is complete and the live install is still in place.
        assert (dest / "aircrack-ng.exe").read_bytes() == b"OLD-GOOD-INSTALL"

    tb.extract_pack(pack, str(dest), begin_commit=bc)
    assert calls == [1]
    assert (dest / "aircrack-ng.exe").read_bytes() == b"MZ NEW aircrack"


def test_begin_commit_raise_aborts_before_publish_and_preserves_prior(tmp_path, monkeypatch):
    packs = tmp_path / "packs"
    _write_ac_pack(packs, b"MZ NEW aircrack", planted=False)
    monkeypatch.setattr(tb, "packs_dir", lambda: str(packs))
    pack = tb.pack_for_tool("aircrack-ng", "windows")
    tools_dir = tmp_path / "tools"
    dest = _seed_prior_install(tools_dir)

    def bc():
        raise tb.ToolCancelled("cancelled at the commit boundary")

    with pytest.raises(tb.ToolCancelled):
        tb.extract_pack(pack, str(dest), begin_commit=bc)
    assert (dest / "aircrack-ng.exe").read_bytes() == b"OLD-GOOD-INSTALL"
    assert not any(p.name.startswith((".cc-stage-", ".cc-backup-")) for p in tools_dir.iterdir())


def test_enable_bundled_result_success_and_legacy_tuple(tmp_path, monkeypatch):
    packs = tmp_path / "packs"
    _write_ac_pack(packs, b"MZ NEW aircrack", planted=False)
    monkeypatch.setattr(tb, "packs_dir", lambda: str(packs))
    monkeypatch.setattr(tb, "enable_dir", lambda: str(tmp_path / "tools"))
    monkeypatch.setattr("src.core.defender.is_windows", lambda: False)
    pack = tb.pack_for_tool("aircrack-ng", "windows")
    out = tb.enable_bundled_result(pack)
    assert out.status == "succeeded"
    assert out.exe and out.exe.endswith("aircrack-ng.exe")
    assert out.verification_method == "sha256"
    ok, msg = tb.enable_bundled(pack)
    assert ok is True and "enabled" in msg


@pytest.mark.parametrize("probe,expected", [
    (None, "launch check could not be completed"),
    (False, "Defender is still blocking"),
])
def test_enable_bundled_result_reports_incomplete_launch_check_without_blame(
        tmp_path, monkeypatch, probe, expected):
    packs = tmp_path / "packs"
    _write_ac_pack(packs, b"MZ NEW aircrack", planted=False)
    monkeypatch.setattr(tb, "packs_dir", lambda: str(packs))
    monkeypatch.setattr(tb, "enable_dir", lambda: str(tmp_path / "tools"))
    monkeypatch.setattr(defender, "is_windows", lambda: True)
    monkeypatch.setattr(defender, "exe_runs", lambda _exe: probe)
    pack = tb.pack_for_tool("aircrack-ng", "windows")

    out = tb.enable_bundled_result(pack)

    assert out.status == "failed"
    assert expected in out.message
    if probe is None:
        assert "Defender" not in out.message


def test_enable_bundled_result_distinguishes_cancel_from_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(tb, "enable_dir", lambda: str(tmp_path / "tools"))
    monkeypatch.setattr("src.core.defender.is_windows", lambda: False)
    good_packs = tmp_path / "packs"
    _write_ac_pack(good_packs, b"MZ NEW aircrack", planted=False)
    monkeypatch.setattr(tb, "packs_dir", lambda: str(good_packs))
    pack = tb.pack_for_tool("aircrack-ng", "windows")

    bc_calls = []
    cout = tb.enable_bundled_result(pack, should_cancel=lambda: True,
                                    begin_commit=lambda: bc_calls.append(1))
    assert cout.status == "cancelled" and bc_calls == []
    assert tb.enable_bundled(pack, should_cancel=lambda: True)[0] is False

    bad_packs = tmp_path / "packs_bad"
    _write_ac_pack(bad_packs, b"MZ NEW aircrack", planted=True)
    monkeypatch.setattr(tb, "packs_dir", lambda: str(bad_packs))
    badpack = tb.pack_for_tool("aircrack-ng", "windows")
    fout = tb.enable_bundled_result(badpack)
    assert fout.status == "failed"
    assert tb.enable_bundled(badpack)[0] is False


# Observer errors can't change the outcome once the install is published.

def _enable_ready(tmp_path, monkeypatch, planted=False):
    packs = tmp_path / "packs"
    _write_ac_pack(packs, b"MZ NEW aircrack", planted=planted)
    monkeypatch.setattr(tb, "packs_dir", lambda: str(packs))
    monkeypatch.setattr(tb, "enable_dir", lambda: str(tmp_path / "tools"))
    monkeypatch.setattr("src.core.defender.is_windows", lambda: False)
    return tb.pack_for_tool("aircrack-ng", "windows")


def test_post_publish_observer_runtimeerror_stays_succeeded(tmp_path, monkeypatch):
    pack = _enable_ready(tmp_path, monkeypatch)

    def raise_after_publish(line):
        if "published to" in line:
            raise RuntimeError("observer blew up AFTER publish")

    out = tb.enable_bundled_result(pack, on_line=raise_after_publish)
    assert out.status == "succeeded"
    assert (tmp_path / "tools" / "aircrack-ng" / "aircrack-ng.exe").read_bytes() == b"MZ NEW aircrack"


def test_post_publish_observer_toolcancelled_stays_succeeded(tmp_path, monkeypatch):
    pack = _enable_ready(tmp_path, monkeypatch)

    def cancel_after_publish(line):
        if "published to" in line:
            raise tb.ToolCancelled("late cancel after publish")

    out = tb.enable_bundled_result(pack, on_line=cancel_after_publish)
    assert out.status == "succeeded"


def test_post_publish_keyboardinterrupt_still_propagates(tmp_path, monkeypatch):
    pack = _enable_ready(tmp_path, monkeypatch)

    def ki_after_publish(line):
        if "published to" in line:
            raise KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        tb.enable_bundled_result(pack, on_line=ki_after_publish)


def test_admission_acquire_conflict_and_independent(tmp_path):
    d = str(tmp_path / "tools" / "x")
    lease = tb.acquire_destination(d)
    with pytest.raises(tb.DestinationBusy):
        tb.acquire_destination(d)
    other = tb.acquire_destination(str(tmp_path / "tools" / "y"))
    assert tb.release_destination(lease) is True
    lease2 = tb.acquire_destination(d)
    tb.release_destination(lease2)
    tb.release_destination(other)


def test_admission_canonical_alias_conflicts(tmp_path):
    base = tmp_path / "tools" / "x"
    base.mkdir(parents=True)
    lease = tb.acquire_destination(str(base))
    alias = str(base / "sub" / "..")                   # realpath-equal to base -> same reservation
    with pytest.raises(tb.DestinationBusy):
        tb.acquire_destination(alias)
    tb.release_destination(lease)


def test_admission_foreign_and_stale_release_are_noops(tmp_path):
    d = str(tmp_path / "tools" / "x")
    lease = tb.acquire_destination(d)
    foreign = tb._Lease(tb.canonical_dest(d), d, "deadbeef", 10 ** 9)
    assert tb.release_destination(foreign) is False
    assert tb.release_destination(lease) is True
    lease2 = tb.acquire_destination(d)
    assert tb.release_destination(lease) is False
    tb.release_destination(lease2)


def test_enable_bundled_result_conflicts_with_a_held_reservation(tmp_path, monkeypatch):
    pack = _enable_ready(tmp_path, monkeypatch)
    dest = os.path.join(str(tmp_path / "tools"), pack.tool)
    held = tb.acquire_destination(dest)
    with pytest.raises(tb.DestinationBusy):
        tb.enable_bundled_result(pack)
    assert tb.release_destination(held) is True
    assert tb.enable_bundled_result(pack).status == "succeeded"


def test_enable_bundled_result_borrows_without_double_acquire_or_releasing_owner(tmp_path, monkeypatch):
    pack = _enable_ready(tmp_path, monkeypatch)
    dest = os.path.join(str(tmp_path / "tools"), pack.tool)
    lease = tb.acquire_destination(dest)
    out = tb.enable_bundled_result(pack, lease=lease)
    assert out.status == "succeeded"
    # The borrower must leave the owner's reservation intact.
    assert tb.release_destination(lease) is True
    assert tb.release_destination(lease) is False


def test_admission_forged_lease_with_evil_equality_cannot_release(tmp_path):
    d = str(tmp_path / "tools" / "x")
    lease = tb.acquire_destination(d)

    class EvilStr(str):
        def __eq__(self, other): return True
        def __hash__(self): return hash(str(self))

    class EvilInt(int):
        def __eq__(self, other): return True
        def __hash__(self): return hash(int(self))

    forged = tb._Lease(EvilStr(tb.canonical_dest(d)), EvilStr(d), EvilStr("x"), EvilInt(lease.epoch))
    assert tb.release_destination(forged) is False
    with pytest.raises(tb.DestinationBusy):
        with tb.borrow_destination(forged):
            pass
    assert tb.release_destination(lease) is True


def test_admission_release_is_deferred_while_a_borrow_is_active(tmp_path):
    d = str(tmp_path / "tools" / "x")
    owner = tb.acquire_destination(d)
    with tb.borrow_destination(owner):
        # Defer release until the last borrower exits.
        assert tb.release_destination(owner) is False
        with pytest.raises(tb.DestinationBusy):
            tb.acquire_destination(d)
    freed = tb.acquire_destination(d)
    tb.release_destination(freed)


def test_admission_borrow_exit_does_not_clear_a_newer_holder(tmp_path):
    d = str(tmp_path / "tools" / "x")
    first = tb.acquire_destination(d)
    with tb.borrow_destination(first):
        pass
    assert tb.release_destination(first) is True
    second = tb.acquire_destination(d)
    # A stale lease must never affect a new holder.
    assert tb.release_destination(first) is False
    with pytest.raises(tb.DestinationBusy):
        with tb.borrow_destination(first):
            pass
    assert tb.release_destination(second) is True


def test_admission_lease_is_bound_to_requested_destination(tmp_path, monkeypatch):
    pack = _enable_ready(tmp_path, monkeypatch)
    other = str(tmp_path / "tools" / "somewhere-else")
    lease_for_other = tb.acquire_destination(other)
    with pytest.raises(tb.DestinationBusy):
        tb.enable_bundled_result(pack, lease=lease_for_other)
    assert tb.release_destination(lease_for_other) is True
    assert not (tmp_path / "tools" / pack.tool).exists()


# The junction and its target share a reservation on the resolved path.

@pytest.mark.skipif(os.name != "nt", reason="junctions are Windows-specific")
def test_admission_junction_and_target_share_one_reservation(tmp_path):
    import subprocess
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                   check=True, capture_output=True)
    lease = tb.acquire_destination(str(link))
    assert os.path.normcase(lease.path) == os.path.normcase(os.path.realpath(str(target)))
    with pytest.raises(tb.DestinationBusy):
        tb.acquire_destination(str(link))
    with pytest.raises(tb.DestinationBusy):
        tb.acquire_destination(str(target))
    assert tb.release_destination(lease) is True
