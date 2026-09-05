"""A retry after HTTP 429 needs the caller's timeout and the full upload. Reusing a handle at EOF
would send an empty file and produce a misleading scan result. All requests are fake.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

# scripts/ is not an importable package, so load the module straight from its file.
_MOD_PATH = Path(__file__).resolve().parent.parent / "scripts" / "vt_release_scan.py"
_spec = importlib.util.spec_from_file_location("vt_release_scan", _MOD_PATH)
vt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vt)


class _Resp:
    def __init__(self, status_code: int, payload=None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    """Skip the retry and polling delays."""
    monkeypatch.setattr(vt.time, "sleep", lambda *_a, **_k: None)


def test_api_retry_keeps_caller_timeout(monkeypatch):
    seen_timeouts: list = []

    calls = {"n": 0}

    def fake_request(method, url, headers=None, timeout=None, **kw):
        seen_timeouts.append(timeout)
        calls["n"] += 1
        if calls["n"] == 1:
            return _Resp(429)
        return _Resp(200, {"ok": True})

    monkeypatch.setattr(vt.requests, "request", fake_request)

    r = vt.api("GET", "https://vt.example/x", "KEY", timeout=600)

    assert r.status_code == 200
    assert seen_timeouts == [600, 600], (
        "retry lost the caller's timeout (fell back to the 120s default)"
    )


def test_stats_for_reuploads_full_file_after_rate_limit(monkeypatch, tmp_path):
    content = b"REAL-BINARY-CONTENT-" * 100
    binpath = tmp_path / "cyber-controller-linux-x64"
    binpath.write_bytes(content)

    posted_bodies: list[bytes] = []
    post_calls = {"n": 0}

    def fake_request(method, url, headers=None, timeout=None, **kw):
        if method == "GET" and url.endswith("/files/upload_url"):
            return _Resp(200, {"data": "https://upload.example/slot"})
        if method == "GET" and "/files/" in url:
            return _Resp(404)
        if method == "POST":
            # Consume the upload on each attempt as requests would.
            fh = kw["files"]["file"][1]
            posted_bodies.append(fh.read())
            post_calls["n"] += 1
            if post_calls["n"] == 1:
                return _Resp(429)
            return _Resp(200, {"data": {"id": "analysis-xyz"}})
        if method == "GET" and "/analyses/" in url:
            return _Resp(200, {"data": {"attributes": {
                "status": "completed",
                "stats": {"malicious": 0, "suspicious": 0, "undetected": 70, "harmless": 5},
            }}})
        raise AssertionError(f"unexpected request: {method} {url}")

    monkeypatch.setattr(vt.requests, "request", fake_request)

    sha, stats = vt.stats_for(str(binpath), "KEY")

    assert post_calls["n"] == 2, "expected the POST to be retried once after the 429"
    assert posted_bodies == [content, content], (
        f"retry re-sent {len(posted_bodies[1]) if len(posted_bodies) > 1 else 'no'} bytes; "
        "the upload stream was not rewound before the retry"
    )
    assert stats == {"malicious": 0, "suspicious": 0, "undetected": 70, "harmless": 5}


# Bad credentials, service errors and exhausted retries must raise VTError. Calling these scans
# pending could let the release check succeed without a result.


def test_api_raises_on_persistent_rate_limit(monkeypatch):
    def fake_request(method, url, headers=None, timeout=None, **kw):
        return _Resp(429)

    monkeypatch.setattr(vt.requests, "request", fake_request)

    with pytest.raises(vt.VTError):
        vt.api("GET", "https://vt.example/x", "KEY")


def test_stats_for_raises_on_auth_error(monkeypatch, tmp_path):
    binpath = tmp_path / "cyber-controller-linux-x64"
    binpath.write_bytes(b"BINARY")

    def fake_request(method, url, headers=None, timeout=None, **kw):
        return _Resp(401)

    monkeypatch.setattr(vt.requests, "request", fake_request)

    with pytest.raises(vt.VTError):
        vt.stats_for(str(binpath), "BAD-KEY")


def test_stats_for_raises_when_poll_errors(monkeypatch, tmp_path):
    """A failed poll after a successful upload still counts as an error."""
    binpath = tmp_path / "cyber-controller-linux-x64"
    binpath.write_bytes(b"FRESH-BINARY")

    def fake_request(method, url, headers=None, timeout=None, **kw):
        if method == "GET" and url.endswith("/files/upload_url"):
            return _Resp(200, {"data": "https://upload.example/slot"})
        if method == "GET" and "/files/" in url:
            return _Resp(404)
        if method == "POST":
            return _Resp(200, {"data": {"id": "analysis-xyz"}})
        if method == "GET" and "/analyses/" in url:
            return _Resp(500)
        raise AssertionError(f"unexpected request: {method} {url}")

    monkeypatch.setattr(vt.requests, "request", fake_request)

    with pytest.raises(vt.VTError):
        vt.stats_for(str(binpath), "KEY")


def test_stats_for_returns_pending_when_analysis_still_running(monkeypatch, tmp_path):
    """A successful upload can remain pending if analysis outlasts the polling window."""
    binpath = tmp_path / "cyber-controller-linux-x64"
    binpath.write_bytes(b"FRESH-BINARY")

    def fake_request(method, url, headers=None, timeout=None, **kw):
        if method == "GET" and url.endswith("/files/upload_url"):
            return _Resp(200, {"data": "https://upload.example/slot"})
        if method == "GET" and "/files/" in url:
            return _Resp(404)
        if method == "POST":
            return _Resp(200, {"data": {"id": "analysis-xyz"}})
        if method == "GET" and "/analyses/" in url:
            return _Resp(200, {"data": {"attributes": {"status": "queued"}}})
        raise AssertionError(f"unexpected request: {method} {url}")

    monkeypatch.setattr(vt.requests, "request", fake_request)

    sha, stats = vt.stats_for(str(binpath), "KEY")
    assert stats is None, "a still-running analysis is legitimately pending, not a failure"


class _FakeCompleted:
    def __init__(self, stdout=""):
        self.stdout = stdout


def test_main_fails_loudly_on_scan_error(monkeypatch, tmp_path):
    """Authentication failures need a failed scan row and a nonzero exit status."""
    bindir = tmp_path / "dist"
    bindir.mkdir()
    (bindir / "cyber-controller-linux-x64").write_bytes(b"BINARY-CONTENT")

    def fake_request(method, url, headers=None, timeout=None, **kw):
        return _Resp(401)

    monkeypatch.setattr(vt.requests, "request", fake_request)

    def fake_run(cmd, *a, **kw):
        if "view" in cmd and "isDraft" in cmd:
            return _FakeCompleted(stdout="true\n")
        if "view" in cmd:
            return _FakeCompleted(stdout="existing release notes\n")
        return _FakeCompleted()

    monkeypatch.setattr(vt.subprocess, "run", fake_run)
    monkeypatch.setenv("VT_API_KEY", "revoked-key")
    monkeypatch.setattr(vt.sys, "argv", ["vt_release_scan.py", "v9.9.9", str(bindir)])
    monkeypatch.chdir(tmp_path)  # main() writes _vt_body.md into cwd

    rc = vt.main()

    assert rc != 0, "a scan that could not be established must fail the release step (nonzero exit)"
    written = (tmp_path / "_vt_body.md").read_text(encoding="utf-8")
    assert "scan FAILED" in written, "the failed file must be labeled FAILED in the notes"
    assert "_scan pending_" not in written, "a real auth failure must not masquerade as 'pending'"


def test_main_aborts_notes_edit_if_no_longer_draft(monkeypatch, tmp_path):
    """A release can become public during a long scan. Recheck draft status before editing its
    notes.
    """
    bindir = tmp_path / "dist"
    bindir.mkdir()
    (bindir / "cyber-controller-linux-x64").write_bytes(b"BINARY-CONTENT")

    def fake_request(method, url, headers=None, timeout=None, **kw):
        return _Resp(200, {"data": {"attributes": {"last_analysis_stats":
            {"malicious": 0, "suspicious": 0, "undetected": 70, "harmless": 5}}}})

    monkeypatch.setattr(vt.requests, "request", fake_request)

    edited = {"n": 0}

    def fake_run(cmd, *a, **kw):
        if "view" in cmd and "isDraft" in cmd:
            return _FakeCompleted(stdout="false\n")
        if "edit" in cmd:
            edited["n"] += 1
        return _FakeCompleted(stdout="notes\n")

    monkeypatch.setattr(vt.subprocess, "run", fake_run)
    monkeypatch.setenv("VT_API_KEY", "k")
    monkeypatch.setattr(vt.sys, "argv", ["vt_release_scan.py", "v9.9.9", str(bindir)])
    monkeypatch.chdir(tmp_path)

    with pytest.raises(vt.VTError):
        vt.main()
    assert edited["n"] == 0, "must not edit the notes of a release that is no longer a draft"


def _complete(malicious=0, suspicious=0, undetected=60, harmless=5):
    return {"malicious": malicious, "suspicious": suspicious,
            "undetected": undetected, "harmless": harmless,
            "timeout": 0, "type-unsupported": 3, "failure": 0}


def test_tally_counts_detections_and_engines():
    assert vt.tally(_complete(malicious=2, suspicious=1)) == (3, 68)


def test_tally_clean_scan():
    assert vt.tally(_complete()) == (0, 65)


def test_tally_pending_is_incomplete():
    with pytest.raises(vt.VTError):
        vt.tally(None)


def test_tally_empty_stats_is_incomplete():
    with pytest.raises(vt.VTError):
        vt.tally({})


def test_tally_non_dict_is_malformed():
    for bad in ("nope", 5, [1, 2]):
        with pytest.raises(vt.VTError):
            vt.tally(bad)


def test_tally_zero_evaluated_engines_is_incomplete():
    """A dict full of zeros (an analysis with no engine results) must fail, not read as 0/0."""
    with pytest.raises(vt.VTError):
        vt.tally({"malicious": 0, "suspicious": 0, "undetected": 0, "harmless": 0})


def test_tally_only_nonengine_buckets_is_incomplete():
    """Timeouts, unsupported files and engine errors alone provide no evidence of a scan."""
    with pytest.raises(vt.VTError):
        vt.tally({"malicious": 0, "suspicious": 0, "undetected": 0, "harmless": 0,
                  "timeout": 4, "type-unsupported": 2, "failure": 1})


def test_tally_non_integer_stat_is_malformed():
    with pytest.raises(vt.VTError):
        vt.tally({"malicious": "2", "undetected": 60, "harmless": 0, "suspicious": 0})
    with pytest.raises(vt.VTError):  # bool must not pass as an int count
        vt.tally({"malicious": True, "undetected": 60, "harmless": 0, "suspicious": 0})


def _bins(tmp_path, n=2):
    paths = []
    for i in range(n):
        p = tmp_path / f"cyber-controller-v2.0.1-plat{i}"
        p.write_bytes(b"binary-%d" % i)
        paths.append(str(p))
    return paths


def test_build_rows_all_clean_passes(tmp_path):
    files = _bins(tmp_path)
    rows, failed, flagged = vt.build_rows(
        files, lambda f: ("deadbeef", _complete()), sleep=lambda *_: None)
    assert failed is False and flagged == []
    assert len(rows) == 2 and all("0/65" in r for r in rows)


def test_build_rows_empty_file_list_fails():
    rows, failed, flagged = vt.build_rows([], lambda f: ("x", _complete()), sleep=lambda *_: None)
    assert failed is True and rows == []


def test_build_rows_pending_fails_with_honest_row(tmp_path):
    files = _bins(tmp_path, 1)
    rows, failed, flagged = vt.build_rows(files, lambda f: ("sha", None), sleep=lambda *_: None)
    assert failed is True and "scan FAILED" in rows[0]


def test_build_rows_vterror_fails_with_honest_row(tmp_path):
    files = _bins(tmp_path, 1)

    def boom(f):
        raise vt.VTError("bad key")

    rows, failed, flagged = vt.build_rows(files, boom, sleep=lambda *_: None)
    assert failed is True and "scan FAILED" in rows[0]


def test_build_rows_detections_are_flagged_not_dismissed(tmp_path):
    files = _bins(tmp_path, 1)
    rows, failed, flagged = vt.build_rows(
        files, lambda f: ("sha", _complete(malicious=3)), sleep=lambda *_: None)
    # A completed scan with detections requires review.
    assert failed is False
    assert flagged == ["cyber-controller-v2.0.1-plat0"]
    assert "3/" in rows[0]


def test_build_rows_mixed_batch_fails_on_any_incomplete(tmp_path):
    files = _bins(tmp_path, 2)
    seq = iter([("a", _complete()), ("b", None)])
    rows, failed, flagged = vt.build_rows(files, lambda f: next(seq), sleep=lambda *_: None)
    assert failed is True
    assert len(rows) == 2
