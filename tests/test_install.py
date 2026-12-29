"""Starting fresh must preserve existing data in a backup. All installation state stays in a
temporary config directory.
"""

from __future__ import annotations

from contextlib import contextmanager
from functools import partial
from pathlib import Path
from unittest.mock import Mock

import pytest

from src.core.storage import paths

install = pytest.importorskip("src.core.install")
SAVE_WARNING = ("The installed version could not be saved. "
                "Check that the data folder is writable.")


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    return paths.root()


def _seed_state(d, version=None):
    d.mkdir(parents=True, exist_ok=True)
    (d / "settings.json").write_text("{}", encoding="utf-8")
    if version is not None:
        (d / ".installed_version").write_text(version, encoding="utf-8")


def test_captures_dir_defaults_under_config_and_is_created(cfg, monkeypatch):
    monkeypatch.delenv("CC_CAPTURES_DIR", raising=False)
    d = install.captures_dir()
    assert d == cfg / "captures"
    assert d.is_dir()


def test_captures_dir_honors_env_override(tmp_path, monkeypatch):
    override = tmp_path / "elsewhere" / "caps"
    monkeypatch.setenv("CC_CAPTURES_DIR", str(override))
    d = install.captures_dir()
    assert d == override and d.is_dir()


def test_recon_dir_defaults_under_config_and_is_created(cfg, monkeypatch):
    monkeypatch.delenv("CC_RECON_DIR", raising=False)
    d = install.recon_dir()
    assert d == cfg / "recon"
    assert d.is_dir()


def test_recon_dir_honors_env_override(tmp_path, monkeypatch):
    override = tmp_path / "elsewhere" / "recon"
    monkeypatch.setenv("CC_RECON_DIR", str(override))
    d = install.recon_dir()
    assert d == override and d.is_dir()


def test_fresh_when_no_state(cfg):
    assert install.has_existing_state() is False
    assert install.classify(current="1.4.0") == "fresh"


def test_same_version(cfg):
    _seed_state(cfg, "1.4.0")
    assert install.classify(current="1.4.0") == "same"


def test_upgrade(cfg):
    _seed_state(cfg, "1.3.0")
    assert install.classify(current="1.4.0") == "upgrade"


def test_downgrade(cfg):
    _seed_state(cfg, "1.5.0")
    assert install.classify(current="1.4.0") == "downgrade"


def test_legacy_state_without_version_marker(cfg):
    _seed_state(cfg, version=None)  # state exists, no .installed_version
    assert install.classify(current="1.4.0") == "legacy"


def test_reconcile_records_on_fresh(cfg):
    assert install.reconcile(current="1.4.0") == "fresh"
    assert install.installed_version() == "1.4.0"


def test_reconcile_upgrade_records_new_version(cfg):
    _seed_state(cfg, "1.3.0")
    assert install.reconcile(current="1.4.0") == "upgrade"
    assert install.installed_version() == "1.4.0"


@contextmanager
def refuse_marker(cfg):
    write = Path.write_text

    def refused(path, *args, **kwargs):
        if path == cfg / ".installed_version":
            raise PermissionError("marker locked")
        return write(path, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Path, "write_text", refused)
        yield


def test_record_version_reports_a_refused_write(cfg, caplog):
    with refuse_marker(cfg):
        assert install.record_version("1.4.0") is False
    assert "marker locked" in caplog.text
    assert install.installed_version() is None


@pytest.mark.parametrize("status,stored", [
    ("fresh", None), ("legacy", None), ("same", "2.0.0-beta"), ("upgrade", "1.4.0"),
])
def test_failed_record_keeps_prior_state_until_retry(cfg, status, stored):
    current = "2.0.0-beta.0"
    if status != "fresh":
        _seed_state(cfg, stored)
    assert install.classify(current) == status
    with refuse_marker(cfg):
        assert install.reconcile(current) == "record_failed"
    assert install.installed_version() == stored
    assert install.snapshot() == install.VersionState(current, stored, "record_failed")
    assert install.snapshot().warning == SAVE_WARNING
    assert install.reconcile(current) == status
    assert install.snapshot().warning is None
    assert install.installed_version() == current


@pytest.mark.parametrize("stored,outcome", [
    ("2.0.0", "same"), ("2.1.0", "downgrade"), ("unreadable", "unknown"),
    ("1.9.0", "migration_failed"),
])
def test_reconcile_skips_recording(cfg, stored, outcome, monkeypatch):
    _seed_state(cfg, stored)
    record = Mock()
    monkeypatch.setattr(install, "record_version", record)
    monkeypatch.setattr(install, "_MIGRATIONS", [("2.0.0", Mock(side_effect=OSError("busy")))])
    assert install.reconcile("2.0.0") == outcome
    record.assert_not_called()
    assert install.snapshot() == install.VersionState("2.0.0", stored, outcome)


def test_start_warns_and_continues_after_a_refused_version_write(cfg, monkeypatch):
    from argparse import Namespace

    from src import app
    from src.core import suicide_setup

    notice = Mock()
    monkeypatch.setattr(app, "_launch_notice", notice)
    monkeypatch.setattr(suicide_setup, "run_cli", lambda: 0)
    with refuse_marker(cfg):
        assert app._start(Namespace(deadman_setup=True), None) == 0
    notice.assert_called_once_with(None, SAVE_WARNING, None)


def test_reconcile_downgrade_keeps_newer_marker(cfg):
    _seed_state(cfg, "1.5.0")
    assert install.reconcile(current="1.4.0") == "downgrade"
    # The GUI needs the existing marker to decide whether to prompt.
    assert install.installed_version() == "1.5.0"


