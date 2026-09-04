"""Some commands carry danger only in CommandInfo. Broadcast, macro and rule consent checks
must honor that metadata across the whole registry, including new entries.
"""
from __future__ import annotations

import pytest

from src.core import safety
from src.core.broadcast import command_info_for
from src.core.macro_recorder import Macro, MacroStep, is_offensive_macro
from src.protocols import PROTOCOLS


def _dangerous_commands():
    """Each dangerous command with its firmware, classified using CommandInfo."""
    out = []
    for fw, cls in PROTOCOLS.items():
        if fw in ("generic", "raw"):
            continue
        try:
            cmds = cls().get_commands()
        except Exception:  # noqa: BLE001 — a protocol with no command surface is fine to skip
            continue
        for ci in cmds:
            name = getattr(ci, "name", "")
            if name and safety.classify(name, ci):
                out.append((fw, name))
    return out


_DANGEROUS = _dangerous_commands()


def test_registry_has_metadata_danger_verbs():
    # Include at least one case where the command text alone gives no warning.
    assert _DANGEROUS, "expected dangerous commands in the protocol registry"
    metadata_only = [(fw, n) for fw, n in _DANGEROUS if not safety.classify(n)]
    assert metadata_only, "expected at least one metadata-only-danger verb (e.g. bluestress START)"


@pytest.mark.parametrize("firmware,command", _DANGEROUS)
def test_offensive_macro_is_info_aware(firmware, command):
    macro = Macro(name="probe", device_protocol=firmware, steps=[MacroStep(command=command)])
    assert is_offensive_macro(macro) is True, (
        f"{firmware}:{command!r} is dangerous with its CommandInfo but the macro gate missed it"
    )


def test_command_info_for_resolves_metadata_danger():
    info = command_info_for("bluestress", "START")
    assert info is not None and safety.classify("START", info) == "illegal-tx"
    assert safety.classify("START") == ""


def test_benign_verb_not_overflagged():
    macro = Macro(name="scan", device_protocol="marauder", steps=[MacroStep(command="scanall")])
    assert is_offensive_macro(macro) is False
