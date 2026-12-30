import pytest

from tests.test_web_ruview_api import rig as rig


@pytest.mark.parametrize("token", ["€uro-token", "caf\xe9", "a\x80b"])
def test_non_ascii_token_leaves_the_saved_server_and_token_alone(rig, token):
    saved = {"url": "http://127.0.0.1:8080", "token": "keep~"}
    assert rig.post("/api/ruview/config", saved).status_code == 200

    reply = rig.post("/api/ruview/config", {"url": "http://127.0.0.1:8081", "token": token})

    assert reply.status_code == 400
    assert reply.get_json() == {"error": "That does not look like a RuView token."}
    assert rig.saved["ruview"] == saved
