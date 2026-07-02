"""Global installs can fall outside the project pin. Warn before invoking an incompatible
esptool.
"""

from __future__ import annotations

import pytest

flash_core = pytest.importorskip("src.core.flash_core")


@pytest.mark.parametrize("ver,unsupported", [
    ("5.3.0", False),
    ("4.7.0", False),   # lower supported boundary
    ("4.7", False),
    ("4.8", False),
    ("6.0.0", True),
    ("6.1.2", True),
    ("3.9", True),
    # Versions 4.0 through 4.6 predate support for chips such as the C5.
    ("4.6.1", True),
    ("4.5", True),
    ("4.0.0", True),
])
def test_unsupported_reason(monkeypatch, ver, unsupported):
    monkeypatch.setattr(flash_core, "esptool_version", lambda: ver)
    reason = flash_core.esptool_unsupported_reason()
    assert (reason is not None) == unsupported
    if unsupported:
        assert "esptool>=4.7,<6" in reason


def test_unknown_version_does_not_block(monkeypatch):
    monkeypatch.setattr(flash_core, "esptool_version", lambda: None)
    assert flash_core.esptool_unsupported_reason() is None


def test_warn_emitted_once_for_esptool_argv(monkeypatch):
    monkeypatch.setattr(flash_core, "_ESPTOOL_VERSION_WARNED", False, raising=False)
    monkeypatch.setattr(flash_core, "esptool_version", lambda: "6.0.0")
    lines: list[str] = []
    flash_core._warn_esptool_version_once(lines.append)
    flash_core._warn_esptool_version_once(lines.append)  # second call must be a no-op
    assert sum(1 for ln in lines if "unsupported" in ln) == 1


def test_no_warn_for_supported_version(monkeypatch):
    monkeypatch.setattr(flash_core, "_ESPTOOL_VERSION_WARNED", False, raising=False)
    monkeypatch.setattr(flash_core, "esptool_version", lambda: "5.3.0")
    lines: list[str] = []
    flash_core._warn_esptool_version_once(lines.append)
    assert lines == []
