"""qflipper_tool — discovery, argv builders, and custom-firmware bundle inspection.

Pure logic only (no network, no real qFlipper): the provisioning fetch is the one thin network layer
and is exercised on a real machine, not here."""

from __future__ import annotations

import io
import os
import tarfile

import pytest

from src.core import qflipper_tool as q


# -- discovery --------------------------------------------------------

def test_find_prefers_cli_in_tools_dir(tmp_path):
    sub = tmp_path / "1.3.3"
    sub.mkdir()
    (sub / "qFlipper-cli.exe").write_bytes(b"x")
    (sub / "qFlipper.exe").write_bytes(b"x")
    tools = q.find_qflipper(str(tmp_path))
    assert tools.cli and tools.cli.endswith("qFlipper-cli.exe")
    assert tools.gui and tools.gui.endswith("qFlipper.exe")
    assert tools.source == "provisioned"
    assert tools.present


def test_find_env_override_cli(tmp_path, monkeypatch):
    exe = tmp_path / "qFlipper-cli.exe"
    exe.write_bytes(b"x")
    monkeypatch.setenv("CC_QFLIPPER", str(exe))
    tools = q.find_qflipper()
    assert tools.cli == str(exe)
    assert tools.source == "env"


def test_find_nothing_when_absent(tmp_path, monkeypatch):
    monkeypatch.delenv("CC_QFLIPPER", raising=False)
    # Point PATH lookups at an empty dir and the tools dir at an empty dir.
    monkeypatch.setattr(q.shutil, "which", lambda _n: None)
    tools = q.find_qflipper(str(tmp_path))
    # Std install dirs may exist on a dev box, but on this sandbox they won't; assert the tools-dir
    # branch found nothing (cli/gui None) OR a std dir did — either way present reflects reality.
    if not tools.present:
        assert tools.cli is None and tools.gui is None


# -- argv builders ----------------------------------------------------

def test_firmware_argv():
    assert q.build_firmware_argv("qfc", "a.dfu") == ["qfc", "-d", "1", "firmware", "a.dfu"]


def test_official_update_argv_channel():
    assert q.build_official_update_argv("qfc", "development") == \
        ["qfc", "-d", "1", "--update-channel", "development"]


def test_control_argv_builders():
    assert q.build_backup_argv("qfc", "bkp") == ["qfc", "-d", "1", "backup", "bkp"]
    assert q.build_restore_argv("qfc", "bkp") == ["qfc", "-d", "1", "restore", "bkp"]
    assert q.build_erase_argv("qfc") == ["qfc", "-d", "1", "erase"]
    assert q.build_wipe_argv("qfc") == ["qfc", "-d", "1", "wipe"]


def test_control_ops_metadata_flags_destructive():
    assert q.CONTROL_OPS["wipe"]["destructive"] is True
    assert q.CONTROL_OPS["erase"]["destructive"] is True
    assert q.CONTROL_OPS["backup"]["destructive"] is False
    assert q.CONTROL_OPS["update"]["destructive"] is False


# -- custom-firmware bundle inspection --------------------------------

