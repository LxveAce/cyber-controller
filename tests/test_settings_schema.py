"""Read real settings files, including the defaults written by earlier releases."""
from __future__ import annotations

import ast
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from src.config import settings as S

OLDER = json.loads((Path(__file__).parent / "rows/settings_older.json").read_text("utf-8"))
MARKER = "do-not-display-this-setting"


@pytest.fixture
def store(data_root):
    data_root.mkdir()
    return data_root / "settings.json"


def write(store, data):
    store.write_text(json.dumps(data, indent=2), encoding="utf-8")


def members(data):
    return {f"{section}.{key}" if isinstance(fields, dict) else section
            for section, fields in data.items()
            for key in (fields if isinstance(fields, dict) else [section])}


def check_unrelated_save(store):
    before = store.read_bytes()
    S.patch_settings({"unrelated": {"key": "new"}})
    after = store.read_bytes()
    assert after.startswith(before.rsplit(b"\n", 1)[0].rstrip(b"\r") + b",")
    assert json.loads(after)["unrelated"] == {"key": "new"}


@pytest.mark.parametrize("bad", [MARKER, None, True, [MARKER], float("nan"), 0, -1])
def test_invalid_speeds_use_their_defaults(store, bad, caplog):
    raw = {"serial": {"default_baud": bad}, "flash": {"flash_baud": bad}}
    write(store, raw)
    before = store.read_bytes()
    values = S.load_settings()
    assert values["serial"]["default_baud"] == 115200
    assert values["flash"]["flash_baud"] is None
    reading = S.read_settings()
    assert reading.saved == members(raw)
    assert reading.rejected == ({"serial.default_baud"} if bad is None else reading.saved)
    words = S.rejected_words()
    for name in reading.rejected:
        assert words.count(name) == 1
    assert MARKER not in words + caplog.text
    assert store.read_bytes() == before
    check_unrelated_save(store)


@pytest.mark.parametrize("valid", ["9600", 250000, 74880, 115200.5])
def test_custom_speeds_still_work(store, valid):
    write(store, {"serial": {"default_baud": valid}, "flash": {"flash_baud": valid}})
    values = S.load_settings()
    assert values["serial"]["default_baud"] == values["flash"]["flash_baud"] == int(valid)
    assert not S.read_settings().rejected
    assert S.rejected_words() is None


@pytest.mark.parametrize("bad", [MARKER, None, False, [MARKER], float("nan"), {}, 1.5])
def test_kind_checks_stop_at_the_member(store, bad):
    raw = {"gps": {"gpsd_port": bad}}
    if not isinstance(bad, str):
        raw["serial"] = {"default_port": bad}
    if not isinstance(bad, list):
        raw["drive"] = {"ignore": bad}
    if not isinstance(bad, dict):
        raw["sdr"] = {"receivers": bad}
    if bad != 1.5:
        raw["listen"] = {"volume": bad}
    write(store, raw)
    assert S.load_settings() == S.DEFAULTS
    reading = S.read_settings()
    assert reading.rejected == reading.saved == members(raw)
    words = S.rejected_words()
    assert MARKER not in words
    assert all(words.count(name) == 1 for name in reading.rejected)
    check_unrelated_save(store)


def test_only_booleans_choose_a_switch(store):
    raw = {}
    for section, fields in S.DEFAULTS.items():
        if isinstance(fields, bool):
            raw[section] = "false"
        else:
            for key, value in fields.items():
                if isinstance(value, bool):
                    raw.setdefault(section, {})[key] = "false"
    write(store, raw)
    expected = S._defaults_copy()
    expected["security"]["secure_container"] = True
    assert S.load_settings() == expected
    reading = S.read_settings()
    assert reading.rejected == reading.saved == members(raw)
    words = S.rejected_words()
    assert ("Encrypt saved macros could not be read. "
            "New macros need the access gate until you choose.") in words
    assert all(words.count(name) == 1 for name in reading.rejected - {"security.secure_container"})
    check_unrelated_save(store)


