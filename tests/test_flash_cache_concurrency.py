"""Concurrent flashes share a cache path. Truncating it during a read can corrupt the board
even if esptool reports success. Serialize writes by destination and reuse completed
downloads.
"""

from __future__ import annotations

import threading

import pytest

flash_core = pytest.importorskip("src.core.flash_core")


@pytest.fixture(autouse=True)
def _clear_cache_session():
    for attr in ("_downloaded_paths", "_cache_path_locks"):
        obj = getattr(flash_core, attr, None)
        if obj is not None:
            obj.clear()
    yield
    for attr in ("_downloaded_paths", "_cache_path_locks"):
        obj = getattr(flash_core, attr, None)
        if obj is not None:
            obj.clear()


def test_download_to_downloads_once_under_concurrency(monkeypatch, tmp_path):
    payload = b"BOOTLOADER-IMAGE" * 4096
    calls: list[str] = []
    calls_lock = threading.Lock()
    start = threading.Barrier(4)

    def fake_get(url):
        with calls_lock:
            calls.append(url)
        return payload

    monkeypatch.setattr(flash_core, "_http_get", fake_get)

    results: dict[int, str] = {}
    errors: list[BaseException] = []

    def worker(i: int):
        try:
            start.wait()  # release all threads together to force contention
            results[i] = flash_core.download_to(
                "https://github.com/x/y/esp32_bootloader.bin",
                str(tmp_path), "esp32_bootloader.bin", lambda _s: None)
        except BaseException as exc:  # pragma: no cover - surfaced via the assert below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"concurrent download raised: {errors!r}"
    # Fetched exactly once; the other three flashes reused the completed file (no re-truncation).
    assert len(calls) == 1
    dest = tmp_path / "esp32_bootloader.bin"
    assert set(results.values()) == {str(dest)}
    # The cached image is byte-complete (never a truncated 0-byte / partial window).
    assert dest.read_bytes() == payload


def test_download_to_reuse_does_not_retruncate(monkeypatch, tmp_path):
    monkeypatch.setattr(flash_core, "_http_get", lambda url: b"REAL-IMAGE")

    dest = flash_core.download_to(
        "https://github.com/x/y/fw.bin", str(tmp_path), "fw.bin", lambda _s: None)

    # Stand in for "the exact bytes on disk that the first board's esptool is mid-read of": if the
    # second flash re-opens dest "wb" it truncates+overwrites these, corrupting the in-flight read.
    with open(dest, "wb") as f:
        f.write(b"READER-HOLDS-THIS")

    dest2 = flash_core.download_to(
        "https://github.com/x/y/fw.bin", str(tmp_path), "fw.bin", lambda _s: None)

    assert dest2 == dest
    assert (tmp_path / "fw.bin").read_bytes() == b"READER-HOLDS-THIS"


def test_download_and_extract_reuse_does_not_retruncate_member(monkeypatch, tmp_path):
    """The extracted member can still be open in another flash."""
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("merged.bin", b"MERGED-FW")
    monkeypatch.setattr(flash_core, "_http_get", lambda url: buf.getvalue())

    out = flash_core.download_and_extract(
        "https://github.com/x/y/bundle.zip", str(tmp_path), "bundle.zip", "merged.bin",
        lambda _s: None)

    # Stand in for the member bytes a concurrent flash's esptool is mid-read of.
    with open(out, "wb") as f:
        f.write(b"READER-HOLDS-THIS")

    out2 = flash_core.download_and_extract(
        "https://github.com/x/y/bundle.zip", str(tmp_path), "bundle.zip", "merged.bin",
        lambda _s: None)

    assert out2 == out
    with open(out, "rb") as f:
        assert f.read() == b"READER-HOLDS-THIS"  # reused, not re-extracted/re-truncated


def test_download_to_redownloads_when_url_changes_same_name(monkeypatch, tmp_path):
    """Releases can share a basename. Only matching URLs qualify for reuse."""
    served = {
        "https://github.com/x/a/firmware.bin": b"AAAA" * 8,
        "https://github.com/x/b/firmware.bin": b"BBBB" * 8,
    }
    monkeypatch.setattr(flash_core, "_http_get", lambda url: served[url])

    flash_core.download_to("https://github.com/x/a/firmware.bin", str(tmp_path), "firmware.bin", lambda _s: None)
    assert (tmp_path / "firmware.bin").read_bytes() == served["https://github.com/x/a/firmware.bin"]

    # Same basename, DIFFERENT url -> must re-download the new bytes, not reuse the cached ones.
    flash_core.download_to("https://github.com/x/b/firmware.bin", str(tmp_path), "firmware.bin", lambda _s: None)
    assert (tmp_path / "firmware.bin").read_bytes() == served["https://github.com/x/b/firmware.bin"], \
        "a same-name asset from a different url must re-download, not serve stale/wrong firmware"

    # Re-requesting the first url re-downloads too (dest now records b's url).
    flash_core.download_to("https://github.com/x/a/firmware.bin", str(tmp_path), "firmware.bin", lambda _s: None)
    assert (tmp_path / "firmware.bin").read_bytes() == served["https://github.com/x/a/firmware.bin"]


def test_download_and_extract_redownloads_when_zip_url_changes(monkeypatch, tmp_path):
    import io
    import zipfile

    def zip_bytes(member_data):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("merged.bin", member_data)
        return buf.getvalue()

    served = {
        "https://github.com/x/a/bundle.zip": zip_bytes(b"OLD-MERGED"),
        "https://github.com/x/b/bundle.zip": zip_bytes(b"NEW-MERGED"),
    }
    monkeypatch.setattr(flash_core, "_http_get", lambda url: served[url])

    out_a = flash_core.download_and_extract(
        "https://github.com/x/a/bundle.zip", str(tmp_path), "bundle.zip", "merged.bin", lambda _s: None)
    assert open(out_a, "rb").read() == b"OLD-MERGED"

    out_b = flash_core.download_and_extract(
        "https://github.com/x/b/bundle.zip", str(tmp_path), "bundle.zip", "merged.bin", lambda _s: None)
    assert out_b == out_a  # same flat-cache out path
    assert open(out_b, "rb").read() == b"NEW-MERGED", \
        "a same-name zip from a different url must re-extract the new release's member"
