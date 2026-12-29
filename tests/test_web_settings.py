"""The page shares the desktop settings store. Report only whether the WiGLE token is set, and
keep it when a save sends the placeholder back."""
from __future__ import annotations

import json

import pytest

pytest.importorskip("flask")

from src.config import settings as app_settings
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.uploads import keys as upload_keys
from src.ui.web.app import create_app


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, data_root, tmp_path):
    data_root.mkdir()
    # Never touch the real machine's gate or settings file.
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    settings_file = data_root / "settings.json"
    return settings_file


def _client(authed=True):
    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                           host_shell_loopback=True)
    c = app.test_client()
    if authed:
        with c.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = c.application.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"
    return c


def test_settings_get_requires_auth():
    assert _client(authed=False).get("/api/settings").status_code == 401


def test_settings_post_requires_auth():
    assert _client(authed=False).post("/api/settings").status_code == 401


def test_settings_post_requires_csrf():
    r = _client().post("/api/settings", json={"serial": {"default_baud": 9600}})
    assert r.status_code == 403


def test_settings_get_is_secret_free_and_shaped():
    r = _client().get("/api/settings")
    assert r.status_code == 200
    body = r.get_json()
    assert body["ok"] is True
    s = body["settings"]
    assert s["serial"]["default_baud"] == 115200
    assert set(s["flash"]) == {"flash_baud"}
    assert s["uploads"] == {"wigle_token_set": False}
    assert "wigle_token" not in s["uploads"]


def test_settings_reports_encryption_while_an_earlier_choice_is_unknown(_isolate):
    _isolate.with_name("settings.unreadable-old.json").touch()
    assert _client().get("/api/settings").get_json()["settings"]["security"]["secure_container"]


def test_flash_baud_auto_persists_as_none(_isolate):
    # Store Auto as None so the firmware profile can choose its own baud rate.
    c = _client()
    assert c.post("/api/settings", json={"flash": {"flash_baud": None}},
                  headers={"X-CSRF-Token": "tok"}).status_code == 200
    assert c.get("/api/settings").get_json()["settings"]["flash"]["flash_baud"] is None
    on_disk = json.loads(_isolate.read_text(encoding="utf-8"))
    assert on_disk["flash"]["flash_baud"] is None
    assert c.post("/api/settings", json={"flash": {"flash_baud": "auto"}},
                  headers={"X-CSRF-Token": "tok"}).status_code == 200
    assert c.get("/api/settings").get_json()["settings"]["flash"]["flash_baud"] is None


def test_flash_baud_default_is_auto_none(_isolate):
    assert _client().get("/api/settings").get_json()["settings"]["flash"]["flash_baud"] is None


