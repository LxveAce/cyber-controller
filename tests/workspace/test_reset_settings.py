"""An ordinary reset must never replace credentials, board setup or future settings."""

import json
import logging
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import pytest

from src.config import settings
from src.core import diagnostics, redaction
from src.core.qmnode.registry import NodeRegistry
from src.core.storage import paths
from src.security import secure_store
from src.security.audit_trail import AuditTrail
from src.ui.web import gate_api
from tests.workspace.bench import INVOKE, Bench
from tests.workspace.test_wire_appearance import workspace

RESET = "preferences.reset"
BOARD = "001122334455"
KEPT = {
    "_disclaimer_ack": True,
    "scanners": {"nodes": [{"id": BOARD, "name": "one", "ble": False}]},
    "uploads": {"wigle_token": "keep-marker", "wdgwars_token": ["rejected-marker"],
                "wardrift_key": "key-marker", "wardrift_reporter": "reporter",
                "wardrift_sequence": 123},
    "lora": {"alias_mt": "red", "alias_mc": "blue", "mt_node_id": 12},
    "ruview": {"url": "https://example.invalid", "token": "address-marker"},
    "sdr": {"receivers": {"first": {"ppm_applied": 4}}},
    "vault": {"dir": "somewhere"},
    "future-marker": {"nested": ["unrecognised"]},
    "serial": {"unknown-marker": 5},
}


@pytest.fixture
def store(data_root):
    data_root.mkdir()
    return paths.file("settings")


def test_reset_is_sparse_and_repeatable_after_restart(store):
    raw = settings._deep_merge(KEPT, {
        "_interface_mode_ack": True,
        "uploads": {"auto_upload": True},
        "lora": {"country": "FR", "networks": [], "sending": True},
        "serial": {"default_baud": 115200},
        "sdr": {"program_paths": {"driver": "path"}},
        "updates": {"enabled": False},
    })
    store.write_text(json.dumps(raw))
    with patch.object(settings, "_read_saved", wraps=settings._read_saved) as read:
        view, removed, more = settings.reset_settings()
        read.assert_called_once_with(store)
    assert removed == ["_interface_mode_ack", "lora.country", "lora.networks", "lora.sending",
                       "sdr.program_paths", "serial.default_baud", "updates.enabled",
                       "uploads.auto_upload"]
    assert more == 0 and view["uploads"]["wdgwars_token"] == ""
    assert json.loads(store.read_bytes()) == KEPT
    with patch.object(settings, "_save_settings_unlocked") as save:
        assert settings.reset_settings() == (view, [], 0)
        save.assert_not_called()
    fresh = subprocess.check_output([
        sys.executable, "-c",
        "import json; from src.config.settings import reset_settings; "
        "print(json.dumps(reset_settings()))",
    ])
    assert json.loads(fresh) == [view, [], 0]
    assert json.loads(store.read_bytes()) == KEPT


def test_old_file_migrates_and_keeps_unknown_neighbours(store):
    raw = settings._deep_merge(KEPT, {"serial": {"timeout": 5, "default_baud": 9600},
                                      "flash": {"flash_baud": 921600, "verify": True}})
    store.write_text(json.dumps(raw))
    assert settings.reset_settings()[1:] == (["serial.default_baud"], 0)
    assert json.loads(store.read_bytes()) == {**KEPT, "flash": {"verify": True}}