@pytest.mark.parametrize("bad", [None, 5])
def test_broken_sections_are_named_once(store, bad):
    write(store, {"serial": bad, "gps": bad, MARKER: bad})
    reading = S.read_settings()
    assert reading.rejected == reading.saved == {"serial", "gps"}
    assert not reading.older
    assert reading.values["serial"] == S.DEFAULTS["serial"]
    assert reading.values["gps"] == S.DEFAULTS["gps"]
    assert reading.values[MARKER] == bad
    assert S.rejected_words() == (
        "Some saved settings could not be used, so the usual value applies: gps, serial.")
    check_unrelated_save(store)


@pytest.mark.parametrize("version", OLDER)
def test_opening_an_old_file_follows_defaults_without_writing(store, version):
    raw = OLDER[version]
    write(store, raw)
    before = store.read_bytes()
    expected = S._deep_merge(S.DEFAULTS, raw)
    expected["flash"]["flash_baud"] = None
    expected["serial"].pop("timeout")
    assert S.load_settings() == expected
    reading = S.read_settings()
    assert reading.older and not reading.rejected
    assert "serial.default_baud" not in reading.saved
    assert "_disclaimer_ack" in reading.saved
    assert store.read_bytes() == before


def test_all_declared_values_and_past_defaults_are_accounted_for():
    from src.config.settings_schema import SETTINGS

    assert len(SETTINGS) == len(members(S.DEFAULTS)) == 72
    ignored = {"vault.dir", "serial.timeout", "flash.verify", "flash.auto_backup", "flash.mode",
               "cross_comm.auto_share", "cross_comm.dedup_by_mac", "quartermaster.folder", "sdr.gain"}
    assert members(S.DEFAULTS) == members(OLDER["f7e4e28f1"]) - ignored
    for row in SETTINGS:
        for old in OLDER.values():
            fields = old.get(row.section, {}) if row.section else old
            if row.key in fields:
                assert fields[row.key] in (row.default, *row.was), row


def test_every_row_round_trips_its_default_and_choices_of_its_kind(store):
    from src.config.settings_schema import SETTINGS

    speeds = [9600, 19200, 38400, 57600, 74880, 115200, 230400, 250000, 460800, 921600]
    examples = {
        "flag": [True, False],
        "whole": [-200, 0, 1, 17, 2947, 50000, 65535],
        "number": [0, 0.25, 0.75, 1],
        "text": ["", "simple", "dark", "full", "any value", "日本語"],
        "map": [{}, {"future": [False]}],
        "list": [[], [{"future": 1}]],
        "speed": speeds,
        "speed or auto": [None, *speeds],
    }
    for i in range(-1, max(map(len, examples.values()))):
        data = S._defaults_copy()
        for row in SETTINGS:
            values = examples[row.kind]
            if 0 <= i < len(values):
                target = data[row.section] if row.section else data
                target[row.key] = values[i]
        S.save_settings(data)
        assert json.loads(store.read_bytes()) == data
        assert S.read_settings() == S.Reading(data, frozenset(members(data)), frozenset(), False)


def test_one_path_per_load_even_on_retry(store):
    with patch.object(S.paths, "file", wraps=S.paths.file) as locate:
        S.load_settings()
        locate.assert_called_once_with("settings")
    with patch.object(S.paths, "file", wraps=S.paths.file) as locate, \
            patch.object(S, "open", create=True, side_effect=PermissionError("busy")):
        S.load_settings()
        locate.assert_called_once_with("settings")


OLD_SWITCHES_AND_EXTRAS = set("""
    flash.verify flash.auto_backup flash.mode cross_comm.auto_share cross_comm.dedup_by_mac
    vault.dir safety.confirm_dangerous safety.suppress_all_warnings security.secure_container
    updates.enabled updates.suppressed updates.offline_error_suppressed
    _interface_mode_ack _disclaimer_ack
""".split())
KEPT = {
    "v2.0.0": OLD_SWITCHES_AND_EXTRAS,
    "f7e4e28f1": OLD_SWITCHES_AND_EXTRAS | set("""
        safety.identify_on_connect safety.connect_on_arrival hostradio.wifi hostradio.ble
        hostradio.deep_scan scanners.ble sdr.gain lora.sending lora.lorawan alerts.enabled
        quartermaster.folder uploads.auto_upload
    """.split()),
}


