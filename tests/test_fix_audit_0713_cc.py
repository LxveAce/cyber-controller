from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

wt = pytest.importorskip("src.ui.qt.wardrive_tab")


def test_nonclobber_returns_path_when_free(tmp_path):
    p = str(tmp_path / "drive.csv")
    assert wt._nonclobber_path(p) == p


def test_nonclobber_rolls_over_existing_files(tmp_path):
    p = tmp_path / "drive.csv"
    p.write_text("first drive\n", encoding="utf-8")
    got = wt._nonclobber_path(str(p))
    assert got == str(tmp_path / "drive-1.csv")
    assert p.read_text(encoding="utf-8") == "first drive\n"


def test_nonclobber_finds_next_free_sibling(tmp_path):
    (tmp_path / "drive.csv").write_text("0", encoding="utf-8")
    (tmp_path / "drive-1.csv").write_text("1", encoding="utf-8")
    (tmp_path / "drive-2.csv").write_text("2", encoding="utf-8")
    assert wt._nonclobber_path(str(tmp_path / "drive.csv")) == str(tmp_path / "drive-3.csv")


def test_default_out_path_is_timestamped_csv():
    d = wt._default_out_path()
    base = os.path.basename(d)
    assert base.startswith("wardrive-wigle-") and base.endswith(".csv")
    assert base != "wardrive-wigle.csv"