def test_settings_post_persists(_isolate):
    c = _client()
    r = c.post("/api/settings", json={
        "serial": {"default_baud": 921600},
        "flash": {"flash_baud": 460800},
        "safety": {"confirm_dangerous": True, "suppress_all_warnings": True},
    }, headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 200
    s = r.get_json()["settings"]
    assert s["serial"]["default_baud"] == 921600
    assert s["flash"]["flash_baud"] == 460800
    on_disk = json.loads(_isolate.read_text(encoding="utf-8"))
    assert on_disk["serial"]["default_baud"] == 921600
    assert on_disk["safety"]["suppress_all_warnings"] is True
    assert c.get("/api/settings").get_json()["settings"]["flash"]["flash_baud"] == 460800


def test_settings_post_rejects_bad_value_and_saves_nothing(_isolate):
    c = _client()
    r = c.post("/api/settings", json={"serial": {"default_baud": 12345}},
               headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 400
    assert "serial.default_baud" in r.get_json()["errors"]
    assert not _isolate.exists() or \
        json.loads(_isolate.read_text())["serial"]["default_baud"] == 115200


def test_settings_page_offers_no_control_the_workspace_ignores():
    s = _client().get("/api/settings").get_json()["settings"]
    assert set(s["flash"]) == {"flash_baud"}
    assert "touch_mode" not in s.get("interface", {})


def test_settings_post_leaves_the_removed_controls_stored_values_alone(_isolate):
    app_settings.save_settings({"flash": {"verify": False, "auto_backup": False, "mode": "qio"},
                                "interface": {"touch_mode": "on"}})
    r = _client().post("/api/settings", json={
        "serial": {"default_baud": 9600},
        "flash": {"verify": True, "auto_backup": True, "mode": "dout"},
        "interface": {"touch_mode": "off"},
    }, headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 200
    on_disk = json.loads(_isolate.read_text(encoding="utf-8"))
    assert on_disk["serial"]["default_baud"] == 9600
    assert on_disk["flash"]["verify"] is False and on_disk["flash"]["auto_backup"] is False
    assert on_disk["flash"]["mode"] == "qio"
    assert on_disk["interface"]["touch_mode"] == "on"


def test_reform_settings_view_renders_no_removed_control():
    body = _client().get("/reform").get_data(as_text=True)
    for gone in ("set-touch-mode", "Touch mode", "set-flash-verify", "set-flash-backup",
                 "set-flash-mode"):
        assert gone not in body


def test_settings_reset_restores_defaults(_isolate):
    c = _client()
    c.post("/api/settings", json={"serial": {"default_baud": 921600}},
           headers={"X-CSRF-Token": "tok"})
    r = c.post("/api/settings", json={"reset": True}, headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 200
    assert r.get_json()["reset"] is True
    assert r.get_json()["settings"]["serial"]["default_baud"] == 115200


def test_settings_reset_reports_changed_names_without_saved_values(_isolate):
    saved_values = ["serial.timeout", "synthetic-wars-secret", "https://fixture.invalid",
                    "synthetic-ruview-secret", "C:/fixture/nmap.exe", "synthetic-future-secret",
                    "synthetic-extra-value"]
    app_settings.save_settings({
        "uploads": {"wigle_token": saved_values[0], "wdgwars_token": saved_values[1]},
        "ruview": {"url": saved_values[2], "token": saved_values[3]},
        "recon": {"nmap_path": saved_values[4]},
        "future": {"token": saved_values[5], "also_key": saved_values[6]},
        "serial": {"default_baud": 9600},
    })
    response = _client().post("/api/settings", json={"reset": True},
                              headers={"X-CSRF-Token": "tok"})
    assert response.status_code == 200
    body = response.get_json()
    assert body["removed"] == ["serial.default_baud"]
    assert body["removed_more"] == 0
    for value in saved_values:
        assert value not in response.get_data(as_text=True)
    assert app_settings.load_settings()["future"] == {
        "token": saved_values[5], "also_key": saved_values[6]}


def test_settings_reset_from_defaults_reports_no_removed_fields(_isolate):
    response = _client().post("/api/settings", json={"reset": True},
                              headers={"X-CSRF-Token": "tok"})
    assert response.status_code == 200
    assert response.get_json()["removed"] == []
    assert response.get_json()["removed_more"] == 0


def test_settings_reset_keeps_extra_names_private(_isolate):
    extra = {f"field_{i:03d}_" + "x" * 90: i for i in range(70)}
    app_settings.save_settings({"future": extra})
    response = _client().post("/api/settings", json={"reset": True},
                              headers={"X-CSRF-Token": "tok"})
    assert response.status_code == 200
    assert response.get_json()["removed"] == []
    assert response.get_json()["removed_more"] == 0
    assert "field_" not in response.get_data(as_text=True)
    assert app_settings.load_settings()["future"] == extra


def test_depth_defaults_to_pro_and_is_saved_through_settings(_isolate):
    c = _client()
    assert c.get("/api/settings").get_json()["settings"]["interface"] == {
        "mode": "pro", "theme": "dark"}
    r = c.post("/api/settings", json={"interface": {"mode": "simple"}},
               headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 200
    assert r.get_json()["settings"]["interface"] == {"mode": "simple", "theme": "dark"}
    assert json.loads(_isolate.read_text(encoding="utf-8"))["interface"]["mode"] == "simple"
    assert _client().get("/api/settings").get_json()["settings"]["interface"]["mode"] == "simple"


def test_depth_rejects_an_unknown_mode(_isolate):
    r = _client().post("/api/settings", json={"interface": {"mode": "expert"}},
                       headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 400 and "interface.mode" in r.get_json()["errors"]
    assert not _isolate.exists()


def test_dark_theme_is_saved_and_returned_by_a_fresh_app(_isolate):
    c = _client()
    assert c.get("/api/settings").get_json()["settings"]["interface"]["theme"] == "dark"
    assert not _isolate.exists()

    saved = c.post("/api/settings", json={"interface": {"theme": "dark"}},
                   headers={"X-CSRF-Token": "tok"})

    assert saved.status_code == 200
    assert saved.get_json()["settings"]["interface"]["theme"] == "dark"
    assert json.loads(_isolate.read_text(encoding="utf-8"))["interface"]["theme"] == "dark"
    assert _client().get("/api/settings").get_json()["settings"]["interface"]["theme"] == "dark"


@pytest.mark.parametrize("theme", ["light", "Dark", "", None, 1, True, [], {}])
def test_theme_rejects_every_other_value_without_saving(_isolate, theme):
    app_settings.save_settings({"interface": {"mode": "simple"},
                                "serial": {"default_baud": 9600}})
    before = _isolate.read_bytes()
    response = _client().post("/api/settings", json={
        "interface": {"mode": "pro", "theme": theme},
        "serial": {"default_baud": 230400},
    }, headers={"X-CSRF-Token": "tok"})

    assert response.status_code == 400
    assert response.get_json()["errors"] == ["interface.theme"]
    assert response.get_json()["error"] == "Only Dark is available as a theme."
    assert _isolate.read_bytes() == before
    assert _client().get("/api/settings").get_json()["settings"]["interface"] == {
        "mode": "simple", "theme": "dark"}


def test_older_settings_file_reads_dark_without_rewriting(_isolate):
    old = b'{"interface":{"mode":"simple"},"serial":{"default_baud":9600}}'
    _isolate.write_bytes(old)

    assert _client().get("/api/settings").get_json()["settings"]["interface"] == {
        "mode": "simple", "theme": "dark"}
    assert _isolate.read_bytes() == old


def test_workspace_opens_in_the_stored_depth():
    def depth_markup():
        body = _client().get("/reform").get_data(as_text=True)
        app_classes = body.split('id="app"')[0].rsplit('class="', 1)[1].split('"')[0].split()
        pro_on = '<button class="on" data-depth="pro">' in body
        simple_on = '<button class="on" data-depth="simple">' in body
        return "pro-hidden" in app_classes, pro_on, simple_on

    assert depth_markup() == (False, True, False)
    app_settings.save_settings({"interface": {"mode": "simple"}})
    assert depth_markup() == (True, False, True)
    app_settings.save_settings({"interface": {"mode": "not a mode"}})
    assert depth_markup() == (False, True, False)


def test_a_stored_baud_outside_the_page_list_is_served_and_can_be_saved_back(_isolate):
    app_settings.save_settings({"serial": {"default_baud": 250000}, "flash": {"flash_baud": 74880}})
    c = _client()
    body = c.get("/api/settings").get_json()
    assert body["ok"] is True
    assert body["settings"]["serial"]["default_baud"] == 250000
    assert body["settings"]["flash"]["flash_baud"] == 74880
    # The page posts the whole form, so saving another field sends the custom values back unchanged.
    r = c.post("/api/settings", json={
        "serial": {"default_baud": 250000}, "flash": {"flash_baud": 74880},
        "security": {"secure_container": True},
    }, headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 200
    on_disk = json.loads(_isolate.read_text(encoding="utf-8"))
    assert on_disk["serial"]["default_baud"] == 250000
    assert on_disk["flash"]["flash_baud"] == 74880
    assert on_disk["security"]["secure_container"] is True


def test_a_custom_baud_can_be_replaced_but_not_introduced(_isolate):
    app_settings.save_settings({"serial": {"default_baud": 250000}})
    c = _client()
    assert c.post("/api/settings", json={"serial": {"default_baud": 115200}},
                  headers={"X-CSRF-Token": "tok"}).status_code == 200
    r = c.post("/api/settings", json={"serial": {"default_baud": 250000}},
               headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 400 and "serial.default_baud" in r.get_json()["errors"]
    r = c.post("/api/settings", json={"flash": {"flash_baud": 74880}},
               headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 400 and "flash.flash_baud" in r.get_json()["errors"]


def test_an_unusable_vault_dir_is_rejected_with_a_message_and_nothing_is_stored(_isolate, tmp_path):
    blocker = tmp_path / "notes.txt"
    blocker.write_text("not a folder", encoding="utf-8")
    for bad in (str(blocker / "vault"), "relative/vault", "   "):
        r = _client().post("/api/settings", json={
            "serial": {"default_baud": 9600}, "vault": {"dir": bad},
        }, headers={"X-CSRF-Token": "tok"})
        assert r.status_code == 400, bad
        body = r.get_json()
        assert body["ok"] is False and "vault.dir" in body["errors"]
        assert "vault" in body["error"].lower()
        assert not _isolate.exists(), "a rejected save must store nothing"


def test_a_vault_dir_that_can_be_created_is_stored(_isolate, tmp_path):
    target = tmp_path / "fw" / "vault"
    r = _client().post("/api/settings", json={"vault": {"dir": f"  {target}  "}},
                       headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 200
    assert r.get_json()["settings"]["vault"]["dir"] == str(target)
    assert json.loads(_isolate.read_text(encoding="utf-8"))["vault"]["dir"] == str(target)
    assert target.is_dir()


def test_an_unchanged_vault_dir_never_blocks_other_settings(_isolate, tmp_path):
    blocker = tmp_path / "notes.txt"
    blocker.write_text("not a folder", encoding="utf-8")
    stored = str(blocker / "vault")
    app_settings.save_settings({"vault": {"dir": stored}})
    r = _client().post("/api/settings", json={
        "serial": {"default_baud": 9600}, "vault": {"dir": stored},
    }, headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 200
    assert json.loads(_isolate.read_text(encoding="utf-8"))["serial"]["default_baud"] == 9600


def test_wigle_token_sets_flag_but_value_never_returned(_isolate):
    c = _client()
    secret = "ZmFrZS10b2tlbi1kby1ub3Qtc2hhcmU="
    r = c.post("/api/settings", json={"uploads": {"wigle_token": secret}},
               headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 200
    assert r.get_json()["settings"]["uploads"] == {"wigle_token_set": True}
    assert json.loads(_isolate.read_text())["uploads"]["wigle_token"] == secret
    assert secret not in c.get("/api/settings").get_data(as_text=True)


def test_wigle_masked_placeholder_leaves_token_unchanged(_isolate):
    c = _client()
    secret = "real-token-value"
    c.post("/api/settings", json={"uploads": {"wigle_token": secret}},
           headers={"X-CSRF-Token": "tok"})
    c.post("/api/settings", json={"uploads": {"wigle_token": "••••••••"}},
           headers={"X-CSRF-Token": "tok"})
    assert json.loads(_isolate.read_text())["uploads"]["wigle_token"] == secret


def test_wigle_blank_string_clears_token(_isolate):
    c = _client()
    c.post("/api/settings", json={"uploads": {"wigle_token": "something"}},
           headers={"X-CSRF-Token": "tok"})
    c.post("/api/settings", json={"uploads": {"wigle_token": ""}},
           headers={"X-CSRF-Token": "tok"})
    assert json.loads(_isolate.read_text())["uploads"]["wigle_token"] == ""


@pytest.mark.parametrize("value", ["two words", "abc", "x" * 201])
def test_a_malformed_wigle_token_is_refused_and_nothing_is_saved(_isolate, value):
    c = _client()
    c.post("/api/settings", json={"uploads": {"wigle_token": "earlier"}},
           headers={"X-CSRF-Token": "tok"})
    before = _isolate.read_bytes()
    r = c.post("/api/settings", json={"uploads": {"wigle_token": value},
                                      "serial": {"default_baud": 9600}},
               headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 400 and r.get_json()["errors"] == ["uploads.wigle_token"]
    assert "4 to 200 characters" in r.get_json()["error"]
    assert _isolate.read_bytes() == before


def test_a_token_the_vault_refuses_keeps_every_other_choice_too(_isolate, monkeypatch):
    c = _client()

    def busy(*args):
        raise upload_keys.KeysBusy("The app's storage is in use. Nothing was changed. Try again.")

    monkeypatch.setattr(upload_keys, "save", busy)
    monkeypatch.setattr(upload_keys, "forget", busy)
    before = _isolate.read_bytes() if _isolate.exists() else b""
    for value in ("something", ""):
        r = c.post("/api/settings", json={"uploads": {"wigle_token": value},
                                          "serial": {"default_baud": 9600}},
                   headers={"X-CSRF-Token": "tok"})
        assert r.status_code == 409 and "in use" in r.get_json()["error"]
        assert (_isolate.read_bytes() if _isolate.exists() else b"") == before


def test_version_endpoint_reports_running_build():
    from src.version import __version__
    r = _client().get("/api/version")
    assert r.status_code == 200
    assert r.get_json()["version"] == __version__


def test_version_endpoint_reports_downgrade_only_to_signed_in_reader(monkeypatch):
    from src.core import install
    from src.version import __version__

    monkeypatch.setattr(install, "_last_reconciliation",
                        install.VersionState(__version__, "2.1.0-beta.2", "downgrade"))
    assert _client(authed=False).get("/api/version").status_code == 401
    response = _client().get("/api/version")
    assert response.status_code == 200
    assert "installation" in response.get_json()
    state = response.get_json()["installation"]
    assert state["current"] == __version__
    assert state["recorded"] == "2.1.0-beta.2"
    assert state["outcome"] == "downgrade"
    assert "newer record was kept" in state["warning"]


def test_updates_check_requires_csrf():
    assert _client().post("/api/updates/check").status_code == 403


def test_identify_on_connect_is_off_until_a_person_turns_it_on(_isolate):
    c = _client()
    assert c.get("/api/settings").get_json()["settings"]["safety"]["identify_on_connect"] is False

    r = c.post("/api/settings", json={"safety": {"identify_on_connect": True}},
               headers={"X-CSRF-Token": "tok"})
    assert r.status_code == 200
    assert r.get_json()["settings"]["safety"]["identify_on_connect"] is True
    assert json.loads(_isolate.read_text(encoding="utf-8"))["safety"]["identify_on_connect"] is True

    r = c.post("/api/settings", json={"reset": True}, headers={"X-CSRF-Token": "tok"})
    assert r.get_json()["settings"]["safety"]["identify_on_connect"] is False


def test_identify_on_connect_takes_only_a_boolean(_isolate):
    c = _client()
    for junk in ("true", 1, "on"):
        r = c.post("/api/settings", json={"safety": {"identify_on_connect": junk}},
                   headers={"X-CSRF-Token": "tok"})
        assert r.status_code == 400 and "safety.identify_on_connect" in r.get_json()["errors"]
    assert c.get("/api/settings").get_json()["settings"]["safety"]["identify_on_connect"] is False


def test_a_stored_identify_value_that_is_not_true_reads_as_off(_isolate):
    _isolate.write_text(json.dumps({"safety": {"identify_on_connect": "yes"}}), encoding="utf-8")
    safety = _client().get("/api/settings").get_json()["settings"]["safety"]
    assert safety["identify_on_connect"] is False


def test_unusable_choices_name_only_known_fields(_isolate, caplog):
    marker = "never-show-this-wrong-value"
    _isolate.write_text(json.dumps({"serial": {"default_baud": marker},
                                    "security": {"secure_container": [marker]},
                                    "uploads": {"wigle_token": [marker]}, marker: None}))
    response = _client().get("/api/settings")
    assert marker not in response.get_data(as_text=True) + caplog.text
    body = response.get_json()
    assert body["settings"]["security"]["secure_container"] is True
    assert body["settings"]["uploads"]["wigle_token_set"] is False
    assert body["rejected"] == ["security.secure_container", "serial.default_baud"]
    assert body["invalid"] == (
        "Some saved settings could not be used, so the usual value applies: "
        "serial.default_baud, uploads.wigle_token. Encrypt saved macros could not be read. "
        "New macros need the access gate until you choose.")


def test_repair_empty_port_even_when_it_matches_the_fallback(_isolate):
    _isolate.write_text(json.dumps({"serial": {"default_port": 7}, "drive": {"ignore": 5}}))
    client = _client()
    assert client.get("/api/settings").json["rejected"] == ["serial.default_port"]
    reply = client.post("/api/settings", json={"serial": {"default_port": ""}},
                        headers={"X-CSRF-Token": "tok"})
    assert reply.status_code == 200
    assert not reply.json.get("rejected")
    assert "drive.ignore" in reply.json["invalid"] and "serial." not in reply.json["invalid"]
    assert json.loads(_isolate.read_text()) == {"serial": {"default_port": ""}, "drive": {"ignore": 5}}


def test_broken_sections_name_projected_rows_only(_isolate):
    _isolate.write_text(json.dumps({"serial": 5, "updates": None, "security": "broken"}))
    reply = _client().get("/api/settings").json
    assert reply["rejected"] == ["security.secure_container", "serial.default_baud",
                                 "serial.default_port", "updates.enabled"]