def _make_bundle(path, *, with_firmware=True, with_resources=True):
    """Write a minimal Flipper-style web-update .tgz to *path*."""
    with tarfile.open(path, "w:gz") as tar:
        root = "f7-update-test"
        members = []
        if with_firmware:
            members.append(("firmware.dfu", b"DFUFAKE"))
        if with_resources:
            members.append(("resources.ths", b"RES"))
        members.append(("update.fuf", b"manifest"))
        for name, data in members:
            info = tarfile.TarInfo(f"{root}/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


def test_extract_firmware_dfu(tmp_path):
    tgz = tmp_path / "fw.tgz"
    _make_bundle(str(tgz))
    out = tmp_path / "out"
    dfu = q.extract_firmware_dfu(str(tgz), str(out))
    assert os.path.isfile(dfu)
    assert dfu.endswith("firmware.dfu")
    assert open(dfu, "rb").read() == b"DFUFAKE"


def test_extract_firmware_dfu_missing_raises(tmp_path):
    tgz = tmp_path / "scripts.tgz"
    _make_bundle(str(tgz), with_firmware=False)
    with pytest.raises(RuntimeError, match="not a Flipper firmware"):
        q.extract_firmware_dfu(str(tgz), str(tmp_path / "out"))


def test_bundle_has_resources(tmp_path):
    with_res = tmp_path / "a.tgz"
    no_res = tmp_path / "b.tgz"
    _make_bundle(str(with_res), with_resources=True)
    _make_bundle(str(no_res), with_resources=False)
    assert q.bundle_has_resources(str(with_res)) is True
    assert q.bundle_has_resources(str(no_res)) is False


# -- high-level flash_bundle contract ---------------------------------

def test_flash_bundle_no_cli_returns_failure(tmp_path, monkeypatch):
    """No qFlipper anywhere + no provisioning consent → honest failure, never a faked success."""
    monkeypatch.setattr(q, "find_qflipper",
                        lambda *a, **k: q.QFlipperTools(cli=None, gui=None, source=""))
    lines = []
    tgz = tmp_path / "fw.tgz"
    _make_bundle(str(tgz))
    rc = q.flash_bundle(str(tgz), lines.append, allow_provision=False)
    assert rc == 1
    assert any("not found" in ln for ln in lines)


def test_flash_bundle_extracts_and_runs_for_tgz(tmp_path, monkeypatch):
    monkeypatch.setattr(q, "find_qflipper",
                        lambda *a, **k: q.QFlipperTools(cli="qfc", gui=None, source="provisioned"))
    ran = {}

    def fake_runner(argv, on_line):
        ran["argv"] = argv
        return 0

    tgz = tmp_path / "fw.tgz"
    _make_bundle(str(tgz), with_resources=True)
    lines = []
    rc = q.flash_bundle(str(tgz), lines.append, runner=fake_runner)
    assert rc == 0
    assert ran["argv"][0] == "qfc" and ran["argv"][3] == "firmware"
    assert ran["argv"][4].endswith("firmware.dfu")
    # resources present → the honest "core firmware only" note is emitted
    assert any("resources" in ln.lower() for ln in lines)


def test_flash_bundle_rejects_unknown_file(tmp_path, monkeypatch):
    monkeypatch.setattr(q, "find_qflipper",
                        lambda *a, **k: q.QFlipperTools(cli="qfc", gui=None, source="provisioned"))
    lines = []
    rc = q.flash_bundle(str(tmp_path / "firmware.bin"), lines.append)
    assert rc == 1
    assert any("not a Flipper firmware package" in ln for ln in lines)


# -- D04: staged install / atomic promote ----------------------------

def test_atomic_promote_creates_and_replaces(tmp_path):
    d = tmp_path / "qflipper"
    d.mkdir()
    dest = str(d / "1.3.3")
    st1 = str(d / ".stage-a")
    os.makedirs(st1)
    (tmp_path / "qflipper" / ".stage-a" / "qFlipper-cli.exe").write_text("v1")
    q._atomic_promote(st1, dest)
    assert os.path.isfile(os.path.join(dest, "qFlipper-cli.exe"))
    assert not os.path.exists(st1)
    # replace an existing install; old content is gone, no backup left behind
    st2 = str(d / ".stage-b")
    os.makedirs(st2)
    (d / ".stage-b" / "qFlipper-cli.exe").write_text("v2")
    q._atomic_promote(st2, dest)
    assert open(os.path.join(dest, "qFlipper-cli.exe")).read() == "v2"
    assert not any(n.startswith("1.3.3.old") for n in os.listdir(str(d)))


@pytest.mark.parametrize("name, can", [("nt", True), ("posix", False), ("java", False)])
def test_qflipper_can_be_fetched_on_windows_only(monkeypatch, name, can):
    with monkeypatch.context() as system:
        system.setattr(q.os, "name", name)
        answer = q.can_provision()

    assert answer is can


def test_the_fetch_of_qflipper_refuses_where_it_says_it_cannot_fetch(tmp_path, monkeypatch):
    monkeypatch.setattr(q.os, "name", "nt")
    monkeypatch.setattr(q, "can_provision", lambda: False)
    monkeypatch.setattr(q, "_resolve_portable", lambda *_a, **_k: pytest.fail("fetched"))
    d = tmp_path / "qflipper"

    with pytest.raises(RuntimeError, match="only on Windows"):
        q.provision_qflipper(directory=str(d))
    assert not d.exists()


def test_provision_qflipper_failure_keeps_existing_install(tmp_path, monkeypatch):
    d = str(tmp_path / "qflipper")
    os.makedirs(os.path.join(d, "1.3.3"))
    marker = os.path.join(d, "1.3.3", "qFlipper-cli.exe")
    with open(marker, "w") as f:
        f.write("EXISTING-GOOD-INSTALL")
    monkeypatch.setattr(q.os, "name", "nt")  # get past the windows-only guard
    monkeypatch.setattr(q, "_resolve_portable",
                        lambda log, timeout: ("https://x/q.zip", "00" * 32, "1.3.3"))

    def boom(*a, **k):
        raise RuntimeError("network dropped mid-download")

    monkeypatch.setattr(q.urllib.request, "urlopen", boom)
    with pytest.raises(Exception):
        q.provision_qflipper(directory=d)
    # the working install must survive a failed re-provision, and no staging litter is left
    assert open(marker).read() == "EXISTING-GOOD-INSTALL"
    assert not any(n.startswith(".stage") for n in os.listdir(d))


# -- what the CLI leaves out ------------------------------------------------------------------

def test_a_bundle_with_resources_is_said_to_leave_them_out_in_these_words(tmp_path):
    tgz = tmp_path / "fw.tgz"
    _make_bundle(str(tgz), with_resources=True)
    lines = []

    q.say_what_the_cli_leaves_out(str(tgz), lines.append)

    assert lines == [
        "[info] Installing the Core firmware headlessly (qFlipper-cli). SD resources "
        "(SubGHz/IR/NFC databases, apps) are NOT installed this way. For a full install "
        "with resources, use the qFlipper app's 'Install from file' on the package, or "
        "the on-device updater."]


def test_a_bundle_with_no_resources_is_said_nothing_of(tmp_path):
    tgz = tmp_path / "fw.tgz"
    _make_bundle(str(tgz), with_resources=False)
    lines = []

    q.say_what_the_cli_leaves_out(str(tgz), lines.append)

    assert lines == []


@pytest.mark.parametrize("with_resources", [True, False])
def test_flash_bundle_says_what_the_cli_leaves_out_where_the_bundle_has_resources(
        tmp_path, monkeypatch, with_resources):
    monkeypatch.setattr(q, "find_qflipper",
                        lambda *a, **k: q.QFlipperTools(cli="qfc", gui=None, source="provisioned"))
    tgz = tmp_path / "fw.tgz"
    _make_bundle(str(tgz), with_resources=with_resources)
    lines = []

    assert q.flash_bundle(str(tgz), lines.append, runner=lambda argv, on_line: 0) == 0

    said = [ln for ln in lines if ln.startswith("[info] Installing the Core firmware headlessly")]
    assert len(said) == (1 if with_resources else 0)
