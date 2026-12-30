"""A short response must never become a cached image. Both download paths need to check the
declared length.
"""
from __future__ import annotations

from io import BytesIO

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


@pytest.mark.parametrize("body, declared", [(b"abc", 6), (b"abcdef", 6), (b"abc", None)])
def test_os_download_length(tmp_path, monkeypatch, data_root, body, declared):
    response = oc.requests.Response()
    response.status_code = 200
    response.raw = BytesIO(body)
    if declared is not None:
        response.headers["Content-Length"] = str(declared)
    monkeypatch.setattr(oc.requests, "get", lambda *a, **k: response)
    entry = oc.get_image("arch")
    entry.pinned = {"image_url": _OS_URL}
    if declared and len(body) < declared:
        with pytest.raises(ValueError, match="ended early"):
            oc.prepare_os_image(entry, str(tmp_path), _noline, online=False)
        assert not list(data_root.rglob("*.iso"))
    else:
        prepared = oc.prepare_os_image(entry, str(tmp_path), _noline, online=False)
        with open(prepared.image_path, "rb") as fh:
            assert fh.read() == body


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