@pytest.mark.parametrize("cached", [True, False])
def test_held_reset_never_reaches_a_recovered_file(store, cached):
    raw = settings._deep_merge(KEPT, {"serial": {"default_baud": 9600}})
    store.write_text(json.dumps(raw))
    if cached:
        settings.load_settings()
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        settings.patch_settings({"serial": {"default_baud": 230400},
                                 "uploads": {"wigle_token": "pending"}})
        settings.patch_map_entry("sdr", "receivers", "second", {"ppm_applied": -2})
        view, removed, more = settings.reset_settings()
        assert view["serial"]["default_baud"] == 115200
        assert view["uploads"]["wigle_token"] == "pending"
        assert isinstance(view, settings.UnconfirmedSettings) is not cached
        assert (removed, more) == (["serial.default_baud"], 0)
        assert not settings.last_change_written()
        settings.patch_settings({"interface": {"theme": "light"}})
        assert settings.load_settings()["interface"]["theme"] == "light"
        assert json.loads(store.read_bytes()) == raw
    assert settings.load_settings()["serial"]["default_baud"] == 9600
    settings.patch_settings({"updates": {"enabled": False}})
    raw["uploads"]["wigle_token"] = "pending"
    raw["sdr"]["receivers"]["second"] = {"ppm_applied": -2}
    assert json.loads(store.read_bytes()) == {
        **raw, "interface": {"theme": "light"}, "updates": {"enabled": False}}


def test_held_replacement_cannot_reveal_cached_ordinary_choices(store):
    store.write_text(json.dumps({"serial": {"default_baud": 9600}, "other": 4}))
    settings.load_settings()
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        settings.save_settings({"uploads": {"wigle_token": "pending"}})
        assert settings.reset_settings()[0]["serial"]["default_baud"] == 115200
    settings.patch_settings({"interface": {"theme": "light"}})
    assert json.loads(store.read_bytes()) == {
        "serial": {"default_baud": 9600}, "other": 4,
        "uploads": {"wigle_token": "pending"}, "interface": {"theme": "light"}}


def test_pending_only_reset_needs_no_replacement(store):
    store.write_text(json.dumps(KEPT))
    settings.load_settings()
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        settings.patch_settings({"updates": {"enabled": False}})
    with patch.object(settings, "_save_settings_unlocked") as save:
        view, removed, _ = settings.reset_settings()
        save.assert_not_called()
    assert view["updates"]["enabled"] and removed == ["updates.enabled"]
    assert settings.last_change_written()
    settings.patch_settings({"serial": {"default_baud": 9600}})
    assert "updates" not in json.loads(store.read_bytes())


def test_reset_after_a_held_replacement_preserves_saved_identity(store):
    store.write_text(json.dumps(KEPT | {"updates": {"enabled": False}}))
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        settings.save_settings({"uploads": {"wigle_token": "pending"}})
    assert settings.reset_settings()[1] == ["updates.enabled"]
    assert json.loads(store.read_bytes()) == settings._deep_merge(
        KEPT, {"uploads": {"wigle_token": "pending"}})


@pytest.mark.parametrize("replaced", [True, False])
def test_uncertain_reset_reconciles_pending_edits_when_reads_resume(store, replaced):
    settings.patch_settings(KEPT | {"updates": {"enabled": False}})
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        settings.patch_settings({"serial": {"default_baud": 9600},
                                 "uploads": {"wigle_token": "new"}})
    replace = settings.os.replace
    read = settings._read_saved
    blocked = False

    def fail(*args):
        nonlocal blocked
        if replaced:
            replace(*args)
        blocked = True
        raise OSError("error-marker")

    def sometimes(path, **kwargs):
        if blocked:
            return settings._REFUSED
        return read(path, **kwargs)

    with (patch.object(settings.os, "replace", fail),
          patch.object(settings, "_read_saved", sometimes),
          pytest.raises(OSError)):
        settings.reset_settings()
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        settings.patch_settings({"interface": {"theme": "light"}})
    assert settings.load_settings()["serial"]["default_baud"] == (115200 if replaced else 9600)
    settings.patch_settings({"gps": {"source": "auto"}})
    saved = json.loads(store.read_bytes())
    assert ("updates" not in saved) is replaced
    assert ("default_baud" not in saved["serial"]) is replaced
    assert saved["uploads"]["wigle_token"] == "new"
    assert saved["interface"]["theme"] == "light"


def test_pending_edit_cannot_cover_a_broken_section(store):
    store.write_text(json.dumps(KEPT | {"gps": None}))
    settings.load_settings()
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        settings.patch_settings({"gps": {"source": "auto"}})
    before = store.read_bytes()
    with pytest.raises(settings.SettingsHeld):
        settings.reset_settings()
    assert store.read_bytes() == before and not settings.last_change_written()


