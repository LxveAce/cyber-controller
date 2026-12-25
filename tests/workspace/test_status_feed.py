from unittest.mock import Mock

from tests.workspace.test_dispatch import factory, sign_in

PATH = "/api/work/status"


def test_status_uses_workspace_access_and_only_replies_to_the_requester():
    with factory() as app:
        client, headers = sign_in(app)
        socket = app.extensions["socketio"]
        auth = {"csrf": headers["X-CSRF-Token"]}
        peer = socket.test_client(app, flask_test_client=client, auth=auth)
        other = socket.test_client(app, flask_test_client=client, auth=auth)
        app.config["WORKSPACE_ENABLED"] = False
        assert client.get(PATH).status_code == 404
        peer.emit("watch_workspace_status")
        assert not peer.get_received()
        app.config["WORKSPACE_ENABLED"] = True
        assert app.test_client().get(PATH).status_code == 401
        response = client.get(PATH)
        assert response.status_code == 200 and response.cache_control.no_store
        assert "sure" in response.json["safety"]["value"]
        peer.emit("watch_workspace_status")
        event, = peer.get_received()
        assert event["name"] == "workspace_status"
        assert event["args"][0]["safety"] == response.json["safety"]
        assert not other.get_received()
        peer.disconnect()
        other.disconnect()


def test_revisions_change_for_new_evidence_and_renewal_only():
    from src.ui.web.workspace.kit.status import Sources, snapshot

    clock = Mock(return_value=100)
    read = Mock(return_value={"armed": False, "sure": True})
    sources = Sources(safety=read, clock=clock)
    first = snapshot(sources)
    clock.return_value += 1
    assert snapshot(sources).revision == first.revision
    read.side_effect = ValueError("private")
    failed = snapshot(sources)
    assert failed.revision > first.revision
    assert failed.safety.value is None and failed.safety.unknown_because
    assert failed.failures[0].name == "safety" and "private" not in str(failed)
    read.side_effect = None
    renewed = snapshot(sources)
    assert renewed.revision > failed.revision
    clock.return_value += 15
    assert snapshot(sources).safety.at > renewed.safety.at
