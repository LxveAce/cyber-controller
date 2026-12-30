import pytest

from src.security import web_lockout
from tests.workspace.bench import Bench, signed_in, workspace_app

PASSWORD = " initial-test-word "
NEW = " next-test-word "
FIELDS = dict(current=PASSWORD, username="second", new=NEW, again=NEW)


@pytest.fixture
def desk(data_root, tmp_path, monkeypatch):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_PASS", PASSWORD)
    monkeypatch.setenv("CC_WEB_USER", "first")
    with workspace_app(specimen=False) as app:
        yield app, signed_in(app, "access")


def test_web_login_opens_and_reviews_without_checking(desk):
    app, page = desk
    reply = page.send("access.webStatus")
    assert reply.state == "done", reply
    assert reply.result["username"] == "first"
    cancelled = page.send(reply.result["login"], confirm=False, **FIELDS)
    assert "staged files" in cancelled.review
    assert web_lockout.status("127.0.0.1")["failed_attempts"] == 0


@pytest.mark.parametrize("diff,field,count", [
    ({"current": ""}, "current", 0),
    ({"new": "short", "again": "short"}, "new", 0),
    ({"again": "different"}, "again", 0),
    ({"current": "wrong proof"}, "current", 1),
])
def test_bad_input(desk, diff, field, count):
    app, page = desk
    reply = page.send("access.login", **(FIELDS | diff))
    assert (reply.state, reply.field) == ("refused", field), reply
    assert web_lockout.status("127.0.0.1")["failed_attempts"] == count


def test_locked_and_proxy(desk, monkeypatch):
    app, page = desk
    with monkeypatch.context() as changes:
        changes.setattr(app.extensions["cc_field"], "behind_proxy", True)
        reply = page.send("access.reset", current=PASSWORD)
        assert reply.state == "refused" and not reply.review
    assert web_lockout.status("127.0.0.1")["failed_attempts"] == 0
    for _ in range(5):
        web_lockout.take_attempt("127.0.0.1")
    reply = page.send("access.reset", current=PASSWORD)
    assert reply.state == "refused" and "locked" in reply.reason


def test_stale_review_when_saved_record_changes(desk, monkeypatch):
    from src.security import web_auth

    app, page = desk
    post = page.client.post

    def after_read(*args, **kwargs):
        response = post(*args, **kwargs)
        if response.status_code == 428:
            web_auth.save_web_password("first", PASSWORD)
        return response

    monkeypatch.setattr(page.client, "post", after_read)
    reply = page.send("access.reset", current=PASSWORD)
    assert reply.state == "refused" and "changed" in reply.reason
    assert web_auth.has_stored_password()


def test_rename_and_reset_keep_document_and_retire_files(desk, monkeypatch, caplog):
    from io import BytesIO

    from src.ui.web.workspace.kit import staging

    app, page = desk
    other = app.test_client()
    credentials = app.extensions["cc_web_credentials"]
    with other.session_transaction() as cookie:
        cookie.update(user="first", csrf="other", authenticated=True, cred_gen=credentials.generation)
    assert other.get("/api/version").status_code == 200
    wire = []
    original = page.client.open

    def capture(*args, **kwargs):
        answer = original(*args, **kwargs)
        wire.append((answer.get_data(as_text=True), str(answer.headers)))
        return answer

    monkeypatch.setattr(page.client, "open", capture)
    monkeypatch.setattr(app.extensions["cc_field"], "audit",
                        lambda *args, **kwargs: wire.append((args, kwargs)))
    store = app.extensions["cc_staged"]
    monkeypatch.setattr(staging, "_temporary", BytesIO)

    def stage(who):
        owner = staging.Owner(who, "first", page.document, "example", "input", 1)
        return store.receive(owner, "sample.txt", 1, BytesIO(b"x").read, lambda: None)

    idle, busy = stage(b"first"), stage(b"other")
    with pytest.raises(staging.Refused, match="Choose the file again"):
        with store.borrow(busy.owner, busy.ref.key):
            result = page.send("access.login", **FIELDS)
            assert result.state == "done", result
            assert idle.handle.closed and busy.revoked and not busy.handle.closed
    assert busy.handle.closed
    assert other.get("/api/version").status_code == 401
    with page.client.session_transaction() as cookie:
        assert cookie["user"] == "cc-desktop" and cookie["cred_gen"] == credentials.generation
    assert credentials.verify("second", NEW)
    status = page.send("access.webStatus").result
    assert status["username"] == "second" and status["saved"]
    for message in ("removed", "no saved password"):
        reply = page.send(status["reset"], current=NEW)
        assert reply.state == "done" and message in reply.result["words"], reply
        assert not page.send("access.webStatus").result["saved"]
    for password in (PASSWORD, NEW):
        assert password.strip() not in repr((wire, page.unseen(), caplog.text))


