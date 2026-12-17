"""Workspace storage changes use the same local BLE history policy."""

from unittest.mock import patch

from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in


def test_ble_choice_is_local_and_bound_to_the_mode_and_previous_choice():
    saved = {"ble_history": {"mode": "memory", "plaintext_ack": False}}
    with factory() as app, patch("src.config.settings.load_settings", return_value=saved), \
            patch("src.config.settings.patch_settings") as write, \
            patch("src.config.settings.last_change_written", return_value=True):
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        _, doc, _ = bootstrap(client, "/work/settings/preferences")
        event = dict(documentId=doc["documentId"], revision=doc["revision"],
                     registryRevision=client.get(COMMANDS).json["revision"])
        choice = dict(mode="persistent", plaintext_ack=True)

        def save(decision=None, data=choice, **extra):
            confirm = {"X-Workspace-Decision": decision, "X-Workspace-Confirm": "true"} if decision else {}
            return client.post(INVOKE, headers=headers | confirm | extra,
                               json=dict(event, id="preferences.bleSave", request=data))

        current = client.post(INVOKE, headers=headers,
                              json=dict(event, id="preferences.bleStorage", request={}))
        assert current.json["result"]["selected"] == "memory"
        assert save(data=dict(choice, plaintext_ack=False)).status_code == 409
        assert save(data=dict(choice, mode="other")).status_code == 400
        assert save(**{"X-Forwarded-For": "127.0.0.1"}).status_code in (403, 409)
        check = save()
        assert check.status_code == 428 and "plaintext" in check.json["consequences"]
        assert save(check.json["decision"], dict(mode="disabled", plaintext_ack=False)).status_code == 403
        check = save()
        saved["ble_history"]["mode"] = "disabled"
        assert save(check.json["decision"]).status_code == 403
        write.assert_not_called()
        answer = save(save().json["decision"])
        assert answer.json["result"] == dict(selected="persistent", takes_effect="restart", written=True)
        write.assert_called_once_with({"ble_history": choice})
