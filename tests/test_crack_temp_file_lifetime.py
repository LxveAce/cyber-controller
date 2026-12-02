"""A scratch hash line stays only while a tool tree may still be reading it."""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from src.core import crack_pipeline as cp
from src.core import flash_engine
from tests.test_web_crack_run import _app, _http, _store_with_pmkid


@pytest.mark.parametrize("seen_gone", [True, False])
def test_web_keeps_hash_line_only_for_unseen_tree(tmp_path, monkeypatch, seen_gone):
    from src.ui.web import app as web_app

    original_mkdtemp = web_app.tempfile.mkdtemp
    monkeypatch.setattr(web_app.tempfile, "mkdtemp",
                        lambda **kwargs: original_mkdtemp(dir=tmp_path, **kwargs))
    store = _store_with_pmkid("password1")
    app, socketio = _app(store)
    events = []
    monkeypatch.setattr(socketio, "emit", lambda name, body: events.append((name, body)))
    monkeypatch.setattr(socketio, "start_background_task", lambda target: target())
    monkeypatch.setattr(cp, "detect_tools", lambda: {})
    paths = []

    def fake_hashcat(hash_file, *_args, **_kwargs):
        paths.append(Path(hash_file))
        return cp.CrackResult(detail="tool stopped", tree_seen_gone=seen_gone)

    monkeypatch.setattr(cp, "run_hashcat", fake_hashcat)
    c, token = _http(app)
    wordlist = tmp_path / "words.txt"
    wordlist.write_text("candidate\n", encoding="utf-8")
    response = c.post("/api/crack/run", json={"consent": True, "engine": "hashcat",
                 "capture_key": store.all()[0].key, "wordlist": str(wordlist)},
                 headers={"X-CSRF-Token": token})

    assert response.status_code == 202
    path = paths[0]
    done = next(body for name, body in events if name == "crack_done")
    assert path.parent.name.startswith(flash_engine.CRACK_SCRATCH_FOLDER)
    assert bool(path.exists()) is not seen_gone
    assert bool(path.parent.exists()) is not seen_gone
    if not seen_gone:
        assert path.name in done["detail"]
        assert str(path.parent) not in done["detail"]
        assert "not seen gone" in done["detail"]


def test_flash_age_cleanup_recognizes_retained_crack_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(flash_engine.tempfile, "gettempdir", lambda: str(tmp_path))
    now = time.time()
    old = tmp_path / "cc-crack-a1b2c3d4"
    young = tmp_path / "cc-crack-b1b2c3d4"
    foreign = tmp_path / "other-crack-a1b2c3d4"
    for folder in (old, young, foreign):
        folder.mkdir()
        (folder / "line.hc22000").write_text("hash line", encoding="utf-8")
    os.utime(old, (now - 2 * 86400,) * 2)
    os.utime(foreign, (now - 2 * 86400,) * 2)
    flash_engine._remove_what_flashes_left(now)
    assert not old.exists()
    assert young.exists() and foreign.exists()
