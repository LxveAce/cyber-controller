"""Two desktop processes competing for the last recording request."""
import json
import multiprocessing
from contextlib import nullcontext
from unittest.mock import patch

import pytest

from src.core import recording_ledger as history
from src.security.file_lock import advisory_lock


def _write_first(path, ready, resume):
    write = history.files.atomic_write_private

    def paused_write(target, data):
        ready.set()
        assert resume.wait(30)
        write(target, data)

    with patch.object(history.files, "atomic_write_private", paused_write):
        history.Ledger(path).record("first")


def test_only_one_process_can_take_the_last_slot(tmp_path):
    path = tmp_path / "starts.json"
    earlier = [{"name": f"old-{i}", "requested_at": i} for i in range(history.LIMIT - 1)]
    path.write_text(json.dumps(earlier), encoding="utf-8")
    ctx = multiprocessing.get_context("spawn")
    ready, resume = ctx.Event(), ctx.Event()
    first = ctx.Process(target=_write_first, args=(path, ready, resume))
    first.start()

    def competing_lock(lock_path):
        resume.set()
        return advisory_lock(lock_path)

    try:
        assert ready.wait(30)
        # Without a lock, the second writer finishes before the first publishes its rows.
        with patch.object(history, "advisory_lock", competing_lock, create=True):
            with pytest.raises(history.Full):
                history.Ledger(path).record("second")
    finally:
        resume.set()
        first.join(30)
    assert first.exitcode == 0
    rows = history.Ledger(path).read()
    assert rows[:-1] == earlier and rows[-1]["name"] == "first"


def test_an_unavailable_lock_leaves_the_recording_history_alone(tmp_path):
    path = tmp_path / "starts.json"
    path.write_bytes(b"[]")
    with patch.object(history, "advisory_lock", return_value=nullcontext(False), create=True):
        with pytest.raises(history.Unavailable):
            history.Ledger(path).record("another")
    assert path.read_bytes() == b"[]"
