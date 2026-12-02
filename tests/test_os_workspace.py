"""OS workspace writes use stand-ins for enumeration, network, raw open, and read-back."""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from src.core import os_catalog as catalog
from src.core.backends import sd_backend as sd

_DETECT_WINDOWS = sd._detect_sd_windows


@pytest.mark.parametrize("image_id", ["tails", "kali", "arch", "parrot"])
def test_prepared_catalog_image_checks_bytes_before_a_write(image_id, tmp_path, monkeypatch):
    image = tmp_path / f"{image_id}.iso"
    image.write_bytes(b"image bytes")
    digest = hashlib.sha256(image.read_bytes()).hexdigest()
    entry = catalog.get_image(image_id)
    resolved = catalog.Resolved(image_id, "v", "https://example.invalid/image.iso", "iso",
                                "image_sig", sha256=digest, source="pinned")
    monkeypatch.setattr(catalog, "resolve", lambda *_a, **_k: resolved)
    monkeypatch.setattr(catalog, "download", lambda *_a, **_k: str(image))
    monkeypatch.setattr(catalog.sd, "write_image", lambda *_a, **_k: pytest.fail("raw write"))

    prepared = catalog.prepare_os_image(entry, str(tmp_path), lambda _line: None, online=False)

    assert prepared.image_path == str(image)
    assert prepared.verification == "sha256"
    assert prepared.digest == digest
    assert prepared.resolved.version == "v"


def test_unchecked_preparation_never_starts_a_write(tmp_path, monkeypatch):
    image = tmp_path / "image.iso"
    image.write_bytes(b"image bytes")
    entry = catalog.get_image("arch")
    resolved = catalog.Resolved("arch", "v", "https://example.invalid/image.iso", "iso",
                                "image_sig")
    monkeypatch.setattr(catalog, "resolve", lambda *_a, **_k: resolved)
    monkeypatch.setattr(catalog, "download", lambda *_a, **_k: str(image))
    monkeypatch.setattr(catalog.sd, "write_image", lambda *_a, **_k: pytest.fail("raw write"))

    assert catalog.prepare_os_image(entry, str(tmp_path), lambda _line: None).verification == "unverified"


def test_cli_uses_the_preparation_flow(tmp_path, monkeypatch):
    image = tmp_path / "arch.iso"
    image.write_bytes(b"image bytes")
    entry = catalog.get_image("arch")
    resolved = catalog.Resolved("arch", "v", "https://example.invalid/image.iso", "iso",
                                "image_sig")
    prepared = catalog.PreparedImage(entry, resolved, str(image), "digest", 11, "unverified")
    calls = []
    monkeypatch.setattr(catalog, "prepare_os_image",
                        lambda *args, **kwargs: calls.append((args, kwargs)) or prepared)
    monkeypatch.setattr(catalog, "resolve", lambda *_a, **_k: pytest.fail("separate resolve"))
    monkeypatch.setattr(catalog.sd, "detect_sd_cards", lambda _line: [
        {"device": "fake-disk", "name": "Fake", "size": 100, "bus": "USB"}])
    monkeypatch.setattr(catalog, "write_prepared_image", lambda *_a, **_k: 0, raising=False)

    assert catalog.run_os_flash_cli("arch", target="fake-disk", image=str(image),
                                    assume_yes=True, offline=True) == 0
    assert calls[0][1]["local_image"] == str(image)


def test_windows_selection_carries_identity_and_volume_labels(monkeypatch):
    row = {"Number": 9, "FriendlyName": "External SSD", "Size": 8_000_000,
           "BusType": "USB", "IsSystem": False, "IsBoot": False,
           "IsRemovable": False, "UniqueId": "disk-serial", "VolumeLabels": ["DATA", "BACKUP"]}
    monkeypatch.setattr(sd.subprocess, "run", lambda *_a, **_k: SimpleNamespace(
        returncode=0, stdout=json.dumps(row), stderr=""))

    lines = []
    cards = _DETECT_WINDOWS(lines.append)
    assert cards, lines
    card, = cards

    assert card["identity"] == "disk-serial"
    assert card["fixed"] is True
    assert card["labels"] == ["DATA", "BACKUP"]
    assert card["system"] is False and card["boot"] is False


def test_writer_refuses_a_reused_disk_path_before_raw_open(tmp_path, monkeypatch):
    image = tmp_path / "image.iso"
    image.write_bytes(b"image bytes")
    selected = {"device": "fake-disk", "name": "External", "size": 100, "bus": "USB",
                "removable": True, "identity": "original", "system": False, "boot": False,
                "fixed": True, "labels": ["DATA"]}
    swapped = dict(selected, identity="replacement")
    monkeypatch.setattr(sd, "detect_sd_cards", lambda _line: [swapped])
    monkeypatch.setattr(sd.platform, "system", lambda: "Windows")
    monkeypatch.setattr(sd, "_write_windows", lambda *_a, **_k: pytest.fail("raw open"))

    with pytest.raises(ValueError, match="identity"):
        sd.write_image(str(image), "fake-disk", lambda _line: None, confirmed=True,
                       expected_target=selected)
