"""DeviceManager leaves the timeout to SerialConnection. The settings schema must match the
constructor default even though it doesn't supply that argument.
"""

from __future__ import annotations

import inspect

from src.config.settings import DEFAULTS
from src.core.serial_handler import SerialConnection


def test_defaults_serial_timeout_matches_the_applied_connection_default():
    applied = inspect.signature(SerialConnection.__init__).parameters["timeout"].default
    assert DEFAULTS["serial"]["timeout"] == applied, (
        f"DEFAULTS serial.timeout={DEFAULTS['serial']['timeout']!r} disagrees with the timeout actually used "
        f"({applied!r}) — device_manager builds SerialConnection without a timeout, so DEFAULTS must match its "
        f"constructor default (or be wired through to the port)."
    )
