"""A backup of a board's flash is kept for the person's account only.

A full flash dump includes the NVS partition, which stores Wi-Fi SSIDs and passwords and other
secrets of the device. With no explicit permissions the backups folder and its files are
readable by every account of the machine: on POSIX, under umask 022, a 0755 folder and 0644
files. ``kept_files.secure_dir`` and ``secure_file`` apply 0o700 and 0o600 on POSIX and an
owner-only NTFS ACL on Windows (``win_acl.secure_dir``, ``restrict_to_current_user``).

These tests run on Windows too, where ``os.chmod(..., 0o600)`` does nothing. So they check that
the Windows half is asked, with the path it was handed. What the store does with the two
helpers is in ``tests/test_backup_store.py`` and in the tests of the engine's backup.
"""

from __future__ import annotations

from src.core import backup as bmod
from src.core import kept_files
from src.security import win_acl


def test_secure_helpers_invoke_chmod_and_win_acl(tmp_path, monkeypatch):
    """The helpers themselves must reach the win_acl layer with the exact path they were handed."""
    d = tmp_path / "backups"
    d.mkdir()
    f = d / "dump.bin"
    f.write_bytes(b"\x00" * 16)

    secured_dirs: list[str] = []
    restricted: list[str] = []
    modes: list[tuple[str, int]] = []
    monkeypatch.setattr(win_acl, "secure_dir", lambda p: secured_dirs.append(str(p)) or True)
    monkeypatch.setattr(
        win_acl, "restrict_to_current_user", lambda p, **k: restricted.append(str(p)) or True
    )
    monkeypatch.setattr(kept_files.os, "chmod", lambda p, mode: modes.append((str(p), mode)))

    kept_files.secure_dir(str(d))
    kept_files.secure_file(str(f))

    assert str(d) in secured_dirs
    assert str(f) in restricted
    assert modes == [(str(d), 0o700), (str(f), 0o600)], (
        "on POSIX the mode is what keeps every other account out")


def test_the_helpers_never_stop_a_backup(tmp_path, monkeypatch):
    """Keeping a path to one account is best effort. A machine where it cannot be done still
    gets its backup."""
    def cannot(*_args, **_how):
        raise OSError("no such thing here")

    monkeypatch.setattr(win_acl, "secure_dir", cannot)
    monkeypatch.setattr(win_acl, "restrict_to_current_user", cannot)
    monkeypatch.setattr(kept_files.os, "chmod", cannot)
    f = tmp_path / "dump.bin"
    f.write_bytes(b"\x00" * 16)

    kept_files.secure_dir(str(tmp_path))
    kept_files.secure_file(str(f))
    sha = bmod.write_meta(str(f), chip="esp32", port="PORT-OF-A-TEST", flash_size="0x1000",
                          size_detected=True)

    assert len(sha) == 64 and (tmp_path / "dump.bin.meta").is_file()