def test_network_server_only_offers_viewer_access(desk, monkeypatch):
    app, page = desk
    monkeypatch.setattr(app.extensions["cc_field"], "local_only", False)
    assert page.send("access.webStatus").state == "refused"
    assert page.send("access.login", **FIELDS).state == "refused"
    assert web_lockout.status("127.0.0.1")["failed_attempts"] == 0


def test_server_port_is_independent_of_host_and_blank_keeps_name(desk, monkeypatch):
    app, page = desk
    original = page.client.open

    def local(*args, **kwargs):
        kwargs["environ_overrides"] = {"SERVER_PORT": "9001", "HTTP_HOST": "localhost:3210"}
        return original(*args, **kwargs)

    monkeypatch.setattr(page.client, "open", local)
    status = page.send("access.webStatus").result
    assert status["server"] == "This computer only" and status["port"] == "9001"
    assert not status["proxy"] and not status["tls"]
    assert page.send(status["login"], **(FIELDS | {"username": None})).state == "done"
    assert page.send("access.webStatus").result["username"] == "first"


def test_short_current_and_failed_save_use_fixed_words(desk, monkeypatch, caplog):
    from src.security import web_auth

    app, page = desk
    credentials = app.extensions["cc_web_credentials"]
    credentials.set_password(" x ")
    with page.client.session_transaction() as cookie:
        cookie["cred_gen"] = credentials.generation

    def broken(*args):
        raise OSError(NEW)

    with monkeypatch.context() as changes:
        changes.setattr(web_auth, "apply_web_password", broken)
        refused = page.send("access.login", **(FIELDS | {"current": " x "}))
        assert refused.state == "refused" and "Could not update" in refused.reason
        assert NEW not in refused.reason + caplog.text
    assert page.send("access.login", **(FIELDS | {"current": " x "})).state == "done"


def test_browser_rename_retains_the_open_document_owner(desk):
    app, desktop = desk
    browser = app.test_client()
    with browser.session_transaction() as cookie:
        cookie.update(authenticated=True, user="first", csrf="browser",
                      cred_gen=app.extensions["cc_web_credentials"].generation)
    page = Bench(browser, "access")
    assert page.send("access.login", **FIELDS).state == "done"
    assert page.send("access.webStatus").result["username"] == "second"
    with browser.session_transaction() as cookie:
        assert cookie["user"] == "first"
    assert desktop.client.get("/api/version").status_code == 401


def test_an_attempt_that_cannot_be_counted_stops_before_proof(desk, monkeypatch, tmp_path):
    from src.security.file_lock import NotRead

    app, page = desk

    def held(ip):
        raise NotRead(tmp_path / "busy", OSError(PASSWORD))

    monkeypatch.setattr(web_lockout, "take_attempt", held)
    monkeypatch.setattr(app.extensions["cc_web_credentials"], "verify",
                        lambda *_: pytest.fail("a password was checked"))
    answer = page.send("access.reset", current=PASSWORD)
    assert answer.reason == web_lockout.NOT_COUNTED + " Nothing was changed."


def test_generated_password_is_explained_without_revealing_it(desk):
    app, page = desk
    credentials = app.extensions["cc_web_credentials"]
    credentials.source = "generated"
    credentials.generated_password = PASSWORD
    status = page.send("access.webStatus").result
    assert "Remote Access" in status["notes"][0] and not status["saved"]
    assert PASSWORD.strip() not in repr(status)