def test_held_damaged_file_reports_the_sharing_reason_without_the_path(store, caplog):
    store.write_bytes(b"{")
    reason = "Another program is using this file"
    refused = PermissionError(13, reason, "private-path-marker")
    with patch.object(settings.os, "rename", side_effect=refused):
        settings.read_settings()
    assert reason in settings.problem()
    assert reason in caplog.text
    assert "private-path-marker" not in settings.problem() + caplog.text
    assert store.read_bytes() == b"{"


def test_every_explicit_default_is_accounted_for(store):
    saved = settings._defaults_copy()
    store.write_text(json.dumps(saved))
    keep = {"_disclaimer_ack", "scanners.nodes", "sdr.receivers", "lora.alias_mt",
            "lora.alias_mc", "lora.mt_node_id", "uploads.wigle_token", "uploads.wdgwars_token",
            "uploads.wardrift_key", "uploads.wardrift_reporter", "uploads.wardrift_sequence",
            "ruview.url", "ruview.token"}
    assert {row.name for row in settings.SETTINGS if row.keep_on_reset} == keep
    names = sorted(set(settings.BY_NAME) - keep)
    assert settings.reset_settings() == (saved, names[:64], max(0, len(names) - 64))
    assert settings.read_settings().saved == keep


@pytest.fixture
def desktop(data_root):
    data_root.mkdir()
    with workspace(data_root) as (app, client, headers):
        yield Bench(client, "preferences"), app.extensions["cc_machine"], headers


def legacy(bench, headers):
    return bench.client.post("/api/settings", headers=headers, json={"reset": True})


def test_reset_review_precedes_any_change(desktop):
    bench, _, _ = desktop
    path = paths.file("settings")
    kept = KEPT | {"ble_history": {"mode": "persistent", "plaintext_ack": True}}
    settings.patch_settings(settings._deep_merge(kept, {
        "alerts": {"watch": ["watch-marker"], "skip": ["skip-marker"], "mute": ["mute-marker"]},
        "drive": {"ignore": ["ignore-marker"]},
        "lora": {"country": "FR", "networks": ["net-marker"], "sending": True, "tx_dbm": 12},
        "hostradio": {"wifi": False, "ble": True},
        "aircraft": {"source": "json", "max_range_km": 200},
        "safety": {"confirm_dangerous": False, "suppress_all_warnings": True,
                   "identify_on_connect": True, "connect_on_arrival": True},
        "updates": {"enabled": False},
    }))
    before = path.read_bytes()
    review = bench.send(RESET, confirm=False)
    assert review.status == 428 and "Keep the WiGLE token" in review.review
    assert "Reset turns off encryption for new macros." in review.review
    keep, reset = review.review.split("Reset the GPS service address")
    assert "Bluetooth history storage choice" in keep
    for label in ("My alerts", "Silenced", "muted categories", "drive ignore list",
                  "LoRa country, networks and sending", "LoRa transmit power",
                  "this computer's Wi-Fi and Bluetooth scan switches", "aircraft source and range"):
        assert label in reset
    assert "-marker" not in review.review
    assert path.read_bytes() == before
    assert bench.send(RESET).result == "Settings reset."
    assert json.loads(path.read_bytes()) == kept


def test_ambiguous_section_refuses_both_doors(desktop):
    bench, _, headers = desktop
    path = paths.file("settings")
    path.write_text(json.dumps(KEPT | {"gps": 5}))
    before = path.read_bytes()
    assert legacy(bench, headers).status_code == 409
    assert bench.send(RESET).code == "unavailable"
    assert path.read_bytes() == before


