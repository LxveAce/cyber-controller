"""The antenna calculator as an ordinary workspace command.

At the base revision the row was answered by the page alone: POST /api/work/invoke with
calculator.calculate answered 403, "Not available in this build. Local action only."
"""

from urllib.parse import urlencode

import pytest

from src.core import antenna_calc
from tests.workspace.bench import signed_in, workspace_app

CASES = [(433, "mhz", 1.0), (2.4, "ghz", 1.0), (125, "khz", 1.0), (433920000, "hz", 1.0),
         (915, "mhz", 0.66)]


@pytest.fixture
def bench():
    with workspace_app(specimen=False) as app:
        yield signed_in(app, "calculator")


def test_the_calculator_is_a_live_command_of_its_page(bench):
    snapshot = bench.snapshot()
    item = next(c for c in snapshot["commands"] if c["id"] == "calculator.calculate")
    assert item["handler"] == "calculator.calculate"
    assert "calculator.calculate" not in snapshot["disabled"]
    assert "calculator" not in bench.boot["disconnected"]


@pytest.mark.parametrize("freq, unit, vf", CASES)
def test_the_result_is_the_antenna_endpoint_s_key_for_key(bench, freq, unit, vf):
    done = bench.send("calculator.calculate", freq=freq, unit=unit, vf=vf)
    assert done.state == "done" and done.request_id
    direct = bench.client.get("/api/antenna?" + urlencode(dict(freq=freq, unit=unit, vf=vf)))
    assert direct.status_code == 200
    assert done.result == direct.json
    assert done.result.keys() == antenna_calc.compute(freq, unit, vf).keys()


@pytest.mark.parametrize("change, field", [
    ({"freq": 0}, "freq"), ({"freq": -433}, "freq"), ({"vf": 0}, "vf"), ({"vf": 1.2}, "vf"),
    ({"unit": "thz"}, "unit"), ({"unit": "MHz"}, "unit"),
])
def test_bad_inputs_are_refused_with_the_field(bench, change, field):
    outcome = bench.send("calculator.calculate", **{"freq": 433, "unit": "mhz", "vf": 1.0,
                                                     **change})
    assert (outcome.state, outcome.code, outcome.field) == ("refused", "invalid", field)
    assert outcome.status == 400


def test_a_value_the_arithmetic_refuses_names_the_frequency(bench, monkeypatch):
    def refuse(value, unit, vf):
        raise ValueError("frequency must be positive")

    monkeypatch.setattr(antenna_calc, "compute", refuse)
    outcome = bench.send("calculator.calculate", freq=433, unit="mhz", vf=1.0)
    assert (outcome.code, outcome.field, outcome.reason) == (
        "invalid", "freq", "frequency must be positive")


def test_a_value_of_the_wrong_kind_never_reaches_the_arithmetic(bench):
    outcome = bench.send("calculator.calculate", freq="433MHz", unit="mhz", vf=1.0)
    assert (outcome.state, outcome.status) == ("refused", 409)
