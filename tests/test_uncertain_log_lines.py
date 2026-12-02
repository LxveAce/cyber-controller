"""A late write error leaves the line's disk outcome uncertain."""

import logging

from src.core import log_files


def test_a_line_written_before_a_late_error_is_not_called_lost(tmp_path, monkeypatch):
    path = tmp_path / "app.log"
    handler = log_files.KeptLogHandler(str(path), file_bytes=10000, files=2)
    handler.setFormatter(logging.Formatter("%(message)s"))
    real_flush = handler.flush

    def raised_after_flush():
        real_flush()
        raise OSError(5, "late write error")

    monkeypatch.setattr(handler, "flush", raised_after_flush)
    handler.emit(logging.makeLogRecord({"msg": "already saved", "levelno": logging.INFO}))
    monkeypatch.setattr(handler, "flush", real_flush)
    handler.emit(logging.makeLogRecord({"msg": "next", "levelno": logging.INFO}))
    handler.close()
    assert "already saved" in path.read_text(encoding="utf-8")
    assert "1 line may not have been written to a file." in path.read_text(encoding="utf-8")
