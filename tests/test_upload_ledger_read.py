import re
from pathlib import Path
from unittest.mock import patch

import pytest

from src.core.uploads.ledger import DONE, Ledger


def test_missing_ledger_is_a_clean_start(tmp_path):
    ledger = Ledger(tmp_path / "ledger.json")
    assert not ledger.incomplete and ledger.entries() == {}


@pytest.mark.parametrize("data", [
    b"", b"{", b'{"files":{"a":{"service":{"state":"bad"}}}}',
], ids=["empty", "invalid", "bad-row"])
def test_incomplete_history_keeps_the_bytes_and_warning_after_save(tmp_path, data):
    path = tmp_path / "ledger.json"
    path.write_bytes(data)
    ledger = Ledger(path)
    assert ledger.incomplete
    ledger.set("b", "service", DONE, "", "")
    assert ledger.incomplete
    aside, = tmp_path.glob("ledger.unreadable-*")
    assert aside.read_bytes() == data
    assert not Ledger(path).incomplete


def test_unread_history_moves_once_before_the_first_save(tmp_path):
    path = tmp_path / "ledger.json"
    path.write_bytes(b"unread history")
    with patch.object(Path, "read_bytes", side_effect=PermissionError):
        ledger = Ledger(path)
    assert ledger.incomplete and path.read_bytes() == b"unread history"
    ledger.set("a", "service", DONE, "", "")
    ledger.set("b", "service", DONE, "", "")
    aside, = tmp_path.glob("ledger.unreadable-*")
    assert re.fullmatch(r"ledger\.unreadable-[0-9a-f]{12}", aside.name)
    assert aside.read_bytes() == b"unread history" and ledger.incomplete
    assert set(Ledger(path).entries()) == {"a", "b"}


def test_failed_move_preserves_unread_history_and_retries_on_save(tmp_path):
    path = tmp_path / "ledger.json"
    path.write_bytes(b"unread history")
    with patch.object(Path, "read_bytes", side_effect=PermissionError):
        ledger = Ledger(path)
    with patch("src.core.field.files.move_new", side_effect=PermissionError, create=True):
        with pytest.raises(PermissionError):
            ledger.set("a", "service", DONE, "", "")
    assert path.read_bytes() == b"unread history" and ledger.entries() == {}
    ledger.set("b", "service", DONE, "", "")
    aside, = tmp_path.glob("ledger.unreadable-*")
    assert aside.read_bytes() == b"unread history" and ledger.incomplete
