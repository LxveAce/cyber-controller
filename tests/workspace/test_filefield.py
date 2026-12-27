from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from unittest.mock import Mock, patch
from urllib.parse import quote

import pytest

from src.security import win_acl
from src.ui.web.workspace.kit import staging
from tests.workspace.bench import Bench, signed_in, workspace_app

STAGE = "/api/work/stage"
DATA = b"test image"


@pytest.fixture
def bench():
    with workspace_app() as app, patch.object(win_acl, "secure_dir", return_value=win_acl.Protection("", True, False)):
        yield signed_in(app, "broadcast")


def headers(bench, command="specimen.file", name="sample.bin"):
    return {"X-Workspace-Document": bench.document, "X-Workspace-Revision": str(bench.boot["revision"]),
            "X-CSRF-Token": bench.csrf, "X-Stage-Command": command, "X-Stage-Field": "file",
            "X-Filename": quote(name, safe="")}


def upload(bench, data=DATA, **options):
    return bench.client.post(STAGE, headers=headers(bench, **options), data=data,
                             content_type="application/octet-stream")


def test_round_trip(bench):
    reply = upload(bench)
    assert reply.status_code == 200, reply.data[:200]
    key = reply.json["key"]
    assert reply.json == dict(key=key, name="sample.bin", size=len(DATA), sha256=sha256(DATA).hexdigest())
    assert bench.send("specimen.file", file=key).result == dict(name="sample.bin", size=len(DATA))
    assert bench.client.post(STAGE + "/clear", headers=headers(bench), json={"key": key}).status_code == 200
    assert bench.send("specimen.file", file=key).code == "missing"


def test_replace_isolate_evict(bench):
    first = upload(bench).json["key"]
    second = upload(bench, b"different").json["key"]
    assert bench.send("specimen.file", file=first).code == "missing"
    other = Bench(bench.client, "broadcast")
    assert other.send("specimen.file", file=second).code == "missing"
    other.client.post(STAGE + "/clear", headers=headers(other), json={"key": second})
    assert bench.send("specimen.file", file=second).state == "done"
    for _ in range(3):
        Bench(bench.client, "broadcast")
    assert not bench.client.application.extensions["cc_staged"].copies


def test_checks_before_bytes(bench):
    field = bench.client.application.extensions["cc_field"]
    for changes, status in [
        ({"X-CSRF-Token": ""}, 403), ({"X-Workspace-Document": "other"}, 409),
        ({"X-Workspace-Revision": "old"}, 409), ({"X-Stage-Command": "specimen.echo"}, 400),
        ({"X-Stage-Field": "other"}, 400), ({"X-Filename": "x%2Fy"}, 400),
        ({"X-Filename": "%ff"}, 400), ({"X-Filename": "CON.bin"}, 400),
        ({"X-Forwarded-For": "localhost"}, 403), ({"Content-Encoding": "gzip"}, 415),
    ]:
        response = bench.client.post(STAGE, data=DATA, content_type="application/octet-stream",
                                     headers=headers(bench) | changes)
        assert response.status_code == status
    with patch.object(field, "behind_proxy", True):
        assert upload(bench).status_code == 403
    with patch.object(field, "local_only", False):
        assert upload(bench).status_code == 403
    with patch.object(field, "limited", return_value=True):
        assert upload(bench).status_code == 429
    assert upload(bench, b"").status_code in (400, 411)
    assert upload(bench, bytes(1048577)).status_code == 413
    assert not bench.client.application.extensions["cc_staged"].copies


@pytest.fixture
def store():
    with patch.object(staging, "_temporary", BytesIO):
        held = staging.Store(clock=lambda: 0)
        try:
            yield held
        finally:
            held.revoke(stop=True)


OWNER = staging.Owner(b"session", "user", "doc", "cmd", "file", 1)


def receive(store, owner=OWNER, data=DATA, read=None):
    return store.receive(owner, "file", len(data), read or BytesIO(data).read, lambda: None)


def test_expiry_claim_and_scope(store):
    item = receive(store)
    key = item.ref.key
    assert store.timer.daemon
    with store.borrow(OWNER, key) as preview:
        assert preview.handle.read() == DATA
    for field in ("login", "user", "document", "command", "field", "revision"):
        with pytest.raises(staging.Refused):
            store.reviewed(replace(OWNER, **{field: "another"}), key)
    store.clock = lambda: 600
    with pytest.raises(staging.Refused):
        store.reviewed(OWNER, key)
    assert item.handle.closed and store.timer is None
    item = receive(store)
    key = item.ref.key
    with pytest.raises(staging.Refused):
        with store.borrow(OWNER, key, claim=True):
            pytest.fail("claimed without preview")
    with store.borrow(OWNER, key):
        pass
    with store.borrow(OWNER, key, claim=True):
        with pytest.raises(staging.Refused):
            with store.borrow(OWNER, key, claim=True):
                pytest.fail("claimed twice")
    assert item.handle.closed and not store.copies


def test_reserve_before_read(store):
    second = replace(OWNER, document="second")
    third = replace(second, login=b"other")
    with patch.object(staging, "SESSION_BYTES", len(DATA)), patch.object(staging, "APP_BYTES", len(DATA) * 2):
        def read(n):
            with pytest.raises(staging.Refused, match="Clear another"):
                receive(store, second)
            receive(store, third)
            with pytest.raises(staging.Refused, match="Clear another"):
                receive(store, replace(third, login=b"third"))
            return DATA

        receive(store, read=read)
        store.revoke(OWNER.login)
        assert len(store.copies) == 1
        store.revoke(stop=True)
        assert not store.copies and not store.timer


def test_partial_superseded_and_interrupted(store):
    def supersede(n):
        receive(store, data=b"new")
        return DATA

    with pytest.raises(staging.Refused):
        receive(store, read=supersede)
    latest, = store.copies.values()
    assert latest.digest == sha256(b"new").hexdigest()
    with pytest.raises(staging.Refused):
        receive(store, read=lambda n: b"")
    with pytest.raises(TimeoutError):
        receive(store, read=Mock(side_effect=TimeoutError))
    assert not store.copies and not store.timer