@pytest.mark.parametrize("version", OLDER)
def test_first_save_keeps_switches_and_extras_only(store, version):
    raw = OLDER[version]
    write(store, raw)
    before = S.load_settings()
    committed = S.patch_settings({"future": {"extra": 4}})
    assert committed == S.load_settings() == {**before, "future": {"extra": 4}}
    assert not S.read_settings().older
    saved = json.loads(store.read_bytes())
    assert members(saved) == KEPT[version] | {"future.extra"}
    assert S.settled(saved) == saved
    S.patch_settings({"serial": {"default_baud": 115200}})
    S.patch_settings({})
    assert json.loads(store.read_bytes())["serial"]["default_baud"] == 115200


def test_settling_is_pure_and_keeps_wrong_types_equal_to_zero():
    raw = {"serial": {"timeout": None, "default_baud": 115200},
           "listen": {"freq_hz": False, "squelch": 0.0}, "future": {"key": 1}}
    before = json.dumps(raw)
    result = S.settled(raw)
    assert json.dumps(raw) == before
    assert members(result) == {"listen.freq_hz", "listen.squelch", "future.key"}
    assert S.settled(result) == result


def test_a_new_default_reaches_only_frozen_or_missing_choices(store, monkeypatch):
    monkeypatch.setitem(S.DEFAULTS["serial"], "default_baud", 57600)
    monkeypatch.setitem(S.DEFAULTS["updates"], "enabled", False)
    write(store, OLDER["v2.0.0"])
    reading = S.read_settings()
    assert reading.values["serial"]["default_baud"] == 57600
    assert reading.values["updates"]["enabled"] is True
    write(store, {"serial": {"timeout": 1, "default_baud": 74880}})
    assert S.load_settings()["serial"]["default_baud"] == 74880
    write(store, {"serial": 5, "flash": {"flash_baud": 921600}})
    assert S.load_settings()["flash"]["flash_baud"] == 921600


def test_explicit_default_and_follow(store, monkeypatch):
    S.patch_settings({"serial": {"default_port": "fixture"}})
    assert json.loads(store.read_bytes()) == {"serial": {"default_port": "fixture"}}
    S.patch_settings({"serial": {"default_baud": 115200}})
    monkeypatch.setitem(S.DEFAULTS["serial"], "default_baud", 57600)
    assert S.load_settings()["serial"]["default_baud"] == 115200
    view = S.patch_settings({}, follow=["serial.default_baud"])
    assert view["serial"]["default_baud"] == 57600
    assert json.loads(store.read_bytes()) == {"serial": {"default_port": "fixture"}}
    S.patch_settings({"_disclaimer_ack": True}, follow=["serial.default_port"])
    assert json.loads(store.read_bytes()) == {"_disclaimer_ack": True}
    S.patch_settings({}, follow=["_disclaimer_ack"])
    assert json.loads(store.read_bytes()) == {}


def test_invalid_follow_never_writes(store):
    write(store, {"serial": {"default_baud": 250000}})
    before = store.read_bytes()
    for name in ("serial.default_baud", "serial.timeout", "unknown"):
        with pytest.raises(ValueError):
            S.patch_settings({"serial": {"default_baud": 9600}}, follow=(name,))
        assert store.read_bytes() == before


