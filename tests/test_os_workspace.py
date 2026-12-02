"""OS workspace writes use stand-ins for enumeration, network, raw open, and read-back."""

from __future__ import annotations

import hashlib

import pytest

from src.core import os_catalog as catalog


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