def test_invalid_marker_is_unknown_and_kept_byte_for_byte(cfg, monkeypatch):
    _seed_state(cfg, "not a version\r\n")
    marker = cfg / ".installed_version"
    before = marker.read_bytes()
    migrated = []
    monkeypatch.setattr(install, "run_migrations", lambda *args: migrated.append(args))
    assert install.classify(current="2.1.0-beta.1") == "unknown"
    assert install.reconcile(current="2.1.0-beta.1") == "unknown"
    assert marker.read_bytes() == before
    assert migrated == []


def test_invalid_marker_alone_is_not_treated_as_fresh(cfg):
    cfg.mkdir(parents=True)
    marker = cfg / ".installed_version"
    marker.write_bytes(b"not a version\r\n")
    assert install.has_existing_state() is False
    assert install.classify(current="2.1.0-beta.1") == "unknown"
    assert install.reconcile(current="2.1.0-beta.1") == "unknown"
    assert marker.read_bytes() == b"not a version\r\n"


@pytest.mark.parametrize("stored,current,boundary", [
    ("1.8.0", "2.1.0-beta.1", "1.9.0"),
    ("1.9.0-beta", "2.1.0-beta.1", "1.9.0"),
    ("2.0.0-beta", "2.1.0-beta.1", "2.0.0"),
    ("2.0.1", "2.1.0-beta.1", "2.1.0-alpha.1"),
    ("2.1.0-beta.1", "2.1.0-beta.2", "2.1.0-beta.2"),
])
def test_a_declared_release_version_upgrades_and_runs_migration(
        cfg, monkeypatch, stored, current, boundary):
    _seed_state(cfg, stored)
    applied = []
    monkeypatch.setattr(install, "_MIGRATIONS", [(boundary, lambda: applied.append(boundary))])
    assert install.classify(current=current) == "upgrade"
    assert install.reconcile(current=current) == "upgrade"
    assert applied == [boundary]
    assert (cfg / ".installed_version").read_text(encoding="utf-8") == current


@pytest.mark.parametrize("stage", ["alpha", "beta", "rc"])
def test_a_bare_stage_is_serial_zero(cfg, stage):
    _seed_state(cfg, f"2.0.0-{stage}")
    assert install.classify(current=f"2.0.0-{stage}.0") == "same"
    assert install.classify(current=f"2.0.0-{stage}.1") == "upgrade"
    assert install.classify(current="2.0.0") == "upgrade"


@pytest.mark.parametrize("stored", ["2.0.0-beta.x", "v2.0.0-beta", "2.0"])
def test_a_record_outside_declared_release_forms_stays_unknown(cfg, stored):
    _seed_state(cfg, stored)
    assert install.reconcile(current="2.1.0-beta.1") == "unknown"
    assert (cfg / ".installed_version").read_text(encoding="utf-8") == stored


def test_beta_downgrade_keeps_marker_and_exposes_snapshot(cfg, monkeypatch):
    _seed_state(cfg, "2.1.0-beta.2")
    migrated = []
    monkeypatch.setattr(install, "run_migrations", lambda *args: migrated.append(args))
    assert install.reconcile(current="2.1.0-beta.1") == "downgrade"
    assert install.installed_version() == "2.1.0-beta.2"
    assert migrated == []
    assert install.snapshot().current == "2.1.0-beta.1"
    assert install.snapshot().recorded == "2.1.0-beta.2"
    assert install.snapshot().outcome == "downgrade"


def test_start_warns_when_an_older_beta_reads_newer_state(cfg, monkeypatch):
    from argparse import Namespace

    from src import app
    from src.core import suicide_setup

    _seed_state(cfg, "2.1.0-beta.2")
    # Startup reconciles against the version the build was made with. Run it as the older beta.
    monkeypatch.setattr(install, "__version__", "2.1.0-beta.1")
    monkeypatch.setattr(install, "reconcile", partial(install.reconcile, "2.1.0-beta.1"))
    monkeypatch.setattr(suicide_setup, "run_cli", lambda: 0)
    told = []
    monkeypatch.setattr(app, "_tell_user", lambda message, log_file=None: told.append(message))
    assert app._start(Namespace(deadman_setup=True), None) == 0
    assert len(told) == 1
    assert "2.1.0-beta.1" in told[0] and "2.1.0-beta.2" in told[0]
    assert "newer record was kept" in told[0]
    assert "older build continues against existing state" in told[0]


def test_backup_moves_aside_not_delete(cfg):
    _seed_state(cfg, "1.5.0")
    bk = install.backup_config_dir()
    assert bk is not None and bk.exists()
    assert (bk / "settings.json").exists()
    assert not cfg.exists()


def test_a_folder_holding_only_the_vault_data_counts_as_existing_state(cfg):
    """A vault can be the only data in the profile."""
    cfg.mkdir(parents=True)
    (cfg / "vault.enc").write_bytes(b"ciphertext")
    assert install.has_existing_state() is True
    assert "vault.dat" not in install._STATE_MARKERS


def test_failed_migration_leaves_marker_for_retry(cfg, monkeypatch):
    _seed_state(cfg, "1.4.0")
    attempts = []

    def migrate():
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError("busy")

    monkeypatch.setattr(install, "_MIGRATIONS", [("1.5.0", migrate)])
    install.reconcile("1.5.0")
    assert install.installed_version() == "1.4.0"
    assert install.reconcile("1.5.0") == "upgrade"
    assert install.installed_version() == "1.5.0"
    assert len(attempts) == 2
