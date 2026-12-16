from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from src.core.sdr import bands
from src.ui.web import sdr_listen_api


STATE = "/api/sdr/listen/state"


@pytest.fixture
def workspace(monkeypatch):
    app = Flask(__name__)
    app.testing = True
    listener = Mock()
    discovery = Mock(side_effect=AssertionError("Unexpected receiver discovery"))
    monkeypatch.setattr(sdr_listen_api.discovery, "list_receivers", discovery)
    settings = {"scanners": {"country": "US"}}
    sdr_listen_api.register(app, SimpleNamespace(
        requires_auth=lambda view: view, requires_csrf=lambda view: view,
        service={"listen": listener}.get, load_settings=lambda: settings,
    ))
    yield app.test_client()
    assert listener.mock_calls == []
    discovery.assert_not_called()
    assert settings == {"scanners": {"country": "US"}}


def test_regional_plan_keeps_inclusive_boundaries_in_source_order(workspace):
    plan = workspace.get(STATE).get_json()
    assert plan["country"] == "US"
    boundary = 121_500_000
    assert [p["title"] for p in plan["presets"] if p["low_hz"] <= boundary <= p["high_hz"]] == [
        "Air voice", "Air emergency",
    ]
    assert [r["title"] for r in plan["label_ranges"] if r["low_hz"] <= 137_000_000 <= r["high_hz"]] == [
        "Air voice", "Weather satellites",
    ]
    assert bands.labels(boundary, "US") == ["Air emergency", "Air voice"]
    assert bands.labels(24_000_000, "US") == []


def test_country_override_applies_to_ranges_presets_and_steps(workspace):
    plan = workspace.get(STATE, query_string={"country": " gb "}).get_json()
    assert plan["country"] == "GB"
    keys = {p["key"] for p in plan["presets"]}
    assert "pmr" in keys and "frs" not in keys
    titles = {r["title"] for r in plan["label_ranges"]}
    assert "DAB" in titles and "FRS/GMRS" not in titles
    step = dict(country="GB", freq_hz=446_006_250, band="pmr", direction=1)
    assert workspace.get(STATE, query_string=step).get_json()["freq_hz"] == 446_018_750
    assert workspace.get(STATE, query_string=dict(step, country="US")).status_code == 400
    assert workspace.get(STATE).get_json()["country"] == "US"


@pytest.mark.parametrize("country", ["", "USA", "U1", "ÅX"])
def test_invalid_country_does_not_select_a_plan(workspace, country):
    assert workspace.get(STATE, query_string={"country": country}).status_code == 400


def test_numbered_preset_does_not_label_gaps_between_channels():
    frs = next(p for p in bands.presets("US") if p["key"] == "frs")
    assert bands.labels(462_562_500, "US", frs) == ["FRS", "FRS/GMRS"]
    assert bands.labels(465_000_000, "US", frs) == []
