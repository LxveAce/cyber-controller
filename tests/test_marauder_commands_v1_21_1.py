from __future__ import annotations

from src.core import safety
from src.protocols.marauder import MarauderProtocol

NAMES = {info.name for info in MarauderProtocol().get_commands()}

def test_the_station_warning_names_the_affected_devices():
    from src.core.op_spec import op_help_spec

    info = MarauderProtocol().command_info("attack -t deauth -c <ch>")
    help_text = op_help_spec(info)
    assert "selected stations" in help_text["description"].lower()
    assert "channel" not in help_text["description"].lower()
    assert help_text["args"] != "ch"
    assert help_text["danger"] == safety.LAB_ONLY
