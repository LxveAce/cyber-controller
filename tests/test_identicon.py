"""A device should keep the same identicon across sessions and wherever it appears."""
from __future__ import annotations

import pytest

from src.core.identicon import Identicon, identicon


def test_is_deterministic():
    a = identicon("aa:bb:cc:dd:ee:ff")
    b = identicon("aa:bb:cc:dd:ee:ff")
    assert a == b
    assert isinstance(a, Identicon)


def test_notation_insensitive_same_face():
    # The key records the MAC as supplied. Only the pattern and colour should match across
    # spellings.
    def face(k):
        ic = identicon(k)
        return (ic.cells, ic.color)
    base = face("AA:BB:CC:DD:EE:FF")
    assert face("aabbccddeeff") == base
    assert face("aa-bb-cc-dd-ee-ff") == base
    assert face("  AA:BB:CC:DD:EE:FF  ") == base


def test_grid_is_left_right_symmetric():
    for key in ("aa:bb:cc:dd:ee:ff", "node-1234", "", "11:22:33:44:55:66"):
        ic = identicon(key, grid=5)
        for row in ic.cells:
            assert len(row) == 5
            for c in range(5):
                assert row[c] == row[5 - 1 - c], f"row not mirrored for {key!r}: {row}"
        assert len(ic.cells) == 5


def test_color_is_legible_band_not_near_black_or_white():
    # The colours need enough contrast to read against the dark UI.
    for key in ("aa:bb:cc:dd:ee:ff", "de:ad:be:ef:00:01", "meshnode", "1581F5XYZ", "x"):
        r, g, b = identicon(key).color
        assert all(0 <= v <= 255 for v in (r, g, b))
        brightness = (r + g + b) / 3
        assert 60 < brightness < 235, f"{key!r} colour {r,g,b} out of legible band"


def test_different_keys_generally_differ():
    faces = {(ic.cells, ic.color) for ic in
             (identicon(f"aa:bb:cc:dd:ee:{i:02x}") for i in range(32))}
    assert len(faces) >= 30   # allow a rare collision, but they must not collapse to a handful


def test_empty_key_resolves_not_raises():
    ic = identicon("")            # a nameless object must still get a (shared "unknown") face
    assert isinstance(ic, Identicon) and len(ic.cells) == 5


def test_grid_size_respected_and_validated():
    assert len(identicon("x", grid=7).cells) == 7
    assert all(len(r) == 7 for r in identicon("x", grid=7).cells)
    with pytest.raises(ValueError):
        identicon("x", grid=0)
