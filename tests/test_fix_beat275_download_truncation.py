"""A short response must never become a cached image. Both download paths need to check the
declared length.
"""
from __future__ import annotations

import pytest

from src.core import os_catalog as oc
from src.core.backends import sd_backend as sd

_OS_URL = "https://cdimage.kali.org/x.iso"
_SD_URL = "https://github.com/o/r/releases/download/v1/pi.img"


def _resp(chunks, *, declared):
    class _R:
        is_redirect = False
        is_permanent_redirect = False
        headers = {"content-length": str(declared)} if declared is not None else {}
        closed = False

        def raise_for_status(self):
            pass

        def iter_content(self, chunk_size=1):
            return iter(chunks)

        def close(self):
            self.closed = True

    return _R()


def _noline(*_a, **_k):
    pass


def test_os_download_truncated_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(oc.requests, "get", lambda *a, **k: _resp([b"abc"], declared=6))
    with pytest.raises(ValueError, match="incomplete"):
        oc.download(_OS_URL, str(tmp_path), _noline)


def test_os_download_complete_succeeds(tmp_path, monkeypatch):
    monkeypatch.setattr(oc.requests, "get", lambda *a, **k: _resp([b"abc", b"def"], declared=6))
    out = oc.download(_OS_URL, str(tmp_path), _noline)
    with open(out, "rb") as fh:
        assert fh.read() == b"abcdef"


def test_os_download_no_content_length_succeeds(tmp_path, monkeypatch):
    """With no declared length, the digest is the remaining integrity check."""
    monkeypatch.setattr(oc.requests, "get", lambda *a, **k: _resp([b"abc"], declared=None))
    out = oc.download(_OS_URL, str(tmp_path), _noline)
    with open(out, "rb") as fh:
        assert fh.read() == b"abc"


def test_sd_download_truncated_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(sd.requests, "get", lambda *a, **k: _resp([b"abc"], declared=6))
    with pytest.raises(ValueError, match="incomplete"):
        sd.download_image(_SD_URL, str(tmp_path), _noline)


def test_sd_download_truncated_leaves_no_cache_file(tmp_path, monkeypatch):
    monkeypatch.setattr(sd.requests, "get", lambda *a, **k: _resp([b"abc"], declared=6))
    with pytest.raises(ValueError):
        sd.download_image(_SD_URL, str(tmp_path), _noline)
    assert list(tmp_path.iterdir()) == [], "truncated download must not reach the cache"


def test_sd_download_complete_succeeds(tmp_path, monkeypatch):
    monkeypatch.setattr(sd.requests, "get", lambda *a, **k: _resp([b"abc", b"def"], declared=6))
    out = sd.download_image(_SD_URL, str(tmp_path), _noline)
    with open(out, "rb") as fh:
        assert fh.read() == b"abcdef"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
