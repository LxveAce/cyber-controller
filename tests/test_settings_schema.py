"""Read real settings files, including the defaults written by earlier releases."""
from __future__ import annotations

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
    assert "Encrypt saved macros could not be read. New macros need the access gate until you choose." in words
    assert all(words.count(name) == 1 for name in reading.rejected - {"security.secure_container"})


@pytest.mark.parametrize("bad", [None, 5])
def test_broken_sections_are_named_once(store, bad):
    write(store, {"serial": bad, "gps": bad, MARKER: bad})
    reading = S.read_settings()
    assert reading.rejected == {"serial", "gps"}
    assert not reading.older
    assert reading.values["serial"] == S.DEFAULTS["serial"]
    assert reading.values["gps"] == S.DEFAULTS["gps"]
    assert reading.values[MARKER] == bad
    assert S.rejected_words() == "Some saved settings could not be used, so the usual value applies: gps, serial."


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


def test_all_declared_values_and_past_defaults_are_accounted_for(store):
    from src.config.settings_schema import SETTINGS

    assert len(SETTINGS) == len(members(S.DEFAULTS)) == 72
    ignored = {"vault.dir", "serial.timeout", "flash.verify", "flash.auto_backup", "flash.mode",
               "cross_comm.auto_share", "cross_comm.dedup_by_mac", "quartermaster.folder", "sdr.gain"}
    assert members(S.DEFAULTS) == members(OLDER["f7e4e28f1"]) - ignored
    choices = S._defaults_copy()
    examples = {"flag": True, "whole": 17, "number": 0.75, "text": "any value",
                "map": {"future": [False]}, "list": [{"future": 1}],
                "speed": "74880", "speed or auto": None}
    for row in SETTINGS:
        for old in OLDER.values():
            fields = old.get(row.section, {}) if row.section else old
            if row.key in fields:
                assert fields[row.key] in (row.default, *row.was), row
        target = choices[row.section] if row.section else choices
        target[row.key] = examples[row.kind]
    for data in (S.DEFAULTS, choices):
        write(store, data)
        reading = S.read_settings()
        assert reading.saved == members(data)
        assert not reading.rejected
        assert not reading.older
        assert reading.values == S._deep_merge(data, {"serial": {
            "default_baud": int(data["serial"]["default_baud"])}})


def test_one_path_per_load_even_on_retry(store):
    with patch.object(S.paths, "file", wraps=S.paths.file) as locate:
        S.load_settings()
        locate.assert_called_once_with("settings")
    with patch.object(S.paths, "file", wraps=S.paths.file) as locate, \
            patch.object(S, "open", create=True, side_effect=PermissionError("busy")):
        S.load_settings()
        locate.assert_called_once_with("settings")
