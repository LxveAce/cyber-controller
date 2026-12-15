import json
import os
import stat

from src.core.field import files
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
