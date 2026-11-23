from __future__ import annotations

import pytest

from tests.held_clock import HeldClock

web_auth = pytest.importorskip("src.security.web_auth")


def test_credentials_verify_correct() -> None:
    creds = web_auth.WebCredentials("admin", "secret")
    assert creds.verify("admin", "secret") is True


@pytest.mark.parametrize(
    "user, pw",
    [
        ("admin", "wrong"),
        ("root", "secret"),
        ("root", "wrong"),
        (None, "secret"),
        ("admin", None),
        ("", ""),               # empty
    ],
)
def test_credentials_verify_rejects(user, pw) -> None:
    creds = web_auth.WebCredentials("admin", "secret")
    assert creds.verify(user, pw) is False


def test_rate_limiter_allows_then_blocks() -> None:
    rl = web_auth.RateLimiter(2, 60)
    assert rl.allow("1.2.3.4") is True
    assert rl.allow("1.2.3.4") is True
    assert rl.allow("1.2.3.4") is False


def test_rate_limiter_keys_are_independent() -> None:
    rl = web_auth.RateLimiter(1, 60)
    assert rl.allow("a") is True
    assert rl.allow("a") is False
    assert rl.allow("b") is True


def test_rate_limiter_evicts_stale_keys(monkeypatch) -> None:
    """Expire idle clients so one-off requests cannot grow the IP table indefinitely."""
    clock = {"t": 1000.0}
    monkeypatch.setattr(web_auth.time, "monotonic", lambda: clock["t"])

    rl = web_auth.RateLimiter(max_events=5, window_seconds=10.0)
    for i in range(50):
        assert rl.allow(f"10.0.0.{i}") is True
    assert len(rl._hits) == 50

    # Only the new client's request falls inside the window.
    clock["t"] += 100.0
    assert rl.allow("192.168.1.1") is True
    assert len(rl._hits) == 1


def test_rate_limiter_counts_by_the_clock_it_is_given() -> None:
    clock = HeldClock()
    rl = web_auth.RateLimiter(2, 10.0, clock=clock)
    # The first look at the clock sweeps, and a sweep drops a key whose newest request is a
    # window old. The two requests that count come after it, so that the window is what
    # decides at the end and not a sweep that happens at the same moment.
    assert rl.allow("early") is True
    clock.now += 3
    assert [rl.allow("a") for _ in range(3)] == [True, True, False]

    clock.now += 9
    assert rl.allow("a") is False, "the first two are still in the window"

    clock.now += 1
    assert rl.allow("a") is True, "a window of 10 seconds has gone by since the first two"
    assert rl.allow("a") is True
    assert rl.allow("a") is False


def test_csrf_valid_matching() -> None:
    tok = web_auth.new_csrf_token()
    assert web_auth.csrf_valid(tok, tok) is True


@pytest.mark.parametrize(
    "expected, provided",
    [
        ("token-value", "x"),
        ("token-value", None),
        (None, "token-value"),
        (None, None),
        ("", ""),
    ],
)
def test_csrf_valid_rejects(expected, provided) -> None:
    assert web_auth.csrf_valid(expected, provided) is False


@pytest.mark.parametrize("provided", ["café", "tokén", "❤", "abc\x80def"])
def test_csrf_valid_rejects_non_ascii_without_raising(provided) -> None:
    """compare_digest raises TypeError for non-ASCII strings. Invalid tokens should return
    403."""
    expected = web_auth.new_csrf_token()  # ASCII url-safe base64
    assert web_auth.csrf_valid(expected, provided) is False
    assert web_auth.csrf_valid(provided, expected) is False


def test_secret_key_at_least_32_bytes(tmp_path, monkeypatch) -> None:
    # Keep the signing key out of the user's home directory.
    key_file = tmp_path / "web_secret.key"
    monkeypatch.setattr(web_auth, "_CONFIG_DIR", tmp_path, raising=True)
    monkeypatch.setattr(web_auth, "_SECRET_KEY_FILE", key_file, raising=True)

    key = web_auth.load_or_create_secret_key()
    assert isinstance(key, (bytes, bytearray))
    assert len(key) >= 32

    # Persisting the key lets sessions survive a restart.
    assert web_auth.load_or_create_secret_key() == key


def test_generated_web_password_goes_to_console_not_logs(monkeypatch, capsys) -> None:
    """Show the one-time password only on stderr. Log handlers may write to disk."""
    import logging
    import re

    monkeypatch.delenv("CC_WEB_PASS", raising=False)
    monkeypatch.delenv("CC_WEB_USER", raising=False)

    records: list[str] = []

    class _Capture(logging.Handler):
        def emit(self, r):
            records.append(r.getMessage())

    lg = logging.getLogger("test_web_auth_generated")
    lg.setLevel(logging.DEBUG)
    lg.addHandler(_Capture())

    _creds, generated = web_auth.resolve_web_credentials(lg)
    assert generated

    err = capsys.readouterr().err
    # Match the indented value line. A loose match can span the newline after the header and
    # capture the next label.
    m = re.search(r"(?m)^\s+password:\s*(\S+)", err)
    assert m, f"generated password not shown on the console: {err!r}"
    shown_pw = m.group(1)
    assert ":" not in shown_pw, f"captured a label, not the password: {shown_pw!r}"

    assert all(shown_pw not in rec for rec in records), "generated web password leaked into logs"
    assert any("shown on the console" in rec for rec in records)
