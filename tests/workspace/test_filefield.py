import json
import sys
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.parse import quote

import pytest

from src.security import win_acl
from src.ui.web.workspace.kit import staging
from tests.workspace.bench import Bench, signed_in, workspace_app
from tests.workspace.test_boardfiles import opened, read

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
    assert reply.cache_control.no_store
    assert bench.send("specimen.file", file=key).result == dict(name="sample.bin", size=len(DATA))
    assert bench.client.post(STAGE + "/clear", headers=headers(bench), json={"key": key}).status_code == 200
    missing = bench.send("specimen.file", file=key)
    assert missing.code == "missing" and missing.reason == "Choose the file again."
    assert bench.send("specimen.file", file="").reason == "Choose the file again."


def test_name_limit_counts_utf8_bytes(bench):
    prefix = "\u00e9" * 125
    assert upload(bench, name=prefix + "a.bin").status_code == 200
    reply = upload(bench, name=prefix + "ab.bin")
    assert reply.status_code == 400 and reply.json["error"] == "Choose one file with a simple name."


def test_expired_selection(bench):
    store = bench.client.application.extensions["cc_staged"]
    store.clock = lambda: 0
    key = upload(bench).json["key"]
    store.clock = lambda: 600
    reply = bench.send("specimen.file", file=key)
    assert reply.reason == "The selection expired after ten minutes. Choose the file again."
    assert not store.copies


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
        ({"Origin": "https://elsewhere.invalid"}, 403), ({"Sec-Fetch-Site": "cross-site"}, 403),
        ({"X-Forwarded-For": "localhost"}, 403), ({"Content-Encoding": "gzip"}, 415),
    ]:
        response = bench.client.post(STAGE, data=DATA, content_type="application/octet-stream",
                                     headers=headers(bench) | changes)
        assert response.status_code == status
    with patch.object(field, "behind_proxy", True):
        reply = upload(bench)
        assert reply.status_code == 403 and "remote access off" in reply.json["error"]
    with patch.object(field, "local_only", False):
        assert upload(bench).status_code == 403
    with patch("src.ui.web.gate_api.state", return_value={"locked": True}):
        assert upload(bench).status_code == 403
    with patch.object(field, "limited", return_value=True):
        assert upload(bench).status_code == 429
    assert upload(bench, b"").status_code in (400, 411)
    assert upload(bench, bytes(1048577)).status_code == 413
    assert not bench.client.application.extensions["cc_staged"].copies


def test_sign_in_ends(bench):
    key = upload(bench).json["key"]
    store = bench.client.application.extensions["cc_staged"]
    handle = store.copies[key].handle
    with patch("src.ui.web.app.csrf_valid", return_value=False):
        assert upload(bench).status_code == 401
    assert store.timer is None and handle.closed


def test_abort_or_storage_failure(bench):
    store = bench.client.application.extensions["cc_staged"]
    with patch.object(staging, "_temporary", side_effect=PermissionError):
        assert upload(bench).status_code == 503
    assert not store.copies and not store.timer
    with patch.object(staging, "SESSION_BYTES", 1):
        reply = upload(bench)
        assert reply.status_code == 409 and "Clear another" in reply.json["error"]
    assert not store.copies and not store.timer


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


def test_list_retains_each_upload_until_replaced(store):
    first = receive(store)
    key = first.ref.key

    def more(owner=OWNER, read=None):
        return store.receive(owner, "another", len(DATA), read or BytesIO(DATA).read, lambda: None, first=key)

    with pytest.raises(staging.Refused):
        more(replace(OWNER, document="other"))
    with pytest.raises(staging.Refused):
        more(read=BytesIO().read)
    others = [more() for _ in range(99)]
    assert len(store.copies) == 100
    with pytest.raises(staging.Refused):
        more()
    new = receive(store)
    assert set(store.copies) == {new.ref.key}
    assert all(item.handle.closed for item in [first, *others])
    with pytest.raises(staging.Refused):
        more()


def test_selection_quota_before_read(store):
    key = receive(store).ref.key
    with pytest.raises(staging.Refused):
        store.receive(OWNER, "extra", 1, Mock(side_effect=AssertionError), lambda: None,
                      first=key, total=len(DATA))
    assert list(store.copies) == [key]
    store.receive(OWNER, "extra", 1, BytesIO(b"x").read, lambda: None, first=key, total=len(DATA) + 1)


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
        receive(store, read=Mock(side_effect=[b"", AssertionError("read past end")]))
    with pytest.raises(TimeoutError):
        receive(store, read=Mock(side_effect=TimeoutError))
    assert not store.copies and not store.timer


CHOOSE = "firmware-files.choose"
KEEP = "firmware-files.keep"


@pytest.fixture
def firmware(tmp_path):
    with opened(tmp_path) as desk, patch.object(win_acl, "secure_dir", return_value=win_acl.Protection("", True, False)):
        yield desk


def test_review_then_save(firmware):
    page = firmware.bench
    body = b"PK\x03\x04" + bytes(300000)
    reply = upload(page, body, command=CHOOSE, name="display.bin")
    assert reply.status_code == 200
    key = reply.json["key"]
    assert page.send(KEEP, ref=key).code == "missing"
    preview = read(page, CHOOSE, file=key)
    assert preview["sha256"] == sha256(body).hexdigest()
    assert [preview[field] for field in ("chip", "project", "version")] == ["not stated"] * 3
    assert "zip" in preview["found"] and "authenticity" in preview["found"]
    offer = preview["keep"]
    cancelled = page.send(offer, confirm=False)
    assert preview["sha256"] in cancelled.review and "display.bin" in cancelled.review
    saved = read(page, offer)
    assert saved["name"] != "display.bin" and saved["size"] == len(body)
    assert (firmware.own.parent / saved["name"]).read_bytes() == body
    assert page.send(offer).code == "missing"
    for record in (firmware.field.audit.call_args_list, page.unseen()):
        for value in (key, preview["sha256"], "display.bin"):
            assert value not in str(record)


def test_changed_during_save(firmware):
    page = firmware.bench
    key = upload(page, command=CHOOSE).json["key"]
    offer = read(page, CHOOSE, file=key)["keep"]
    item = page.client.application.extensions["cc_staged"].copies[key]
    item.handle.seek(0)
    item.handle.write(b"x")
    assert page.send(offer).state == "refused"
    assert item.handle.closed and list(firmware.own.parent.iterdir()) == [firmware.own]


if __name__ == "__main__":
    with TemporaryDirectory() as folder, opened(Path(folder)) as state, patch.object(
        win_acl, "secure_dir", return_value=win_acl.Protection("", True, False)
    ):
        for line in sys.stdin:
            message = json.loads(line)
            message["data"] = message.pop("body")
            # The browser fixture and Flask client have different loopback host names.
            if message["headers"].get("origin") == "https://workspace.invalid":
                message["headers"]["origin"] = "http://localhost"
            response = state.client.open(**message)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)
