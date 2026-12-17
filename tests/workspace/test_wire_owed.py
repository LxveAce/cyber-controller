"""The decision belongs to one waiting stop on one board."""

from tests.workspace.document_server import held_board
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in


def test_withdrawal_requires_a_current_waiting_stop_and_matching_decision():
    with factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        manager = app.extensions["cc_field"].device_manager
        client, headers = sign_in(app)
        with held_board(app):
            _, boot, _ = bootstrap(client)
            view = {"X-Workspace-Document": boot["documentId"], "X-Workspace-Owed": "1"}
            assert client.get(COMMANDS, headers=view).status_code == 409
            stop = client.post("/api/broadcast/intent", headers=headers, json={"verb": "stop_all"})
            assert stop.status_code == 200
            waiting = manager.owed_stops()[0]
            target = dict(port="COM7", owed_id=waiting["owed_id"])
            registry = client.get(COMMANDS, headers=view).json
            event = dict(id="withdraw", request=target, registryRevision=registry["revision"],
                         documentId=boot["documentId"], revision=boot["revision"])
            assert client.post(INVOKE, json=event).status_code == 403
            for change in (dict(port="USB-A"), dict(owed_id=target["owed_id"] + 1)):
                other = dict(event, request=target | change)
                assert client.post(INVOKE, headers=headers, json=other).status_code == 409
            answer = client.post(INVOKE, headers=headers, json=event)
            assert answer.status_code == 428
            decision = {"X-Workspace-Decision": answer.json["decision"], "X-Workspace-Confirm": "true"}
            assert manager.owed_stops()[0]["state"] == "owed"
        assert manager.owed_stops()[0]["state"] == "sent"
        assert client.post(INVOKE, headers=headers | decision, json=event).status_code == 409
        assert manager.owed_stops()[0]["state"] == "sent"
