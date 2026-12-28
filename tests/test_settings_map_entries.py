import json
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from src.config import settings
from src.core import bluejammer_control
from src.core.sdr import calibration


@pytest.fixture
def store(data_root):
    data_root.mkdir()
    path = data_root / "settings.json"
    return path


def test_broken_json_is_kept_byte_for_byte_before_the_next_save(store):
    broken = b'{"future": [1,\r\n'
    store.write_bytes(broken)
    settings.load_settings()
    [backup] = store.parent.glob("settings.unreadable-*.json")
    assert not store.exists()
    assert settings.recovery_outcome()["state"] == "defaults"
    settings.patch_settings({"interface": {"mode": "simple"}})
    assert backup.read_bytes() == broken
    assert json.loads(store.read_bytes())["interface"]["mode"] == "simple"
    assert settings.recovery_outcome()["state"] == "saved"


def test_held_reset_expires_on_recovery_but_a_later_edit_survives(store):
    settings.patch_map_entry("sdr", "program_paths", "old", "one")
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        settings.reset_settings()
        settings.patch_map_entry("sdr", "program_paths", "after", "two")
    assert settings.load_settings()["sdr"]["program_paths"] == {"old": "one", "after": "two"}
    settings.patch_settings({})
    assert json.loads(store.read_bytes())["sdr"]["program_paths"] == {"old": "one", "after": "two"}


def test_held_entry_joins_an_external_edit(store):
    settings.patch_map_entry("sdr", "program_paths", "old", "one")
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        settings.patch_map_entry("sdr", "program_paths", "held", "two")
    store.write_bytes(b'{"sdr":{"program_paths":{"new":"three"}}}')
    settings.patch_settings({})
    assert json.loads(store.read_bytes())["sdr"]["program_paths"] == {"held": "two", "new": "three"}


def test_failed_replace_keeps_held_entries_for_retry(store):
    settings.patch_map_entry("sdr", "program_paths", "old", "one")
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        settings.patch_map_entry("sdr", "program_paths", "held", "two")
    with patch.object(settings.os, "replace", side_effect=OSError("full")):
        with pytest.raises(OSError, match="full"):
            settings.patch_map_entry("sdr", "program_paths", "failed", "three")
    settings.patch_settings({})
    assert json.loads(store.read_bytes())["sdr"]["program_paths"] == {"old": "one", "held": "two"}


def test_corrections_survive_other_receivers_and_reapplication(store):
    calibration.apply("rtlsdr:first", 12)
    calibration.apply("rtlsdr:second", -7)
    assert calibration.applied_ppm("rtlsdr:first") == 12
    calibration.apply("rtlsdr:first", 0)
    assert calibration.applied_ppm("rtlsdr:first") == 0
    assert calibration.applied_ppm("rtlsdr:second") == -7


@pytest.mark.parametrize("bad", ["old", [1]])
def test_correction_preserves_unknown_fields_and_repairs_only_its_entry(store, bad):
    original = {"rtlsdr:first": {"gain": 7}, "rtlsdr:second": bad, "future": bad}
    settings.patch_settings({"sdr": {"receivers": original, "extra": 3}, "other": {"a": 1}})
    calibration.apply("rtlsdr:first", 12)
    calibration.apply("rtlsdr:second", -7)
    saved = json.loads(store.read_text(encoding="utf-8"))
    assert saved["sdr"]["receivers"] == {
        "rtlsdr:first": {"gain": 7, "ppm_applied": 12},
        "rtlsdr:second": {"ppm_applied": -7},
        "future": bad,
    }
    assert saved["other"] == {"a": 1} and saved["sdr"]["extra"] == 3


@pytest.mark.parametrize("bad", ["old", [1]])
def test_correction_replaces_a_malformed_map(store, bad):
    settings.patch_settings({"sdr": {"receivers": bad}})
    calibration.apply("rtlsdr:first", 12)
    assert calibration.applied_ppm("rtlsdr:first") == 12


def test_concurrent_corrections_both_reach_disk(store):
    start = threading.Barrier(2)

    def apply(identity, ppm):
        start.wait(timeout=10)
        calibration.apply(identity, ppm)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(apply, "rtlsdr:first", 12)
        second = pool.submit(apply, "rtlsdr:second", -7)
        first.result(timeout=10)
        second.result(timeout=10)
    assert json.loads(store.read_text(encoding="utf-8"))["sdr"]["receivers"] == {
        "rtlsdr:first": {"ppm_applied": 12}, "rtlsdr:second": {"ppm_applied": -7},
    }


def test_failed_correction_preserves_previous_bytes(store):
    calibration.apply("rtlsdr:first", 12)
    before = store.read_bytes()
    with patch.object(settings.os, "replace", side_effect=OSError("busy")):
        with pytest.raises(OSError, match="busy"):
            calibration.apply("rtlsdr:second", -7)
    assert store.read_bytes() == before
    assert not store.with_suffix(".json.tmp").exists()


def test_one_refused_read_retries_against_the_file(store, monkeypatch):
    settings.patch_settings({"interface": {"mode": "simple"}})

    def refuse_once(*args, **kwargs):
        monkeypatch.setattr(settings, "open", open)
        raise PermissionError("busy")

    monkeypatch.setattr(settings, "open", refuse_once, raising=False)
    calibration.apply("rtlsdr:first", 12)
    saved = json.loads(store.read_text(encoding="utf-8"))
    assert saved["interface"]["mode"] == "simple"
    assert saved["sdr"]["receivers"]["rtlsdr:first"]["ppm_applied"] == 12
    assert settings.last_change_written()


