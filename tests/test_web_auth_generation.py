"""Each credential snapshot carries a random generation that stays in memory. Restarting,
changing the password or clearing it invalidates existing cookies and sockets. All files stay
under tmp_path."""

from __future__ import annotations

import logging
import threading

import pytest

from src.security import web_auth


@pytest.fixture
def isolated(data_root, monkeypatch):
    data_root.mkdir()
    monkeypatch.delenv("CC_WEB_PASS", raising=False)
    monkeypatch.delenv("CC_WEB_USER", raising=False)
    return data_root


def test_new_instance_has_a_nonempty_generation():
    creds = web_auth.WebCredentials("admin", "pw-123456")
    assert isinstance(creds.generation, str) and len(creds.generation) >= 16


def test_two_instances_have_distinct_generations():
    a = web_auth.WebCredentials("admin", "pw-123456")
    b = web_auth.WebCredentials("admin", "pw-123456")
    assert a.generation != b.generation  # random, not derived from the password


def test_generation_is_not_persisted_fresh_each_resolve(isolated):
    """Resolving the same saved password in a new process must invalidate old cookies."""
    web_auth.save_web_password("ace", "hunter2pw")
    c1, _ = web_auth.resolve_web_credentials(logging.getLogger("t"))
    c2, _ = web_auth.resolve_web_credentials(logging.getLogger("t"))
    assert c1.verify("ace", "hunter2pw") and c2.verify("ace", "hunter2pw")
    assert c1.generation != c2.generation


def test_verify_generation_returns_the_snapshot_generation():
    creds = web_auth.WebCredentials("admin", "pw-123456")
    gen = creds.verify_generation("admin", "pw-123456")
    assert gen == creds.generation
    assert creds.verify_generation("admin", "wrong") is None
    assert creds.verify_generation(None, None) is None


def test_publish_record_rotates_generation_and_can_take_an_explicit_one():
    creds = web_auth.WebCredentials("admin", "old-password")
    g0 = creds.generation
    g1 = creds.publish_record("ace", *web_auth._new_record("new-password"))
    assert g1 != g0 and creds.generation == g1
    explicit = web_auth._new_generation()
    g2 = creds.publish_record("ace", *web_auth._new_record("newer-pw"), generation=explicit)
    assert g2 == explicit and creds.generation == explicit


def test_rotate_generation_keeps_password_changes_token():
    creds = web_auth.WebCredentials("admin", "keepme-123")
    old = creds.generation
    new = creds.rotate_generation()
    assert new != old and creds.generation == new
    assert creds.verify("admin", "keepme-123")


def test_apply_web_password_returns_new_generation_and_rotates(isolated):
    creds = web_auth.WebCredentials("admin", "old-password")
    g0 = creds.generation
    g1 = web_auth.apply_web_password(creds, "brand-new-pw", "ace")
    assert g1 == creds.generation and g1 != g0
    assert creds.verify("ace", "brand-new-pw")


def test_apply_web_password_save_failure_leaves_generation_unchanged(isolated, monkeypatch):
    creds = web_auth.WebCredentials("admin", "old-password")
    g0 = creds.generation

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(web_auth, "_write_record", boom)
    with pytest.raises(OSError):
        web_auth.apply_web_password(creds, "new-password", "ace")
    assert creds.generation == g0            # no revocation for a change that did not commit
    assert creds.verify("admin", "old-password")


def test_clear_and_rotate_removes_file_and_rotates(isolated):
    web_auth.save_web_password("ace", "hunter2pw")
    creds, _ = web_auth.resolve_web_credentials(logging.getLogger("t"))
    g0 = creds.generation
    removed, g1 = web_auth.clear_and_rotate(creds)
    assert removed is True
    assert not web_auth.has_stored_password()
    assert g1 == creds.generation and g1 != g0
    assert creds.verify("ace", "hunter2pw")   # running password preserved until restart


def test_clear_and_rotate_idempotent_no_file_still_rotates(isolated):
    creds = web_auth.WebCredentials("admin", "env-like-pw")
    g0 = creds.generation
    removed, g1 = web_auth.clear_and_rotate(creds)
    assert removed is False                   # nothing on disk to remove
    assert g1 != g0 and creds.generation == g1  # explicit clear still revokes other sessions


