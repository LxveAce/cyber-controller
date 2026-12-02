"""Qt's crack worker uses the same scratch lifetime as the web worker."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PyQt5")

from PyQt5.QtWidgets import QApplication

from src.core import crack_pipeline as cp
from src.core import flash_engine
from src.ui.qt import crack_lab_tab as clt


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("seen_gone", [True, False])
def test_qt_hashcat_keeps_file_only_for_unseen_tree(tmp_path, monkeypatch, qapp, seen_gone):
    original_mkdtemp = clt.tempfile.mkdtemp
    monkeypatch.setattr(clt.tempfile, "mkdtemp",
                        lambda **kwargs: original_mkdtemp(dir=tmp_path, **kwargs))
    monkeypatch.setattr(cp, "detect_tools", lambda: {})
    monkeypatch.setattr(cp, "convert_capture", lambda *_args, **_kwargs: 1)
    paths = []

    def fake_hashcat(hash_file, *_args, **_kwargs):
        paths.append(Path(hash_file))
        return cp.CrackResult(detail="tool stopped", tree_seen_gone=seen_gone)

    monkeypatch.setattr(cp, "run_hashcat", fake_hashcat)
    worker = clt._CrackWorker("capture.pcap", "words.txt", "hashcat")
    outcomes = []
    worker.done.connect(outcomes.append)
    worker.run()
    path = paths[0]
    assert bool(path.exists()) is not seen_gone
    assert path.parent.name.startswith(flash_engine.CRACK_SCRATCH_FOLDER)
    if not seen_gone:
        assert path.name in outcomes[0].detail
        assert str(path.parent) not in outcomes[0].detail


def test_qt_converter_unseen_tree_keeps_file_and_skips_hashcat(tmp_path, monkeypatch, qapp):
    original_mkdtemp = clt.tempfile.mkdtemp
    monkeypatch.setattr(clt.tempfile, "mkdtemp",
                        lambda **kwargs: original_mkdtemp(dir=tmp_path, **kwargs))
    monkeypatch.setattr(cp, "detect_tools", lambda: {})
    paths = []

    def fake_convert(_capture, hash_file, *_args, **_kwargs):
        paths.append(Path(hash_file))
        raise cp.ToolTreeUnseen("the converter tree was not seen gone")

    monkeypatch.setattr(cp, "convert_capture", fake_convert)
    monkeypatch.setattr(cp, "run_hashcat", lambda *_args, **_kwargs: pytest.fail("hashcat ran"))
    worker = clt._CrackWorker("capture.pcap", "words.txt", "hashcat")
    outcomes = []
    worker.done.connect(outcomes.append)
    worker.run()
    assert paths[0].exists()
    assert not outcomes[0].tree_seen_gone
    assert paths[0].name in outcomes[0].detail