@pytest.mark.parametrize("failed", [False, True])
def test_board_save_after_reset(desktop, failed):
    bench, _, headers = desktop
    settings.patch_settings(KEPT | {"updates": {"enabled": False}})
    registry = NodeRegistry(settings.load_settings, settings.patch_settings)
    if failed:
        with patch.object(settings.os, "replace", side_effect=OSError("busy")):
            assert legacy(bench, headers).status_code == 500
    else:
        assert legacy(bench, headers).status_code == 200
    assert [node.id for node in registry.saved()] == [BOARD]
    registry.save("112233445566", name="two", ble=False, led=None)
    assert [row["name"] for row in settings.load_settings()["scanners"]["nodes"]] == ["one", "two"]
    assert settings.load_settings()["updates"]["enabled"] is not failed


@pytest.mark.parametrize("cached", [True, False])
def test_only_the_older_route_can_reset_a_refused_view(desktop, cached, caplog):
    bench, _, headers = desktop
    path = paths.file("settings")
    raw = settings._deep_merge(KEPT, {"serial": {"default_baud": 9600}})
    path.write_text(json.dumps(raw))
    if cached:
        settings.load_settings()
    else:
        settings._LAST_SETTINGS.pop(path, None)
    with patch.object(settings, "open", create=True, side_effect=PermissionError("error-marker")):
        settings.patch_settings({"serial": {"default_baud": 230400}})
        refused = bench.send(RESET)
        assert refused.code == "unavailable"
        assert refused.reason == "Cannot read the settings safely. Nothing was reset."
        assert settings.load_settings()["serial"]["default_baud"] == 230400
        answer = legacy(bench, headers)
        assert answer.status_code == 200 and answer.json["run_only"]
        assert answer.json["message"] == "Reset for this run only. Saved settings could not be read."
        assert answer.json["settings"]["serial"]["default_baud"] == 115200
        assert "error-marker" not in caplog.text + str(answer.json)
    settings.patch_settings({"updates": {"enabled": False}})
    assert json.loads(path.read_bytes()) == raw | {"updates": {"enabled": False}}


def test_workspace_refuses_a_file_held_after_confirmation(desktop, monkeypatch):
    bench, _, _ = desktop
    field = bench.client.application.extensions["cc_field"]
    settings.patch_settings(KEPT | {"updates": {"enabled": False}})
    path = paths.file("settings")
    before = path.read_bytes()

    def hold_at_start(action, **details):
        if action == "workspace_started":
            monkeypatch.setattr(settings, "open", Mock(side_effect=PermissionError("busy")),
                                raising=False)

    monkeypatch.setattr(field, "audit", hold_at_start)
    reply = bench.send(RESET)
    assert reply.code == "unavailable"
    assert reply.reason == "Cannot read the settings safely. Nothing was reset."
    assert settings.load_settings()["updates"]["enabled"] is False
    assert path.read_bytes() == before


@pytest.mark.parametrize("door", ["older", "workspace"])
@pytest.mark.parametrize("stage", ["write", "flush", "replace", "after", "success"])
def test_reset_commit_and_checker(desktop, monkeypatch, door, stage, caplog):
    bench, machine, headers = desktop
    path = paths.file("settings")
    settings.patch_settings(KEPT | {"updates": {"enabled": False}})
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        settings.patch_settings({"uploads": {"wigle_token": "pending"},
                                 "interface": {"theme": "light"}})
    before = path.read_bytes()
    availability = Mock()
    monkeypatch.setattr(machine, "availability", availability)
    replace = settings.os.replace
    error = PermissionError if stage == "replace" else OSError

    def fail(*args, **kwargs):
        if stage == "after":
            replace(*args, **kwargs)
        raise error("error-marker")

    with monkeypatch.context() as fault:
        if stage == "write":
            fault.setattr(settings.json, "dump", fail)
        elif stage == "flush":
            fault.setattr(settings.os, "fsync", fail)
        elif stage != "success":
            fault.setattr(settings.os, "replace", fail)
        committed = stage in ("after", "success")
        if door == "older":
            reply = legacy(bench, headers)
            assert reply.status_code == (200 if stage == "success" else 500)
            if stage == "after":
                assert reply.json["error"] == "Reset could not be confirmed. Reload settings to check."
            elif not committed:
                assert reply.json == {"ok": False, "errors": ["write_failed"]}
        else:
            result = bench.send(RESET)
            if not committed:
                assert result.code == "unavailable"
                assert result.reason == "Could not save the reset. The previous settings still apply."
            else:
                assert result.state == ("done" if stage == "success" else "unknown")
    failures = [record for record in caplog.records if record.name == settings.log.name
                and "reset" in record.getMessage().lower()]
    assert [record.getMessage() for record in failures] == (
        [] if stage == "success" else [f"Settings reset write raised {error.__name__}"])
    assert all(record.exc_info is None for record in failures)
    assert "error-marker" not in caplog.text
    if committed:
        availability.checker.set_enabled.assert_called_once_with(True)
        assert settings.last_change_written()
        assert json.loads(path.read_bytes()) == settings._deep_merge(
            KEPT, {"uploads": {"wigle_token": "pending"}})
    else:
        availability.checker.set_enabled.assert_not_called()
        assert path.read_bytes() == before and not settings.last_change_written()
    assert not path.with_suffix(".json.tmp").exists()
    settings.patch_settings({"serial": {"default_baud": 9600}})
    saved = json.loads(path.read_bytes())
    assert saved["uploads"]["wigle_token"] == "pending"
    assert ("updates" not in saved) is committed
    assert ("interface" not in saved) is committed