def test_clear_and_rotate_delete_failure_leaves_file_and_generation(isolated, monkeypatch):
    """Publish the new generation only after the saved file is gone. A failed clear must leave
    sessions intact."""
    web_auth.save_web_password("ace", "keepme-123")
    creds, _ = web_auth.resolve_web_credentials(logging.getLogger("t"))
    g0 = creds.generation

    def boom() -> bool:
        raise PermissionError("file is locked")

    monkeypatch.setattr(web_auth, "_unlink_web_auth_file", boom)
    with pytest.raises(OSError):
        web_auth.clear_and_rotate(creds)
    assert creds.generation == g0
    assert web_auth.has_stored_password()
    assert creds.verify("ace", "keepme-123")


def test_clear_and_rotate_entropy_failure_before_unlink_deletes_nothing(isolated, monkeypatch):
    """Mint the generation before unlinking so a failure leaves the saved credential and live
    sessions intact."""
    web_auth.save_web_password("ace", "hunter2pw")
    creds, _ = web_auth.resolve_web_credentials(logging.getLogger("t"))
    g0 = creds.generation

    def no_entropy() -> str:
        raise OSError("no entropy available")

    monkeypatch.setattr(web_auth, "_new_generation", no_entropy)
    with pytest.raises(OSError):
        web_auth.clear_and_rotate(creds)
    assert web_auth.has_stored_password()
    assert creds.generation == g0
    assert creds.verify("ace", "hunter2pw")


def test_apply_web_password_generation_mint_failure_leaves_everything_unchanged(isolated, monkeypatch):
    """A new generation must be available before either the file or the live credential
    changes."""
    web_auth.save_web_password("admin", "old-password")
    creds, _ = web_auth.resolve_web_credentials(logging.getLogger("t"))
    g0 = creds.generation

    def no_entropy() -> str:
        raise OSError("no entropy available")

    monkeypatch.setattr(web_auth, "_new_generation", no_entropy)
    with pytest.raises(OSError):
        web_auth.apply_web_password(creds, "brand-new-pw", "ace")
    assert creds.generation == g0
    assert creds.verify("admin", "old-password")
    stored = web_auth.load_stored_credentials()
    assert stored is not None and stored[0] == "admin"


def test_clear_stored_password_signature_unchanged(isolated):
    """The no-arg disk-only helper still returns a bool (kept for callers that only touch disk)."""
    web_auth.save_web_password("ace", "hunter2pw")
    assert web_auth.clear_stored_password() is True
    assert web_auth.clear_stored_password() is False


def test_concurrent_changes_serialize_without_torn_state(isolated):
    """Concurrent writers must publish the same salt and hash they saved. Only the last
    writer's password should verify."""
    creds = web_auth.WebCredentials("admin", "seed-password")
    candidates = [f"concurrent-pw-{i:03d}" for i in range(12)]
    barrier = threading.Barrier(len(candidates))

    def worker(pw: str) -> None:
        barrier.wait()
        web_auth.apply_web_password(creds, pw, "admin")

    threads = [threading.Thread(target=worker, args=(pw,)) for pw in candidates]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    stored = web_auth.load_stored_credentials()
    assert stored is not None
    _u, salt, hashed = stored
    assert creds._record[1] == salt and creds._record[2] == hashed
    winners = [pw for pw in candidates if creds.verify("admin", pw)]
    assert len(winners) == 1
    assert creds.generation


def test_a_reset_cannot_renew_a_session_reviewed_before_a_rename(isolated, monkeypatch):
    from flask import session

    from tests.test_web_password_asks_for_the_current_one import NEW, PASS, Rig

    monkeypatch.setenv("CC_GATE_CONFIG", str(isolated / "gate.json"))
    monkeypatch.setenv("CC_WEB_PASS", PASS)
    rig = Rig(isolated)
    original = rig.creds.generation
    assert rig.change(dict(username="other", current_password=PASS, new_password=NEW)).status_code == 200
    with rig.app.test_request_context("/", environ_base={"REMOTE_ADDR": "127.0.0.1"}):
        session.update(cred_gen=original, user="admin", csrf="second")
        assert rig.app.extensions["cc_web_login"].change(NEW, reset=True).state == "stale"
    assert rig.saved.exists() and rig.creds.verify("other", NEW)
