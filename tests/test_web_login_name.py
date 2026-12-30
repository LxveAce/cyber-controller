from unittest.mock import patch

import pytest

from src.security import web_auth, web_lockout
from tests.test_web_password_asks_for_the_current_one import NEW, PASS, Rig, failures
from tests.workspace.bench import signed_in, workspace_app

CHANGE = {"current_password": PASS, "new_password": NEW}


@pytest.mark.parametrize("name", ["lab:ace", "lab\nace"])
def test_five_bad_names_leave_the_login_and_attempts_alone(data_root, name):
    web_auth.save_web_password("admin", PASS)
    rig = Rig(data_root)
    saved = web_auth.load_stored_credentials()
    with patch.object(web_lockout, "take_attempt", wraps=web_lockout.take_attempt) as attempts:
        for _ in range(5):
            reply = rig.change({**CHANGE, "username": name})
            assert reply.status_code == 400
            assert reply.get_json() == {
                "error": "Use a printable login name without a colon. Nothing was changed."
            }
        attempts.assert_not_called()
    assert web_auth.load_stored_credentials() == saved
    assert rig.creds.verify("admin", PASS) and failures() == 0
    assert rig.change(CHANGE).status_code == 200


def test_blank_name_cannot_keep_a_saved_colon_but_reset_still_works(data_root):
    web_auth.save_web_password("lab:ace", PASS)
    rig = Rig(data_root)
    reply = rig.change({**CHANGE, "username": "   "})
    assert reply.status_code == 400
    assert reply.get_json() == {
        "error": "The saved login name has a colon and cannot sign in. "
                 "Type a new login name. Nothing was changed."
    }
    assert failures() == 0
    reset = rig.change({"current_password": PASS, "reset": True})
    assert reset.status_code == 200 and reset.get_json()["removed"]
    assert not web_auth.has_stored_password()


def test_workspace_refuses_the_saved_colon_before_review_and_allows_a_rename(data_root):
    web_auth.save_web_password("lab:ace", PASS)
    with workspace_app(specimen=False) as app:
        page = signed_in(app, "access")
        fields = dict(current=PASS, new=NEW, again=NEW)
        reply = page.send("access.login", username=None, **fields)
        assert (reply.state, reply.field, reply.review) == ("refused", "username", "")
        assert reply.reason == "Use a printable login name without a colon."
        assert page.send("access.login", username=" André ", **fields).state == "done"
        assert app.extensions["cc_web_credentials"].verify("André", NEW)
