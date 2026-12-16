import gzip
import json
import os
import stat
from types import SimpleNamespace

import pytest

from src.core.field import files
from src.core.uploads import wardrift
from src.core.uploads.ledger import Ledger
from src.core.uploads.queue import UploadQueue
from src.core.uploads.stats import StatsReader


def test_refresh_keeps_offline_totals_and_daily_growth(tmp_path):
    now = [1_800_000_000]
    total = [100]
    settings = {"uploads": {"wigle_token": "saved-basic-value"}}

    def answer(method, url, headers, body, timeout):
        assert method == "GET"
        assert headers["Authorization"] == "Basic saved-basic-value"
        return 200, json.dumps({"user": "field-user", "wifi": total[0], "wifi_all": 900})

    path = tmp_path / "stats.json"
    reader = StatsReader(lambda: settings, path, transport=answer, clock=lambda: now[0])
    assert reader.overview()["services"]["wigle"]["state"] == "no_answer"
    first = reader.refresh("wigle")["services"]["wigle"]
    assert first["numbers"]["total"] == 100
    assert "saved-basic-value" not in json.dumps(first)

    now[0] += 2 * 86400
    total[0] = 125
    grown = reader.refresh("wigle")["services"]["wigle"]
    assert grown["growth"] == {"change": 25, "days": 2.0}
    restored = StatsReader(lambda: settings, path, transport=answer, clock=lambda: now[0] + 3600)
    saved = restored.overview()["services"]["wigle"]
    assert saved["state"] == "saved"
    assert saved["age_seconds"] == 3600
    assert saved["growth"]["change"] == 25
    assert [point["age_seconds"] for point in saved["history"]] == [176400, 3600]


def test_unreadable_reply_never_invents_zero_and_new_key_hides_old_account(tmp_path):
    settings = {"uploads": {"wdgwars_token": "first"}}
    replies = [(200, '{"wifi":4,"ble":2}'), (200, '{"total":'), (200, '{"total":9}')]

    def answer(*args):
        return replies.pop(0)

    now = [1_800_000_000]
    reader = StatsReader(lambda: settings, tmp_path / "stats.json", transport=answer, clock=lambda: now[0])
    assert reader.refresh("wdgwars")["services"]["wdgwars"]["numbers"]["total"] == 6
    now[0] += 61
    saved = reader.refresh("wdgwars")["services"]["wdgwars"]
    assert saved["state"] == "saved"
    assert saved["numbers"]["total"] == 6
    settings["uploads"]["wdgwars_token"] = "second"
    hidden = reader.overview()["services"]["wdgwars"]
    assert hidden["numbers"] == {}
    assert hidden["history"] == []
    assert hidden["growth"] is None
    assert reader.refresh("wdgwars")["services"]["wdgwars"]["numbers"]["total"] == 9
    assert reader.overview()["services"]["wdgwars"]["growth"] is None


def test_wardrift_session_is_private_and_refusal_hides_counts(tmp_path, monkeypatch):
    calls = []
    writes = []
    private_write = files.atomic_write_private

    def save_private(path, data):
        writes.append(path)
        private_write(path, data)

    monkeypatch.setattr(files, "atomic_write_private", save_private)

    def answer(method, url, headers, body, timeout):
        calls.append((method, url))
        if method == "POST":
            assert json.loads(body)["password"] == " spaced secret "
            return 200, json.dumps({"session": {"token": "private-session", "expires_at": 1_800_100_000}})
        return 200, json.dumps({"characters": [{"networks": 12, "level": 3}]})

    path = tmp_path / "stats.json"
    reader = StatsReader(lambda: {}, path, transport=answer, clock=lambda: 1_800_000_000)
    assert reader.overview()["services"]["wardrift"]["state"] == "sign_in_needed"
    assert reader.sign_in("visitor", " spaced secret ") == {"state": "signed_in"}
    assert reader.refresh("wardrift")["services"]["wardrift"]["numbers"]["total"] == 12
    assert writes == [path, path]
    assert "spaced secret" not in path.read_text(encoding="utf-8")
    assert "private-session" not in json.dumps(reader.overview())
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert reader.sign_out() == {"state": "signed_out"}
    assert reader.overview()["services"]["wardrift"]["numbers"] == {}
    assert len(calls) == 2


