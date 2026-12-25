from __future__ import annotations


def test_biscuit_driver_type_is_controlmap():
    # The driver type keeps serial probes and multi-wardrive off both chips and informs the
    # network badge.
    from src.protocols import NON_SERIAL_CLI_FIRMWARE, driver_type_for
    assert NON_SERIAL_CLI_FIRMWARE == {"biscuit"}
    assert driver_type_for("biscuit") == "controlmap"
    assert driver_type_for("marauder") == "text-cli"
