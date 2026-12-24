"""A mission step carries no timeout, since nothing in a run would keep one. A mission saved
with one still loads, and the log says the value is not used."""
from __future__ import annotations

import logging

from src.models.mission import Mission, MissionStep

SAVED = {"name": "m", "steps": [
    {"device_port": "COM3", "command": "scanap", "delay_after": 1.0, "condition": "always",
     "condition_args": {}, "timeout": 5.0, "description": ""}]}


def test_a_step_offers_no_timeout():
    step = MissionStep("COM3", "scanap")

    assert not hasattr(step, "timeout")
    assert "timeout" not in step.to_dict()


def test_a_mission_saved_with_a_timeout_loads_and_says_it_is_not_used(caplog):
    with caplog.at_level(logging.WARNING, logger="src.models.mission"):
        mission = Mission.from_dict(SAVED)

    assert [step.command for step in mission.steps] == ["scanap"]
    assert any("timeout" in record.getMessage() and "not used" in record.getMessage()
               for record in caplog.records)