def test_cached_sources_and_session_stay_separate_offline(tmp_path, caplog):
    caplog.set_level("DEBUG")
    now = 1_800_000_000
    settings = {"uploads": {"wigle_token": "wifi-key", "wdgwars_token": "wars-key"}}
    path = tmp_path / "stats.json"

    def answer(method, url, headers, body, timeout):
        if method == "POST":
            return 200, json.dumps({"session": {"token": "session-value", "expires_at": now + 7200}})
        if "wardrift" in url:
            assert headers["Authorization"] == "Bearer session-value"
            return 200, '{"networks":12,"user":"Bearer session-value"}'
        if "wigle" in url:
            return 200, '{"wifi":23,"user":"wifi-key"}'
        return 200, '{"total":34}'

    reader = StatsReader(lambda: settings, path, transport=answer, clock=lambda: now)
    reader.sign_in("visitor", "example-password")
    reader.refresh()

    def offline(*args):
        pytest.fail("Reading the cache contacted a service")

    restored = StatsReader(lambda: settings, path, transport=offline, clock=lambda: now + 90)
    cards = restored.overview()["services"]
    for name, initials, total in [("wigle", "WI", 23), ("wdgwars", "WD", 34), ("wardrift", "WR", 12)]:
        card = cards[name]
        assert card["initials"] == initials
        assert card["account"] == ("visitor" if name == "wardrift" else "Saved account")
        assert card["state"] == "saved" and card["age_seconds"] == 90
        assert card["history"] == [{"time": now, "total": total, "age_seconds": 90}]
    for secret in ("session-value", "example-password", "wifi-key", "wars-key"):
        assert secret not in json.dumps(cards) + caplog.text
    restored.sign_out()
    assert restored.overview()["services"]["wardrift"]["history"] == []
    assert "session-value" not in path.read_text(encoding="utf-8")


def test_offline_failure_does_not_log_or_display_the_session(tmp_path, caplog):
    caplog.set_level("DEBUG")

    def answer(method, *args):
        if method == "POST":
            return 200, '{"session":{"token":"session-value","expires_at":1800007200}}'
        raise OSError("session-value")

    reader = StatsReader(lambda: {}, tmp_path / "stats.json", transport=answer, clock=lambda: 1_800_000_000)
    reader.sign_in("visitor", "example-password")
    report = reader.refresh("wardrift")
    assert report["services"]["wardrift"]["state"] == "no_answer"
    assert "session-value" not in json.dumps(report) + caplog.text


def aircraft_preview(tmp_path, monkeypatch, now, document):
    monkeypatch.setattr(wardrift, "time", SimpleNamespace(time=lambda: now))
    settings = {"uploads": {"wardrift_key": "example-key"}}
    path = tmp_path / "survey.aircraft.json.gz"
    path.write_bytes(gzip.compress(json.dumps(document).encode()))

    def unexpected(*args, **kwargs):
        pytest.fail("Preview must not send or save anything")

    provider = wardrift.WardriftProvider(lambda: settings, patch=unexpected, transport=unexpected)
    queue = UploadQueue(Ledger(tmp_path / "ledger.json"), settings, unexpected, {"wardrift": provider})
    report = queue.preview([str(path)], ["wardrift"])
    assert "example-key" not in json.dumps(report)
    return report["files"][0]["services"]["wardrift"]


@pytest.mark.parametrize("offset, counts, warning", [
    (-0.001, "1 current, 2 old, 1 undated", False),
    (0, "1 current, 2 old, 1 undated", False),
    (0.001, "0 current, 3 old, 1 undated", True),
])
def test_aircraft_warning_uses_newest_observation(tmp_path, monkeypatch, offset, counts, warning):
    newest = 1_767_225_600
    document = {"now": newest + 60, "aircraft": [
        {"seen": 3600}, {"seen": 60, "seen_pos": 6000}, {}, {"seen": 120},
    ]}
    result = aircraft_preview(tmp_path, monkeypatch, newest + 259200 + offset, document)
    assert result["eligible"]
    reason = result["reason"]
    assert counts in reason
    assert "Newest observation at 2026-01-01T00:00:00Z" in reason
    assert "72 hours at 2026-01-04T00:00:00Z" in reason
    assert ("Warning" in reason) is warning


@pytest.mark.parametrize("document", [
    {"aircraft": [{"seen": 0}, {"seen": 3}]},
    {"now": 1_767_225_600, "aircraft": [{"seen": -1}, {"seen": False}, {"seen": "bad"}, {}]},
])
def test_undated_aircraft_do_not_invent_a_timestamp(tmp_path, monkeypatch, document):
    result = aircraft_preview(tmp_path, monkeypatch, 1_800_000_000, document)
    assert f"0 current, 0 old, {len(document['aircraft'])} undated" in result["reason"]
    assert "No dated observations" in result["reason"]
    assert "Warning" not in result["reason"]


def test_aircraft_preview_limits_decompressed_size(tmp_path, monkeypatch):
    monkeypatch.setattr(wardrift, "_MAX_FILE", 128)
    result = aircraft_preview(tmp_path, monkeypatch, 1_800_000_000, {"aircraft": [{}] * 100})
    assert not result["eligible"]
    assert result["reason"] == "The aircraft file cannot be read"