def test_refused_follow_cannot_change_any_pending_edit(store):
    write(store, {"serial": {"timeout": 1, "default_baud": 250000}})
    S.load_settings()
    with patch.object(S, "open", create=True, side_effect=PermissionError("busy")):
        S.patch_settings({"flash": {"flash_baud": 921600}})
        with pytest.raises(S.SettingsHeld):
            S.patch_settings({"updates": {"enabled": False}}, follow=["serial.default_baud"])
        reading = S.read_settings()
        assert reading.saved == {"flash.flash_baud"}
        assert reading.values["serial"]["default_baud"] == 250000
        assert reading.values["updates"]["enabled"] is True
    write(store, {"serial": {"timeout": 1, "default_baud": 9600}})
    S.patch_settings({})
    assert json.loads(store.read_bytes()) == {
        "serial": {"default_baud": 9600}, "flash": {"flash_baud": 921600}}


def test_replacement_reset_and_repair(store):
    raw = {"serial": None, "gps": 5, "future": {"unknown": [1]}, "_disclaimer_ack": True}
    S.save_settings(raw)
    assert json.loads(store.read_bytes()) == raw
    S.patch_settings({"serial": {"default_baud": 9600}})
    assert json.loads(store.read_bytes()) == {**raw, "serial": {"default_baud": 9600}}
    before = store.read_bytes()
    with pytest.raises(S.SettingsHeld):
        S.reset_settings()
    assert store.read_bytes() == before
    S.patch_settings({"gps": {"source": "auto"}})
    S.reset_settings()
    assert json.loads(store.read_bytes()) == {"_disclaimer_ack": True, "future": raw["future"]}


def test_only_the_store_and_qt_can_replace_settings():
    root = Path(__file__).resolve().parents[1] / "src"
    for path in root.rglob("*.py"):
        if path == root / "config/settings.py" or path.is_relative_to(root / "ui/qt"):
            continue
        code = path.read_text("utf-8")
        if "save_settings" not in code:
            continue
        for node in ast.walk(ast.parse(code)):
            if isinstance(node, ast.ImportFrom):
                assert all(alias.name != "save_settings" for alias in node.names), path
            if isinstance(node, ast.Attribute):
                assert node.attr != "save_settings", path


def test_top_level_flag_can_replace_an_invalid_object(store):
    write(store, {"_disclaimer_ack": {"wrong": True}})
    assert S.read_settings().rejected == {"_disclaimer_ack"}
    assert S.patch_settings({"_disclaimer_ack": True})["_disclaimer_ack"] is True
    assert json.loads(store.read_bytes()) == {"_disclaimer_ack": True}


def test_explicit_speed_cannot_restore_the_old_marker(store):
    change = {"serial": {"default_baud": 115200, "timeout": 1}}
    S.patch_settings(change)
    assert json.loads(store.read_bytes()) == {"serial": {"default_baud": 115200}}
    assert S.read_settings().saved == {"serial.default_baud"}
    assert change["serial"]["timeout"] == 1


def test_patch_joins_the_file_it_read_even_if_the_file_changes(store, monkeypatch):
    write(store, {"serial": {"default_baud": 250000}})
    original = S.load_settings

    def interleaved():
        view = original()
        write(store, {"serial": {"default_baud": 74880}})
        return view

    monkeypatch.setattr(S, "load_settings", interleaved)
    with patch.object(S, "open", create=True, wraps=open) as opened:
        S.patch_settings({"updates": {"enabled": False}})
    assert [call.args[1] for call in opened.call_args_list] == ["r", "w"]
    assert json.loads(store.read_bytes()) == {
        "serial": {"default_baud": 250000}, "updates": {"enabled": False}}


def test_follow_failure_keeps_the_last_read_intact(store):
    write(store, {"serial": {"default_baud": 250000, "default_port": "fixture"}})
    with patch.object(S.os, "replace", side_effect=OSError("full")):
        with pytest.raises(OSError, match="full"):
            S.patch_settings({"serial": {"default_port": "new"}}, follow=["serial.default_baud"])
    with patch.object(S, "open", create=True, side_effect=PermissionError("busy")):
        assert S.read_settings().values["serial"] == {
            "default_baud": 250000, "default_port": "fixture"}