@pytest.mark.parametrize("change", ["key", "default", "role", "start", "rejected", "future",
                                    "masked", "other tab"])
def test_review_binds_settings_and_access(desktop, monkeypatch, change):
    bench, _, headers = desktop
    field = bench.client.application.extensions["cc_field"]
    settings.patch_settings(KEPT | {"updates": {"enabled": False}})
    if change == "masked":
        with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
            settings.patch_settings({"uploads": {"wigle_token": "pending"}})
    event = dict(id=RESET, request={}, documentId=bench.document, revision=bench.boot["revision"],
                 registryRevision=bench.snapshot()["revision"])
    review = bench.client.post(INVOKE, json=event, headers=headers)
    assert review.status_code == 428
    changed = {"uploads": {"wigle_token": "later"}}
    if change == "role":
        monkeypatch.setattr(gate_api, "state", lambda: {"locked": True})
    elif change == "masked":
        path = paths.file("settings")
        path.write_text(json.dumps(settings._deep_merge(json.loads(path.read_bytes()), changed)))
    elif change == "other tab":
        settings.patch_settings(changed)
        other = Bench(bench.client, "preferences")
        assert other.send(RESET, confirm=False).status == 428
    elif change == "start":
        def at_start(action, **details):
            if action == "workspace_started":
                settings.patch_settings(changed)
        monkeypatch.setattr(field, "audit", at_start)
    else:
        settings.patch_settings({"default": {"serial": {"default_baud": 115200}},
                                 "rejected": {"uploads": {"wdgwars_token": [0]}},
                                 "future": {"future-marker": {"new": 5}}}.get(change, changed))
    confirm = headers | {"X-Workspace-Decision": review.json["decision"],
                         "X-Workspace-Confirm": "true"}
    reply = bench.client.post(INVOKE, json=event, headers=confirm)
    assert reply.json["refused"]
    if change != "role":
        assert reply.json["error"] == "Settings changed. Review the reset again."
    assert settings.load_settings()["updates"]["enabled"] is False
    if change in ("start", "key"):
        assert settings.load_settings()["uploads"]["wigle_token"] == "later"
    if change == "masked":
        assert json.loads(path.read_bytes())["uploads"]["wigle_token"] == "later"


@pytest.mark.parametrize("before", [True, False])
def test_reset_uses_the_default_when_no_encrypted_macros_exist(desktop, before):
    bench, _, _ = desktop
    settings.patch_settings({"security": {"secure_container": before}})
    assert secure_store.enabled() is before
    assert bench.send(RESET).result == "Settings reset."
    assert not secure_store.enabled()
    assert "security" not in json.loads(paths.file("settings").read_bytes())


