from __future__ import annotations

import pytest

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
