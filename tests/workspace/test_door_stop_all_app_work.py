"""The workspace's STOP ALL reaches the same stops of this app's own work as the button's route."""
from tests.test_stop_all_app_work import Running, settle
from tests.workspace.test_dispatch import COMMANDS, HOME, INVOKE, bootstrap, factory, sign_in


def test_the_workspace_stop_all_stops_the_field_work():
    with factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        boot = bootstrap(client, HOME)[1]
        ctx = app.extensions["cc_field"]
        survey_ = Running()
        ctx._services["survey_"] = survey_
        try:
            reply = client.post(INVOKE, headers=headers, json={
                "id": "stop-all", "request": {}, "revision": boot["revision"],
                "documentId": boot["documentId"],
                "registryRevision": client.get(COMMANDS).json["revision"]})

            # This window has no device layer: no board is reached, and the work stops all the same.
            assert reply.status_code == 503, reply.json
            assert reply.json["field_stopped"] == ["survey_"]
            assert survey_.stopped.wait(5) and survey_.told == 1
            settle(ctx)
        finally:
            ctx._services.pop("survey_", None)