@pytest.mark.parametrize("count", [1, None, pytest.param(0, id="kept-unreadable-settings")])
def test_reset_warns_when_new_macros_still_need_encryption(desktop, monkeypatch, count):
    bench, _, _ = desktop
    if count == 0:
        path = paths.file("settings")
        path.write_bytes(b"{broken")
        settings.load_settings()
        kept, = path.parent.glob("settings.unreadable-*.json")
        assert kept.read_bytes() == b"{broken"
    settings.patch_settings({"security": {"secure_container": False}})
    monkeypatch.setattr(secure_store, "macro_files", lambda: count)
    assert not secure_store.enabled()
    answer = bench.send(RESET)
    assert answer.result == "Settings reset."
    assert "Encrypt saved macros" in answer.review
    assert "encrypted macros" in answer.review
    assert secure_store.policy() == "unsure" and secure_store.enabled()
    assert "settings.unreadable-*.json" in answer.review


def test_reset_replies_and_activity_identify_only_the_revision(desktop, monkeypatch, caplog):
    bench, _, headers = desktop
    field = bench.client.application.extensions["cc_field"]
    settings.patch_settings(KEPT | {"updates": {"enabled": False}})
    trail = AuditTrail()
    monkeypatch.setattr(field, "audit", lambda action, **facts: trail.record(action, facts))
    ring = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", ring)
    log = logging.getLogger()
    log.addHandler(ring)
    try:
        log.warning("reset checkpoint")
        with patch.object(settings, "_save_settings_unlocked", side_effect=OSError("error-marker")):
            failed = bench.send(RESET)
            assert failed.code == "unavailable"
            assert legacy(bench, headers).status_code == 500
        done = bench.send(RESET)
        assert done.state == "done"
        older = legacy(bench, headers)
        assert older.status_code == 200
    finally:
        log.removeHandler(ring)
    report = diagnostics.build_report("", facts={}, logs="this_run", known=redaction.Known())
    for surface, control in [
        (str((failed, done)), "Settings reset."), (older.get_data(as_text=True), "removed"),
        (str(bench.unseen()), RESET), (str(trail.entries), "workspace_started"),
        (report.text, "reset checkpoint"), (caplog.text, "reset checkpoint"),
    ]:
        assert control in surface and "-marker" not in surface
    assert "settings:reset:" in str(trail.entries) and "revision" in str(trail.entries)


def test_reset_needs_the_local_operator_and_no_request_fields(desktop):
    bench, _, headers = desktop
    item, = [item for item in bench.snapshot()["commands"] if item["id"] == RESET]
    assert item["roles"] == ["operator"] and item["context"] == ["document"]
    assert item["dangerClass"] == ["ERASES", "ADMIN"] and item["confirmation"] == "required"
    assert item["requestSchema"] == {}
    assert item["menuPath"] == ["Tools", "Settings", "Reset settings · ERASES + ADMIN"]
    assert {rule["capability"] for rule in item["prerequisites"]} == {"madeHere", "localOnly"}
    before = settings.patch_settings(KEPT | {"updates": {"enabled": False}})
    event = dict(id=RESET, request={}, documentId=bench.document, revision=bench.boot["revision"],
                 registryRevision=bench.snapshot()["revision"])
    for denied in ({}, headers | {"X-Forwarded-For": "192.0.2.1"}):
        assert bench.client.post(INVOKE, json=event, headers=denied).status_code == 403
    assert bench.send(RESET, key="other").state == "refused"
    assert settings.load_settings() == before


if __name__ == "__main__":
    from tests.workspace.panel_shell import respond
    from tests.workspace.test_machine_settings import computer

    with TemporaryDirectory() as folder, computer(Path(folder)) as (client, _, scan):
        for line in sys.stdin:
            message = json.loads(line)
            if "tell" in message:
                settings.patch_settings(settings._deep_merge(KEPT, {
                    "serial": {"default_baud": 230400}, "security": {"secure_container": True}}))
                answer = scan.call_count
            else:
                answer = respond(client, message)
            print(json.dumps(answer), flush=True)