def test_first_refused_read_retries_without_blocking_another_reader(store, monkeypatch):
    store.write_bytes(b'{"future": 42}')
    refused = threading.Event()
    attempts = []

    def opened(*args, **kwargs):
        attempts.append(threading.get_ident())
        if len(attempts) == 1:
            refused.set()
            raise PermissionError("busy")
        return open(*args, **kwargs)

    def first_reader():
        with settings._WRITE_LOCK:
            return settings.load_settings()

    monkeypatch.setattr(settings, "open", opened, raising=False)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(first_reader)
        assert refused.wait(timeout=10)
        assert settings.load_settings()["future"] == 42
        assert first.result(timeout=10)["future"] == 42
    assert attempts[1] == threading.get_ident()


def test_unconfirmed_snapshot_cannot_replace_the_file_after_access_returns(store):
    store.write_bytes(b'{"future": 42}')
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        settings.patch_settings({"interface": {"mode": "simple"}})
        view = settings.load_settings()
    with pytest.raises(ValueError, match="Nothing was changed"):
        settings.save_settings(view)
    assert json.loads(store.read_bytes()) == {"future": 42}
    assert settings.load_settings()["interface"]["mode"] == "simple"


def test_two_refused_reads_cannot_turn_defaults_into_a_full_save(store):
    settings.patch_settings({"interface": {"mode": "simple"}})
    before = store.read_bytes()
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")) as opened:
        calibration.apply("rtlsdr:first", 12)
        assert opened.call_count == 2
    assert store.read_bytes() == before
    assert settings.load_settings()["interface"]["mode"] == "simple"
    assert calibration.applied_ppm("rtlsdr:first") == 12


def test_refusal_returns_private_copies_of_the_latest_observed_file(store):
    store.write_text('{"future": {"names": ["first"]}}', encoding="utf-8")
    settings.load_settings()["future"]["names"].clear()
    store.write_text('{"future": {"names": ["second"]}}', encoding="utf-8")
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        settings.load_settings()["future"]["names"].append("edited")
        assert settings.load_settings()["future"]["names"] == ["first"]
    assert settings.load_settings()["future"]["names"] == ["second"]
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        assert settings.load_settings()["future"]["names"] == ["second"]
    with patch.object(settings, "open", create=True, side_effect=FileNotFoundError()):
        assert "future" not in settings.load_settings()
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        assert "future" not in settings.load_settings()


def test_refusal_after_save_uses_the_new_snapshot_and_reset_writes_when_reopened(store):
    given = {"future": {"names": ["kept"]}}
    settings.save_settings(given)
    given["future"]["names"].clear()
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        assert settings.load_settings()["future"]["names"] == ["kept"]
    settings.patch_settings({}, reset=True)
    assert settings.last_change_written()
    assert "future" not in json.loads(store.read_text(encoding="utf-8"))
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        assert "future" not in settings.load_settings()


@pytest.mark.parametrize("section, initial", [("sdr", "bad"), ("future", None)])
def test_map_edits_never_escape_into_a_snapshot(store, section, initial):
    settings.save_settings({section: {"receivers": initial}} if initial else {})
    saved = settings.patch_map_entry(section, "receivers", "one", {"gain": 4})
    assert type(saved[section]["receivers"]) is dict
    settings.save_settings({section: {"receivers": initial}} if initial else {})
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        held = settings.patch_map_entry(section, "receivers", "one", {"gain": 4})
        assert type(held[section]["receivers"]) is dict
        assert type(settings.load_settings()[section]["receivers"]) is dict
    receivers = settings.load_settings()[section]["receivers"]
    assert type(receivers) is dict
    receivers.clear()
    settings.patch_settings({section: {"receivers": receivers}})
    assert json.loads(store.read_text(encoding="utf-8"))[section]["receivers"] == {}


def test_run_only_edits_rejoin_saved_receivers_after_read_access_returns(store):
    settings.patch_settings({"sdr": {"receivers": {
        "rtlsdr:first": {"ppm_applied": 12}, "rtlsdr:second": {"gain": 7},
    }}})
    before = store.read_bytes()
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        calibration.apply("rtlsdr:second", -7)
        settings.patch_settings({"interface": {"mode": "simple"}})
        calibration.apply("rtlsdr:third", 5)
        assert not settings.last_change_written()
        assert store.read_bytes() == before
    settings.patch_settings({"sdr": {"gain": 2}})
    saved = json.loads(store.read_text(encoding="utf-8"))
    assert saved["sdr"]["receivers"] == {
        "rtlsdr:first": {"ppm_applied": 12},
        "rtlsdr:second": {"gain": 7, "ppm_applied": -7},
        "rtlsdr:third": {"ppm_applied": 5},
    }
    assert saved["interface"]["mode"] == "simple"


def test_explicit_map_replacement_still_clears_omitted_entries(store):
    calibration.apply("rtlsdr:first", 12)
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        calibration.apply("rtlsdr:second", 5)
        settings.patch_settings({"sdr": {"receivers": {}}})
        calibration.apply("rtlsdr:third", -7)
    settings.patch_settings({})
    assert settings.load_settings()["sdr"]["receivers"] == {"rtlsdr:third": {"ppm_applied": -7}}


def test_remembering_a_path_preserves_an_intervening_preference(store, monkeypatch):
    settings.patch_settings({"bluejammer": {"extra": 1}})
    snapshot = settings.load_settings()
    monkeypatch.setattr(bluejammer_control, "_parse_control_map", lambda path: object())
    monkeypatch.setattr(bluejammer_control, "load_settings", lambda: snapshot)
    settings.patch_settings({"interface": {"mode": "simple"}})
    bluejammer_control.choose_control_map("chosen.json")
    saved = settings.load_settings()
    assert saved["interface"]["mode"] == "simple"
    assert saved["bluejammer"] == {"extra": 1, "control_map_path": "chosen.json"}
